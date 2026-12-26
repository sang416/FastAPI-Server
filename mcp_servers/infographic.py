"""MCP 서버 'infographic' : 요청한 내용을 PNG 인포그래픽 한 장으로 그린다.

도구
  create_infographic(title, sections, subtitle, theme, note)

순서
  ① 모델이 내용을 블록 목록(sections)으로 보낸다        블록의 종류는 아래 도구 설명, 검사는 infographic_spec.py, 모양은 infographic_draw.py
  ② 성경 장절이 적힌 source 는 DB 의 개역한글 본문으로 채운다 (모델이 기억으로 쓴 구절을 그림에 넣지 않게)
  ③ HTML 로 그려 Chrome(화면 없는 모드)으로 찍고, 아래쪽 빈 곳을 잘라 PNG 로 저장한다
     파일은 files 서버와 같은 폴더에 두고, 화면에는 그림과 '내려받기' 버튼이 생긴다

- 화면의 '인포그래픽' 스위치나 '/info 질문'일 때만 모델에게 보인다 (chatbot/agent.py)
- 이미지 생성 모델은 쓰지 않는다. 글자 · 수식 · 그래프가 틀리게 그려지지 않도록 모두 코드로 그린다
- Chrome(또는 Chromium)이 없으면 이 서버는 켜지지 않고, 화면의 스위치도 쓸 수 없게 된다
"""

import asyncio
import io
import shutil
import tempfile
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import ResourceLink, TextContent
from PIL import Image, ImageChops
from pydantic import BeforeValidator

from config import CONFIG
from mcp_servers.bible import connect as bible_db
from mcp_servers.bible import fetch_ref
from mcp_servers.bible_text import BIBLE, parse_ref
from mcp_servers.common import ToolError, caller_id
from mcp_servers.files import save_download
from mcp_servers.infographic_draw import BACKGROUND, WIDTH, render
from mcp_servers.infographic_spec import Section, Spec, parse_sections, read_spec

INFO = CONFIG.tools.infographic
CHROMES = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Chromium.app/Contents/MacOS/Chromium",
           "google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
SCALE = 2                                        # 휴대폰에서 확대해도 또렷하게 두 배로 찍는다
MARGIN = 30                                      # 맨 아래 글 밑에 남길 여백 (CSS px)
MAX_VERSES, VERSE_CHARS = 3, 110                 # source 하나에 넣는 성경 구절 수. 이 글자 수를 넘으면 그 절까지만 넣는다
turns = asyncio.Semaphore(2)                     # Chrome 을 한꺼번에 띄우는 수

mcp = MCPServer("infographic")


def find_chrome() -> str | None:
    return next((path for name in ([INFO.chrome] if INFO.chrome else CHROMES) if (path := shutil.which(name))), None)


# ── ② 성경 본문 ───────────────────────────────────────────────
def bible_sources(spec: Spec) -> list[tuple[Any, tuple]]:
    """source 가 성경 장절인 칸들을 찾는다.

    장 전체('시편 23편')는 길어서 장절만 적는다.

    Args:
        spec: 그림의 내용.

    Returns:
        [(칸, 장절)].
    """
    cells = [cell for s in spec.sections for cell in (s, *s.items)]
    return [(cell, ref) for cell in cells if cell.source and (ref := parse_ref(cell.source)) and ref[2] is not None]


def verses_text(texts: list[str]) -> str:
    """앞에서부터 몇 절만 잇는다. 뒤를 줄였으면 … 을 붙인다 (절 가운데에서 자르지 않는다)."""
    count = 1
    while count < min(len(texts), MAX_VERSES) and len(" ".join(texts[:count + 1])) <= VERSE_CHARS:
        count += 1
    return " ".join(texts[:count]) + (" …" if len(texts) > count else "")


