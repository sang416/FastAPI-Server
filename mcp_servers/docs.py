"""
MCP 서버 'docs' : 채팅창에서 첨부한 문서 읽기 (uploads/ 폴더, 읽기 전용)
=====================================================================

도구
  list_uploads()                첨부된 문서 목록 (최근 것부터)
  read_document(name, offset)   pdf · docx · txt · json · md 에서 글을 뽑아 일정 길이씩 돌려준다

- 부른 사용자의 첨부 폴더만 본다
- 저장은 chatbot/uploads.py 가 한다 (같은 config.upload 설정을 쓴다)
- 긴 문서는 tools.docs.chunk_chars 글자씩 잘라 주고, 이어 읽을 offset 을 알려 준다
- pypdf · python-docx 는 함수 안에서 import 한다 (없어도 서버는 켜지고, 그 형식만 오류)
"""

import json
from pathlib import Path

from mcp.server.mcpserver import Context, MCPServer

from config import CONFIG, user_folder
from mcp_servers.common import ToolError, caller_id, list_files, safe_path

UPLOAD = CONFIG.upload
CHUNK_CHARS = CONFIG.tools.docs.chunk_chars

mcp = MCPServer("docs")


# ──────────────────────────────────────────────────────────────
# 문서 → 글 추출  (확장자별)
# ──────────────────────────────────────────────────────────────
def _pdf_text(p: Path) -> str:
    """페이지마다 '[페이지 N]' 머리말을 붙여 글을 뽑는다. 스캔 PDF 는 글자가 없다."""
    from pypdf import PdfReader        # pip install pypdf

    pages = []
    for i, page in enumerate(PdfReader(p).pages, 1):
        text = (page.extract_text() or "").strip()
        pages.append(f"[페이지 {i}]\n{text or '(글자 없음: 스캔 이미지일 수 있음)'}")
    return "\n\n".join(pages)


def _docx_text(p: Path) -> str:
    """문단은 그대로, 제목 스타일은 마크다운 '#', 표는 '| a | b |' 줄로 바꾼다."""
    import docx                        # pip install python-docx

    d = docx.Document(p)
    parts = []
    for para in d.paragraphs:
        if not para.text.strip():
            continue
        style = (para.style.name or "").lower() if para.style else ""
        if style.startswith("heading"):                 # 'Heading 2' → '## 제목'
            level = int("".join(c for c in style if c.isdigit()) or "1")
            parts.append("#" * min(level, 6) + " " + para.text)
        else:
            parts.append(para.text)
    for ti, table in enumerate(d.tables, 1):
        parts.append(f"\n[표 {ti}]")
        for row in table.rows:
            parts.append("| " + " | ".join(c.text.strip() for c in row.cells) + " |")
    return "\n".join(parts)


def _plain_text(p: Path) -> str:
    """UTF-8 → cp949(윈도우 한글) 순서로 읽어 본다. 둘 다 아니면 깨진 글자를 � 로 바꿔 읽는다."""
    raw = p.read_bytes()
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _json_text(p: Path) -> str:
    """보기 좋게 들여쓰기한다. JSON 이 깨져 있으면 원문 그대로."""
    text = _plain_text(p)
    try:
        return json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except json.JSONDecodeError:
        return text


EXTRACTORS = {".pdf": _pdf_text, ".docx": _docx_text, ".json": _json_text,
              ".txt": _plain_text, ".md": _plain_text}


# ──────────────────────────────────────────────────────────────
# 도구
# ──────────────────────────────────────────────────────────────
@mcp.tool()
def list_uploads(ctx: Context) -> str:
    """사용자가 채팅창에서 첨부한 문서의 파일 이름과 크기를 최근 것부터 나열한다."""
    return list_files(user_folder(UPLOAD.path, caller_id(ctx)), newest_first=True) or "첨부된 문서가 없습니다."


@mcp.tool()
def read_document(name: str, ctx: Context, offset: int = 0) -> str:
    """사용자가 첨부한 문서(pdf, docx, txt, json, md)에서 글을 뽑아 돌려준다.
    name 은 첨부 목록에 있는 파일 이름 (예: '20261206-191500_report.pdf').
    긴 문서는 일정 길이씩 나뉘어 나온다. 결과 끝에 '다음 offset' 이 있으면
    같은 name 에 그 offset 을 넣어 다시 호출해 나머지를 읽는다."""
    # ① 파일 확인
    p = safe_path(name, user_folder(UPLOAD.path, caller_id(ctx)), UPLOAD.doc_ext)
    if not p.exists():
        raise ToolError(f"'{name}' 파일이 없습니다. 첨부 목록(list_uploads)으로 이름을 확인하세요.")
    extract = EXTRACTORS.get(p.suffix.lower())
    if extract is None:
        raise ToolError(f"'{p.suffix}' 형식을 읽는 방법이 없습니다.")

    # ② 글 추출
    try:
        text = extract(p)
    except ImportError as e:
        raise ToolError(f"문서를 읽을 라이브러리가 없습니다: {e}. pip install pypdf python-docx 를 실행하세요.")
    except Exception as e:
        raise ToolError(f"문서를 읽지 못했습니다: {e!r}")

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
    return header + (chunk or "(추출된 글자가 없습니다)") + footer


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
