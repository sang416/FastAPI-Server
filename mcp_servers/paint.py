"""MCP 서버 'paint' : 이미지 생성 모델로 그림을 그린다 (사진 같은 그림 · 수채화 · 일러스트 …).

도구
  draw_picture(kind, prompt, title, shape, texts)

kind 가 diagram(수학 · 과학 도식, 그래프 …)이면 그리지 않고 '/info' 로 물으라고 안내하게 한다. 이미지 생성 모델은 내용을 틀리게 그린다.
(시스템 프롬프트로만 부르지 말라고 하면 모델에 따라 잘 듣지 않아, 종류를 꼭 고르게 하고 여기서 거른다 — 실측)

순서 (모두 이 컴퓨터에서 한다. 요청도 그림도 밖으로 보내지 않는다)
  ① mflux 로 그린다. 그림에 글자가 들어가면 한글을 잘 쓰는 모델(tools.paint.text_*), 아니면 빠른 모델(tools.paint.command · model)
     글자가 들어가는지는 모델이 texts 에 적은 것으로 알고, 빠뜨렸어도 prompt 에 한글이나 따옴표로 묶은 말이 있으면 그렇게 본다 (wants_text)
  ② JPG 로 바꿔 저장한다. 화면에는 그림과 '내려받기' 버튼이 생긴다

- 소유자만 쓸 수 있다. 다른 사용자에게는 도구를 보이지 않고(chatbot/agent.py), 불러도 여기서 막는다
- 그릴 내용이나 그린 그림을 검사하지 않고, 그리는 장수도 제한하지 않는다 (소유자의 결정)
- 글 · 표 · 연대표를 정리한 그림은 infographic 서버가 그린다. 이미지 생성 모델은 글자를 바르게 써도 내용은 틀린다
- 질문에 그림 이야기가 있을 때만 모델에게 보인다 (chatbot/agent.py)
- 그림 한 장에 메모리 6GB 쯤을 30초 남짓(글자가 있으면 12GB 쯤을 70초쯤) 쓰고 돌려준다. 메모리가 모자라지 않게 한 번에 한 장만 그린다
- mflux 가 없는 컴퓨터에서는 이 서버만 켜지지 않는다 (설치는 README.md)
"""

import asyncio
import io
import os
import random
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import ResourceLink, TextContent
from PIL import Image

from config import CONFIG, OWNER_ID
from mcp_servers.common import ToolError, caller_id
from mcp_servers.files import save_download

PAINT = CONFIG.tools.paint
SIZES = {"square": (1024, 1024), "wide": (1280, 720), "tall": (720, 1280)}
QUOTED = re.compile(r'"[^"]+"|“[^”]+”|‘[^’]+’|(?<!\w)\'[^\']+\'(?!\w)')      # 따옴표로 묶은 말 (cat's 같은 것은 아니다)
HANGUL = re.compile("[가-힣]")
DIAGRAM = ("그리지 않았습니다. 이 도구는 수학 · 과학 도식이나 그래프를 틀리게 그립니다. 다시 부르지 말고, 글자나 계산 도구로 흉내 내지도 마세요. "
           "개념을 글로 설명하고, 답변의 마지막 줄에 이렇게 쓰세요: 정확한 그림이 필요하면 `/info 그릴 내용` 으로 물어보세요. 인포그래픽으로 그려 드립니다. ('그릴 내용'은 이 질문에 맞게 바꾸세요)")
MAX_WAITING = 3                                  # 이만큼 기다리고 있으면 더 받지 않는다
EXT = ".jpg"                                     # 인포그래픽(.png)과 나누어 보관한다

turn = asyncio.Lock()                            # 한 번에 한 장
waiting = 0

mcp = MCPServer("paint")


# ── ① 그리기 ──────────────────────────────────────────────────
def wants_text(prompt: str, texts: list[str]) -> bool:
    """그림에 글자가 들어가는지 알아낸다."""
    return bool(texts or HANGUL.search(prompt) or QUOTED.search(prompt))


def with_texts(prompt: str, texts: list[str]) -> str:
    """그림에 넣을 글자가 prompt 에 빠져 있으면 끝에 붙인다."""
    missing = ", ".join(f'"{t}"' for t in texts if t not in prompt)
    return f"{prompt} The image contains this text, spelled exactly: {missing}." if missing else prompt