async def fill_verses(spec: Spec, skip_broken: bool = False) -> bool:
    """성경 장절 옆에 본문을 채운다.

    Args:
        spec: 그림의 내용. 본문을 여기에 바로 적는다.
        skip_broken: 성경에 없는 장절이면 오류 대신 출처를 지운다.

    Returns:
        본문을 넣었는지.

    Raises:
        ToolError: 성경에 없는 장절일 때.
    """
    cells = bible_sources(spec)
    if not cells:
        return False
    try:
        conn = await bible_db()
    except ToolError:
        return False                             # 성경 DB 가 없는 컴퓨터 : 장절만 적힌다
    try:
        for cell, ref in cells:
            rows = await fetch_ref(conn, ref, MAX_VERSES + 1)
            if not rows and skip_broken:
                cell.source = ""
                continue
            if not rows:
                raise ToolError(f"'{cell.source}' 은 성경에 없는 장절입니다. 바른 장절로 고쳐 다시 부르세요.")
            verse = verses_text([r["text"] for r in rows])
            if isinstance(cell, Section):        # quote · callout : 모델이 쓴 글 대신 본문을 크게
                cell.text, cell.source = verse, str(ref)
            else:
                cell.source = f"{verse} **{ref}**"
    finally:
        await conn.close()
    return True


