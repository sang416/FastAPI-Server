"""MCP 서버 'calc' : 파이썬 코드로 계산.

도구
  run_python(code)   짧은 파이썬 코드를 격리된 프로세스에서 실행하고, 출력과 마지막 줄의 값을 돌려준다

코드는 모델이 쓰지만, 로그인한 누구나 모델에게 원하는 코드를 쓰게 할 수 있다. 그래서 코드를 믿지 않고
macOS 의 sandbox-exec 로 띄운 새 프로세스에 가둔다. 막는 일은 파이썬이 아니라 운영체제가 한다.
  읽기      파이썬 자신과 표준 라이브러리만 (이 프로젝트 · .env · 홈 폴더는 못 읽는다)
  쓰기      전혀 못 한다 (임시 폴더도)
  인터넷    이 컴퓨터 안의 서버(Ollama · PostgreSQL)까지 포함해 못 쓴다
  프로세스  새로 만들지 못한다. C 함수를 부르는 ctypes 도 읽지 못하게 막았다
  자원      시간 · 메모리 · 출력 길이를 넘으면 멈춘다. 한 번에 두 개까지만 돌린다
  환경변수  하나도 넘기지 않는다
sandbox-exec 이 없으면 (macOS 가 아니면) 서버가 뜨지 않는다 → 격리 없이 실행하는 일은 없다.
"""

import asyncio
import ctypes
import os
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from mcp_servers.common import ToolError

mcp = MCPServer("calc")

SECONDS = 10                      # 실행 한 번의 최대 시간
MEMORY = 512 * 1024 * 1024        # 최대 메모리 (바이트)
OUTPUT = 6000                     # 돌려줄 출력의 최대 바이트
CODE = 8000                       # 코드의 최대 글자 수
TOGETHER = asyncio.Semaphore(2)   # 한꺼번에 돌리는 수 (넘으면 기다린다)

SANDBOX = "/usr/bin/sandbox-exec"
HOME = Path(sys.base_prefix).resolve()                             # 가상환경이 아닌 원래 파이썬 (설치된 패키지는 보이지 않는다)
APP = HOME / "Resources/Python.app/Contents/MacOS/Python"          # Homebrew · python.org 파이썬은 bin/python 이 이것을 다시 띄운다
PYTHON = APP if APP.exists() else Path(sys._base_executable).resolve()

PROFILE = f"""(version 1)
(deny default)
(allow process-exec (literal "{PYTHON}"))
(allow file-read-metadata {" ".join(f'(literal "{p}")' for p in HOME.parents)})
(allow file-read* (literal "/") (literal "/dev/urandom") (subpath "{HOME}") (subpath "/usr/lib") (subpath "/System/Library"))
(deny file-read* (subpath "{HOME}/lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages") (regex #"/_ctypes[^/]*$"))
"""

# 격리된 프로세스가 맨 먼저 실행하는 코드 : 자원 상한을 걸고, 받은 코드를 실행하고, 마지막 줄이 식이면 그 값을 보여 준다
BOOT = f"""
import ast, resource, sys, traceback
for what, most in ((resource.RLIMIT_CPU, {SECONDS}), (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_NOFILE, 32), (resource.RLIMIT_CORE, 0)):
    resource.setrlimit(what, (most, most))
code = sys.stdin.read()
space = {{"__name__": "__main__"}}
try:
    tree = ast.parse(code, "코드")
    last = tree.body.pop() if tree.body and isinstance(tree.body[-1], ast.Expr) else None
    exec(compile(tree, "코드", "exec"), space)
    if last is not None:
        value = eval(compile(ast.Expression(last.value), "코드", "eval"), space)
        if value is not None:
            print(value)
except SystemExit:
    pass
except BaseException as e:
    lines = [f.lineno for f in traceback.extract_tb(e.__traceback__) if f.filename == "코드"]
    print(f"오류: {{type(e).__name__}}: {{e}}" + (f" ({{lines[-1]}}번째 줄)" if lines else ""))
    sys.stdout.flush()
    sys.exit(1)
"""


class _Usage(ctypes.Structure):
    """proc_pid_rusage 의 결과 앞부분 (<libproc.h> 의 rusage_info_v0)."""
    _fields_ = [("uuid", ctypes.c_uint8 * 16),
                *((name, ctypes.c_uint64) for name in ("user", "system", "idle_wakeups", "wakeups", "pageins",
                                                       "wired", "resident", "footprint", "started", "exited"))]


