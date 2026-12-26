"""MCP 서버 'docs' : 채팅창에서 첨부한 문서 읽기 (uploads/ 폴더, 읽기 전용).

도구
  list_uploads()                첨부된 문서 목록 (최근 것부터)
  read_document(name, offset)   pdf · docx · pptx · xlsx · txt · json · md 에서 글을 뽑아 일정 길이씩 돌려준다
                                (pptx · xlsx 는 그 부분의 그림도 함께. 추출은 mcp_servers/extract.py · office.py)
  view_images(name, first)      pptx · xlsx 의 그림을 first 번부터 돌려준다

- 부른 사용자의 첨부 폴더만 본다
- 저장은 chatbot/uploads.py 가 한다 (같은 config.upload 설정을 쓴다)
- 긴 문서는 tools.docs.chunk_chars 글자씩 잘라 주고, 이어 읽을 offset 을 알려 준다
"""

import re
import sys
from pathlib import Path

from mcp.server.mcpserver import Context, Image, MCPServer

from config import CONFIG, user_folder
from mcp_servers.common import ToolError, caller_id, list_files, safe_path
from mcp_servers.extract import READERS
from mcp_servers.office import to_model_image

UPLOAD = CONFIG.upload
CHUNK_CHARS = CONFIG.tools.docs.chunk_chars
MAX_IMAGES = CONFIG.agent.max_tool_images     # 결과 하나에 담는 그림 수 (이보다 많으면 버려진다)

mcp = MCPServer("docs")


# ──────────────────────────────────────────────────────────────
# 도구
# ──────────────────────────────────────────────────────────────
@mcp.tool()
def list_uploads(ctx: Context) -> str:
    """사용자가 채팅창에서 첨부한 문서의 파일 이름과 크기를 최근 것부터 나열한다."""
    return list_files(user_folder(UPLOAD.path, caller_id(ctx)), newest_first=True) or "첨부된 문서가 없습니다."


def _load(name: str, ctx: Context) -> tuple[Path, str, list[bytes]]:
    """첨부 파일을 찾아 읽는다.

    Args:
        name: 첨부 목록에 있는 파일 이름.
        ctx: MCP 가 넘겨주는 요청 정보.

    Returns:
        (경로, 글, 그림 목록).

    Raises:
        ToolError: 파일이 없거나 읽을 수 없을 때.
    """
    p = safe_path(name, user_folder(UPLOAD.path, caller_id(ctx)), UPLOAD.doc_ext)
    if not p.exists():
        raise ToolError(f"'{name}' 파일이 없습니다. 첨부 목록(list_uploads)으로 이름을 확인하세요.")
    ext = p.suffix.lower()
    if ext not in READERS:
        raise ToolError(f"'{p.suffix}' 형식을 읽는 방법이 없습니다.")
    try:
        text, pictures = READERS[ext](p)
    except ImportError as e:
        raise ToolError(f"문서를 읽을 라이브러리가 없습니다: {e}. pip install -r requirements.txt 를 실행하세요.")
    except Exception as e:
        raise ToolError(f"문서를 읽지 못했습니다: {e!r}")
    return p, text, pictures


def _images(pictures: list[bytes], numbers: list[int]) -> tuple[str, list[Image]]:
    """그림들을 모델에 보낼 모양으로 바꾼다.

    Args:
        pictures: 문서의 그림들.
        numbers: 보낼 그림의 번호들 (1부터).

    Returns:
        (첨부한 순서 · 읽지 못한 그림을 알려 주는 안내 글, 그림들).
    """
    images, sent, broken = [], [], []
    for n in numbers:
        try:
            data, kind = to_model_image(pictures[n - 1])
        except Exception as e:                        # 깨진 그림 하나 때문에 나머지까지 못 보지 않게
            print(f"[문서] 그림 {n}번을 읽지 못함: {type(e).__name__}", file=sys.stderr)
            broken.append(str(n))
            continue
        images.append(Image(data=data, format=kind))
        sent.append(str(n))
    note = f"(이 결과에 첨부한 그림 : 순서대로 그림 {', '.join(sent)}번)" if sent else ""
    if broken:
        note += f"\n(그림 {', '.join(broken)}번은 읽을 수 없어 첨부하지 못했습니다. 본 것처럼 말하지 마세요.)"
    return note, images


@mcp.tool(structured_output=False)
def read_document(name: str, ctx: Context, offset: int = 0) -> str | list[str | Image]:
    """사용자가 첨부한 문서(pdf, docx, pptx, xlsx, txt, json, md)에서 글을 뽑아 돌려준다.

    pptx · xlsx 는 차트가 수치 표로 나오고, 글의 '[그림 N]' 자리에 해당하는 그림이 함께 첨부된다.
    긴 문서는 일정 길이씩 나뉘어 나온다. 결과 끝에 '다음 offset' 이 있으면
    같은 name 에 그 offset 을 넣어 다시 호출해 나머지를 읽는다.

    Args:
        name: 첨부 목록에 있는 파일 이름 (예: '20261206-191500_report.pdf').
        offset: 읽기 시작할 자리.
    """
    p, text, pictures = _load(name, ctx)

    # ③ offset 부터 CHUNK_CHARS 글자만 잘라서, 앞뒤에 위치 안내를 붙인다
    total = len(text)
    offset = max(0, int(offset))
    if total and offset >= total:
        raise ToolError(f"offset 이 문서 길이({total}자)를 넘었습니다. 이미 끝까지 읽었습니다.")
    chunk = text[offset:offset + CHUNK_CHARS]
    end = offset + len(chunk)

    header = f"[{p.name}] 전체 {total}자 중 {offset}~{end}자\n\n"
    if end < total:
        footer = f"\n\n…(계속) 다음 offset={end} 으로 다시 호출하세요."
    else:
        footer = "\n\n(문서 끝)"
    result = header + (chunk or "(추출된 글자가 없습니다)") + footer
    numbers = [n for n in map(int, re.findall(r"\[그림 (\d+)\]", chunk)) if n <= len(pictures)]
    if not numbers:
        return result
    note, images = _images(pictures, numbers[:MAX_IMAGES])
    if rest := numbers[MAX_IMAGES:]:
        note += f"\n(이 부분의 그림이 더 있습니다. view_images 를 first={rest[0]} 로 호출해 보세요.)"
    return [f"{result}\n{note}", *images]


@mcp.tool(structured_output=False)
def view_images(name: str, ctx: Context, first: int = 1) -> list[str | Image]:
    """pptx · xlsx 문서 안의 그림을 first 번부터 보여 준다.

    Args:
        name: 첨부 목록에 있는 파일 이름.
        first: 처음 볼 그림의 번호. read_document 결과의 '[그림 N]'.
    """
    p, _, pictures = _load(name, ctx)
    first = max(1, int(first))
    if first > len(pictures):
        raise ToolError(f"이 문서의 그림은 {len(pictures)}개입니다.")
    last = min(len(pictures), first + MAX_IMAGES - 1)
    note, images = _images(pictures, list(range(first, last + 1)))
    more = f"\n(다음 그림은 first={last + 1})" if last < len(pictures) else ""
    return [f"[{p.name}] 전체 그림 {len(pictures)}개 {note}{more}", *images]


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
