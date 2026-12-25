"""
MCP 서버 'paint' : 이미지 생성 모델로 그림을 그린다 (사진 같은 그림 · 수채화 · 일러스트 …)
====================================================================================

도구
  draw_picture(prompt, title, shape)

순서 (모두 이 컴퓨터에서 한다. 요청도 그림도 밖으로 보내지 않는다)
  ① mflux(config 의 tools.paint.command)로 그린다
  ② JPG 로 바꿔 저장한다. 화면에는 그림과 '내려받기' 버튼이 생긴다

- 소유자만 쓸 수 있다. 다른 사용자에게는 도구를 보이지 않고(chatbot/agent.py), 불러도 여기서 막는다
- 그릴 내용이나 그린 그림을 검사하지 않고, 그리는 장수도 제한하지 않는다 (소유자의 결정)
- 글 · 표 · 연대표를 정리한 그림은 infographic 서버가 그린다. 이 모델은 그림 속 한글을 자주 틀린다
- 질문에 그림 이야기가 있을 때만 모델에게 보인다 (chatbot/agent.py)
- 그림 한 장에 메모리 6GB 쯤을 30초 남짓 쓰고 돌려준다. 메모리가 모자라지 않게 한 번에 한 장만 그린다
- mflux 가 없는 컴퓨터에서는 이 서버만 켜지지 않는다 (설치는 README.md)
"""

import asyncio
import io
import os
import random
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import TextContent
from PIL import Image

from config import CONFIG, OWNER_ID
from mcp_servers.common import ToolError, caller_id
from mcp_servers.files import save_download

PAINT = CONFIG.tools.paint
SIZES = {"square": (1024, 1024), "wide": (1280, 720), "tall": (720, 1280)}
MAX_WAITING = 3                                  # 이만큼 기다리고 있으면 더 받지 않는다
EXT = ".jpg"                                     # 인포그래픽(.png)과 나누어 보관한다

turn = asyncio.Lock()                            # 한 번에 한 장
waiting = 0

mcp = MCPServer("paint")


# ── ① 그리기 ──────────────────────────────────────────────────
async def paint(prompt: str, size: tuple[int, int]) -> bytes:
    """mflux 를 실행해 그린 PNG."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        source, picture = Path(tmp, "prompt.txt"), Path(tmp, "picture.png")
        source.write_text(prompt, encoding="utf-8")                       # 명령줄에 적으면 프로세스 목록에 보인다
        process = await asyncio.create_subprocess_exec(
            PAINT.command, "--model", PAINT.model, "--prompt-file", str(source), "--output", str(picture),
            "--width", str(size[0]), "--height", str(size[1]), "--steps", str(PAINT.steps), "--seed", str(random.randrange(2**31)),
            env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "HF_HOME": PAINT.model_dir,
                 "HF_HUB_OFFLINE": "1"},                                  # 받아 둔 모델만 쓴다 (밖에 접속하지 않는다)
            cwd=tmp, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            async with asyncio.timeout(PAINT.timeout_sec):
                _, errors = await process.communicate()
        except TimeoutError:
            raise ToolError("그림을 그리는 데 너무 오래 걸려 멈췄습니다. 잠시 뒤에 다시 해 보라고 안내하세요.")
        finally:
            if process.returncode is None:       # 시간 초과 · 사용자가 멈춤 : 메모리를 쥔 채 남지 않게
                process.kill()
                await process.wait()
        if not picture.is_file():
            print(f"[그림] 실패: {errors.decode(errors='replace')[-300:]}", file=sys.stderr)
            raise ToolError("그림을 그리지 못했습니다. 잠시 뒤에 다시 해 보라고 안내하세요.")
        return picture.read_bytes()


# ── ② 저장 ────────────────────────────────────────────────────
def finish(png: bytes) -> bytes:
    """JPG 로 바꾼 그림.  새로 만들므로 파일 속 정보(프롬프트 등)는 남지 않는다."""
    out = io.BytesIO()
    Image.open(io.BytesIO(png)).convert("RGB").save(out, format="JPEG", quality=92)
    return out.getvalue()


@mcp.tool(structured_output=False)
async def draw_picture(prompt: str, title: str, ctx: Context, shape: Literal["square", "wide", "tall"] = "square"):
    """그림 한 장을 새로 그린다 (사진 같은 그림, 수채화, 유화, 일러스트 등). 사용자가 그림 · 사진 · 이미지를 그려 달라고 할 때만 쓴다. 40초쯤 걸린다.
    prompt : 그릴 것을 영어로 자세히. 그림체(예: watercolor painting, photorealistic)를 맨 앞에 쓰고, 무엇이 · 어디서 · 어떤 모습인지, 빛과 색, 구도를 적는다. 사용자가 말한 것을 빠뜨리거나 뜻을 바꾸지 않는다.
    title : 파일 이름에 쓸 짧은 한국어 제목.  shape : square(정사각형) | wide(가로) | tall(세로).
    - 그림 속 글자는 자주 틀린다. 글 · 표 · 연대표를 정리한 그림은 이 도구가 아니라 인포그래픽으로 그린다 (질문을 /info 로 시작).
    - 있는 사진을 고치지는 못한다. 고쳐 달라고 하면 앞의 prompt 를 고쳐 새로 그린다."""
    global waiting
    user_id, prompt = caller_id(ctx), " ".join(prompt.split())
    if user_id != OWNER_ID:
        raise ToolError("그림은 이 서버의 소유자만 그릴 수 있습니다. 그렇게 안내하고 다시 부르지 마세요.")
    if not prompt or len(prompt) > PAINT.max_chars:
        raise ToolError(f"prompt 는 1~{PAINT.max_chars}자로 쓰세요.")
    if waiting >= MAX_WAITING:
        raise ToolError("지금 그림을 기다리는 사람이 많습니다. 몇 분 뒤에 다시 해 보라고 안내하세요.")
    waiting += 1
    try:
        async with turn:
            picture = finish(await paint(prompt, SIZES[shape]))
    finally:
        waiting -= 1
    link = save_download(user_id, " ".join(title.split())[:60] or "그림", EXT, picture)
    return [TextContent(type="text", text=f"그림을 그렸습니다: {link.name}\n화면의 답변에 그림과 '내려받기' 버튼이 이미 보입니다. "
                        "주소나 파일 이름을 적지 말고, 무엇을 그렸는지 한두 문장으로만 말하세요. 그림을 직접 본 것이 아니니 세부를 지어내지 마세요."),
            link]


if __name__ == "__main__":
    if not (shutil.which(PAINT.command) and Path(PAINT.model_dir).is_dir()):
        raise SystemExit("[그림] mflux 나 모델 폴더를 찾지 못해 켜지 않습니다. config.json 의 tools.paint 를 보세요.")
    mcp.run()   # 기본값 transport="stdio"