_libc = ctypes.CDLL(None)


def memory_of(pid: int) -> int:
    """프로세스가 지금 쓰는 메모리를 잰다. 이미 끝났으면 0.

    macOS 는 RLIMIT_AS 로 메모리를 제한할 수 없어 밖에서 지켜본다.

    Args:
        pid: 프로세스 번호.

    Returns:
        메모리 (바이트).
    """
    usage = _Usage()
    return usage.footprint if _libc.proc_pid_rusage(pid, 0, ctypes.byref(usage)) == 0 else 0


async def stop_when_too_big(process: asyncio.subprocess.Process) -> None:
    """메모리를 너무 많이 쓰면 멈춘다. 멈췄을 때만 끝난다."""
    while memory_of(process.pid) <= MEMORY:
        await asyncio.sleep(0.02)
    process.kill()


async def execute(code: str) -> tuple[bool, str]:
    """코드를 격리해서 실행한다.

    Args:
        code: 파이썬 코드.

    Returns:
        (제대로 끝났는지, 출력).
    """
    process = await asyncio.create_subprocess_exec(
        SANDBOX, "-p", PROFILE, str(PYTHON), "-I", "-S", "-B", "-c", BOOT, env={}, cwd="/", start_new_session=True,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    guard = asyncio.create_task(stop_when_too_big(process))
    output, problem = b"", ""
    try:
        async with asyncio.timeout(SECONDS):
            process.stdin.write(code.encode(errors="replace"))
            process.stdin.close()
            while len(output) <= OUTPUT and (piece := await process.stdout.read(4096)):
                output += piece
            if len(output) > OUTPUT:
                problem = "출력이 너무 길어 멈췄습니다. 필요한 값만 출력하세요."
            else:
                await process.wait()
    except TimeoutError:
        problem = f"{SECONDS}초 안에 끝나지 않아 멈췄습니다. 더 빠른 방법으로 계산하세요."
    finally:                                     # 브라우저가 끊어 취소될 때도 반드시 끝낸다
        if process.returncode is None:
            process.kill()
            await process.stdout.read()          # 남은 출력을 비워야 wait 가 끝난다 (비우지 않으면 영원히 기다린다 — 실측)
            await process.wait()
        if guard.done():
            problem = f"메모리를 {MEMORY // 1024 ** 2}MB 넘게 써서 멈췄습니다. 값을 모두 저장하지 말고 하나씩 세세요."
        guard.cancel()
    text = output[:OUTPUT].decode(errors="replace").strip()
    return process.returncode == 0 and not problem, "\n".join(filter(None, (text, problem)))


@mcp.tool()
async def run_python(code: str) -> str:
    """파이썬 코드를 실행해 정확한 계산 결과를 얻는다.

    확률 · 경우의 수 · 개수 세기 · 합계 · 비율 · 이자 · 날짜 차이처럼 계산이 필요할 때 쓴다.
    표준 라이브러리만 쓸 수 있다 (math, itertools, fractions, decimal, statistics, datetime 등). 파일과 인터넷은 쓸 수 없다.

    Args:
        code: 실행할 코드. 마지막 줄에 식을 쓰거나 print 로 결과를 출력한다.
            부를 때마다 새로 시작하므로 필요한 값은 코드 안에 모두 쓴다.
            예: from itertools import combinations
                sum(sum(c) % 4 == 0 for c in combinations(range(1, 21), 3))
    """
    code = code.strip().removeprefix("```python").removeprefix("```").removesuffix("```")
    if not code.strip():
        raise ToolError("실행할 코드가 없습니다.")
    if len(code) > CODE:
        raise ToolError(f"코드가 너무 깁니다 (최대 {CODE:,}자).")
    async with TOGETHER:
        fine, output = await execute(code)
    if not fine:
        raise ToolError(output or "코드가 비정상으로 끝났습니다.")
    return output or "출력이 없습니다. 마지막 줄에 결과를 쓰거나 print 로 출력하세요."


if __name__ == "__main__":
    if not os.access(SANDBOX, os.X_OK):
        sys.exit("sandbox-exec 이 없어 계산 도구를 띄우지 않습니다 (격리 없이 코드를 실행하지 않는다).")
    mcp.run()   # 기본값 transport="stdio"