def painter(text: bool) -> list[str]:
    """실행할 mflux 명령과 모델을 고른다.

    Args:
        text: 그림에 글자가 들어가는지.

    Returns:
        명령줄. 글자를 잘 쓰는 모델이 없으면 늘 쓰는 모델.
    """
    if text and shutil.which(PAINT.text_command) and PAINT.text_model:
        return [PAINT.text_command, "--model", PAINT.text_model, "--steps", str(PAINT.text_steps), *PAINT.text_args]
    return [PAINT.command, "--model", PAINT.model, "--steps", str(PAINT.steps)]


async def paint(prompt: str, size: tuple[int, int], text: bool = False) -> bytes:
    """mflux 를 실행해 그림을 그린다.

    Args:
        prompt: 그릴 것 (영어).
        size: (가로, 세로) 픽셀.
        text: 그림에 글자가 들어가는지.

    Returns:
        그린 PNG.

    Raises:
        ToolError: 너무 오래 걸리거나 그리지 못했을 때.
    """
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        source, picture = Path(tmp, "prompt.txt"), Path(tmp, "picture.png")
        source.write_text(prompt, encoding="utf-8")                       # 명령줄에 적으면 프로세스 목록에 보인다
        process = await asyncio.create_subprocess_exec(
            *painter(text), "--prompt-file", str(source), "--output", str(picture),
            "--width", str(size[0]), "--height", str(size[1]), "--seed", str(random.randrange(2**31)),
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
    """그림을 JPG 로 바꾼다.

    새로 만들므로 파일 속 정보(프롬프트 등)는 남지 않는다.
    """
    out = io.BytesIO()
    Image.open(io.BytesIO(png)).convert("RGB").save(out, format="JPEG", quality=92)
    return out.getvalue()


@mcp.tool(structured_output=False)
async def draw_picture(kind: Literal["picture", "diagram"], prompt: str, title: str, ctx: Context, shape: Literal["square", "wide", "tall"] = "square",
                       texts: list[str] | None = None) -> list[TextContent | ResourceLink]:
    """그림 한 장을 새로 그린다 (사진 같은 그림, 수채화, 유화, 일러스트 등).

    사용자가 그림 · 사진 · 이미지를 그려 달라고 할 때만 쓴다. 40초쯤(글자가 있으면 80초쯤) 걸린다.
    있는 사진을 고치지는 못한다. 고쳐 달라고 하면 앞의 prompt 를 고쳐 새로 그린다.

    Args:
        kind: picture = 풍경 · 인물 · 동물 · 사물 · 포스터 · 카드 · 간판 같은 그림이나 사진.
            diagram = 수학 · 과학 개념(정리 · 추측 · 가설 등), 함수 그래프, 수식, 도표, 순서도처럼 내용이 정확해야 하는 그림.
        prompt: 그릴 것을 영어로 자세히. 그림체(예: watercolor painting, photorealistic)를 맨 앞에 쓰고, 무엇이 · 어디서 · 어떤 모습인지, 빛과 색, 구도를 적는다. 사용자가 말한 것을 빠뜨리거나 뜻을 바꾸지 않는다.
        title: 파일 이름에 쓸 짧은 한국어 제목.
        shape: square(정사각형) | wide(가로) | tall(세로).
        texts: 그림 속에 쓸 글자 (포스터 제목, 간판, 카드 문구 등). 한 덩어리씩 그대로 적는다. 예: ["겨울 축제", "12월 31일"]. 사용자가 글자를 원하지 않았으면 비워 두고, prompt 에도 글자를 넣으라고 쓰지 않는다.
    """
    global waiting
    user_id, prompt = caller_id(ctx), " ".join(prompt.split())
    texts = [t for t in (" ".join(t.split()) for t in texts or []) if t]
    text = wants_text(prompt, texts)
    prompt = with_texts(prompt, texts) if prompt else ""
    if user_id != OWNER_ID:
        raise ToolError("그림은 이 서버의 소유자만 그릴 수 있습니다. 그렇게 안내하고 다시 부르지 마세요.")
    if kind == "diagram":
        return [TextContent(type="text", text=DIAGRAM)]
    if not prompt or len(prompt) > PAINT.max_chars:
        raise ToolError(f"prompt 는 (texts 까지 더해) 1~{PAINT.max_chars}자로 쓰세요.")
    if waiting >= MAX_WAITING:
        raise ToolError("지금 그림을 기다리는 사람이 많습니다. 몇 분 뒤에 다시 해 보라고 안내하세요.")
    waiting += 1
    try:
        async with turn:
            picture = finish(await paint(prompt, SIZES[shape], text))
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