# ── ③ 찍기 ────────────────────────────────────────────────────
async def screenshot(page: str) -> bytes:
    """HTML 을 찍어, 아래쪽 빈 곳을 잘라 낸 PNG 로 만든다."""
    chrome = find_chrome()
    if not chrome:
        raise ToolError("그림을 찍을 Chrome 이 서버에 없습니다.")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        source, shot = Path(tmp, "page.html"), Path(tmp, "shot.png")
        source.write_text(page, encoding="utf-8")
        async with turns:
            process = await asyncio.create_subprocess_exec(
                chrome, "--headless=new", "--hide-scrollbars", "--no-first-run", "--disable-extensions", "--disable-sync",
                "--disable-background-networking", "--use-mock-keychain", f"--user-data-dir={tmp}/profile",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE cdn.jsdelivr.net",     # 수식 글꼴 말고는 아무 데도 접속하지 못하게
                f"--window-size={WIDTH},{INFO.max_height + 100}", f"--force-device-scale-factor={SCALE}",
                "--virtual-time-budget=8000", f"--screenshot={shot}", source.as_uri(),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            try:
                async with asyncio.timeout(INFO.timeout_sec):
                    await process.wait()
            except TimeoutError:
                raise ToolError("그림을 찍는 데 너무 오래 걸려 멈췄습니다. 잠시 뒤에 다시 해 보세요.")
            finally:
                if process.returncode is None:   # 시간 초과 · 취소 : Chrome 을 남겨 두지 않는다
                    process.kill()
                    await process.wait()
        if not shot.is_file():
            raise ToolError("그림을 찍지 못했습니다.")
        return await asyncio.to_thread(trim, shot.read_bytes())


class TooTallError(ToolError):
    """그림이 max_height 보다 길다."""


def trim(png: bytes) -> bytes:
    image = Image.open(io.BytesIO(png)).convert("RGB")
    box = ImageChops.difference(image, Image.new("RGB", image.size, BACKGROUND)).getbbox()
    bottom = (box[3] if box else 0) + MARGIN * SCALE
    if bottom > INFO.max_height * SCALE:
        raise TooTallError("내용이 길어 한 장에 들어가지 않습니다. 블록과 항목 수를 줄이고 글을 짧게 해서 다시 부르세요.")
    out = io.BytesIO()
    image.crop((0, 0, image.width, bottom)).save(out, format="PNG", optimize=True)
    return out.getvalue()


async def fit_picture(spec: Spec, footer: str, skip_broken: bool) -> bytes:
    """그림을 찍는다. skip_broken 이면 한 장에 들어갈 때까지 뒤쪽 블록을 뺀다."""
    while True:
        try:
            return await screenshot(render(spec, footer))
        except TooTallError:
            if not skip_broken or len(spec.sections) == 1:
                raise
            spec._dropped.append(f"{len(spec.sections)}번째 블록: 자리가 모자람")
            spec.sections.pop()


@mcp.tool(structured_output=False)
async def create_infographic(title: str, sections: Annotated[list[dict[str, Any]], BeforeValidator(parse_sections)], ctx: Context,
                             subtitle: str = "", theme: str = "navy", note: str = "",
                             skip_broken: bool = False) -> list[TextContent | ResourceLink]:
    """내용을 PNG 인포그래픽 한 장으로 그려 사용자가 내려받을 수 있게 한다.

    자리 · 색 · 그래프는 서버가 그리니 내용만 보낸다.

    sections 의 블록 가운데 items 를 쓰는 종류 (항목마다 필요한 칸만 : title, text, label, icon(이모지), points(짧은 글 목록), latex, plot, source)
      timeline  시간 순서          {"type":"timeline","items":[{"label":"1950년","title":"튜링 테스트","text":"..."}]}
      steps     차례 · 처리 흐름    items 의 순서대로 화살표로 잇는다
      cycle     되풀이되는 순환     items 3~6개, text 는 30자 안팎
      layers    쌓인 구조          위→아래 (신경망 층, 시스템 계층). label 은 오른쪽 짧은 글 (예: 텐서 크기)
      tree      계층 · 족보 · 분류  각 항목에 parent = 위 항목의 title
      compare   2~4개 나란히 비교   {"type":"compare","items":[{"title":"A","points":["빠름","쉬움"]},{"title":"B","points":["느림"]}]}  latex, plot 도 된다
      cards     핵심 정리 · 특징    icon, title, text
      stats     큰 숫자            value(예: "87%"), label, text
    다른 종류
      table     {"type":"table","header":["구분","A","B"],"rows":[["속도","빠름","느림"]]}
      chart     {"type":"chart","kind":"bar|line|pie","labels":["1월","2월"],"values":[3,5],"unit":"건"}  여러 줄이면 "series":[{"name":"A","values":[3,5]}]
      plot      {"type":"plot","plot":{"curves":["y = x^2 - 1","x^2 + y^2 = 4"],"x":[-3,3],"y":[-3,3],"points":[[1,0,"근"]]}}  식을 계산해 정확히 그린다
      formula   {"type":"formula","latex":"E = mc^2","text":"뜻"}
      code      {"type":"code","code":"여러 줄 코드"}
      quote     {"type":"quote","text":"인용한 글","source":"출처"}
      callout   결론 한 문장        {"type":"callout","text":"..."}

    - 글은 자연스러운 한국어로 짧게: title 15자, text 50자 안팎. 뜻 모를 외국어 단어를 섞지 않는다. 글 안의 수식은 $...$, 강조는 **...**.
    - 성경 구절은 source 에 '요한복음 3:16' 처럼 장절만 적는다. 본문은 서버가 개역한글로 채운다. 성경 이야기를 그릴 때는 항목마다 source 를 단다. 구절처럼 보이는 글을 지어 쓰지 않는다.
    - 확인한 사실만 넣는다. 모르는 수치 · 연도를 지어내지 않는다.

    Args:
        title: 짧은 제목.
        sections: 위에서 아래로 놓을 블록 3~6개. 주제에 맞는 종류를 골라 섞는다. 블록마다 type 을 적고, heading(소제목)과 text(설명 한 줄)를 붙일 수 있다.
        subtitle: 한 줄 설명.
        theme: navy | teal | purple | green | red | orange.
        note: 맨 아래 작은 글 (예: "연도는 추정").
        skip_broken: 비워 둔다 (다시 그릴 때 서버가 쓴다).
    """
    user_id = caller_id(ctx)
    try:
        spec = read_spec(skip_broken, title=" ".join(title.split())[:80], subtitle=subtitle, theme=theme, note=note, sections=sections)
        footer = "홈 챗봇(AI)이 만든 그림입니다. 중요한 내용은 확인하고 쓰세요."
        if await fill_verses(spec, skip_broken):
            footer += f" 성경 본문: {BIBLE.version_name}"
        picture = await fit_picture(spec, footer, skip_broken)
    except ValueError as e:
        raise ToolError(f"그림을 그리지 못했습니다. 아래를 고쳐 create_infographic 을 다시 부르세요.\n{e}")
    link = save_download(user_id, spec.title, ".png", picture)
    dropped = "".join(f"\n그림에서 빠진 것 - {p}" for p in spec._dropped)      # 답변에서 그림에 있다고 말하지 않게 알려 준다
    return [TextContent(type="text", text=f"인포그래픽을 그렸습니다: {link.name}{dropped}\n"
                        "화면의 답변에 그림과 '내려받기' 버튼이 이미 보입니다. 주소나 파일 이름을 적지 말고, 같은 그림을 다시 그리지 마세요."),
            link]


if __name__ == "__main__":
    if not find_chrome():
        raise SystemExit("[인포그래픽] Chrome 을 찾지 못해 켜지 않습니다. 설치하거나 config.json 의 tools.infographic.chrome 에 경로를 적으세요.")
    mcp.run()   # 기본값 transport="stdio"
