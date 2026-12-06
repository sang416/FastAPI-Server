"""
예시 MCP 서버 : 학습 노트 도구 상자  (mcp 2.x / MCPServer)
==========================================================

agent_main.py 가 이 파일을 '자식 프로세스'로 띄우고 stdio(표준 입출력)로 대화한다.
따라서 이 파일을 직접 실행할 일은 없다.

제공하는 도구 6개
  now()                          : 현재 한국 시각
  list_notes()                   : notes/ 폴더의 파일 목록
  read_note(name)                : notes/ 안의 파일 하나 읽기
  save_note(name, content)       : notes/ 안에 .md 또는 .html 파일 저장 (덮어쓰기)
  list_uploads()                 : uploads/ 폴더(브라우저에서 첨부한 파일)의 목록
  read_document(name, offset)    : uploads/ 안의 pdf · docx · txt · json · md 파일에서 글을 뽑아 읽기

안전장치
  - 파일 작업은 notes/ · uploads/ 폴더 안으로 제한한다 (../ 같은 경로 탈출 차단)
  - 저장 가능한 확장자는 .md / .html / .txt 뿐이다
  - uploads/ 는 읽기만 한다 (저장은 agent_main.py 의 /api/upload 가 담당)
  - 긴 문서는 한 번에 CHUNK_CHARS 글자씩 잘라 돌려주고, 다음 offset 을 알려 준다
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError   # 모델에게 보여 줄 오류 메시지

BASE_DIR = Path(__file__).parent
NOTES_DIR = BASE_DIR / "notes"
UPLOAD_DIR = BASE_DIR / "uploads"          # agent_main.py 의 UPLOAD_DIR 과 같은 폴더
NOTES_DIR.mkdir(exist_ok=True)
UPLOAD_DIR.mkdir(exist_ok=True)

ALLOWED_EXT = {".md", ".html", ".txt"}                      # 노트로 저장 가능한 확장자
DOC_EXT = {".pdf", ".docx", ".txt", ".json", ".md"}         # 첨부 문서로 읽을 수 있는 확장자
CHUNK_CHARS = 6000   # read_document 가 한 번에 돌려줄 글자 수 (agent_main 의 MAX_TOOL_CHARS 보다 작게)
KST = timezone(timedelta(hours=9))

mcp = MCPServer("notes")


def _safe_path(name: str, folder: Path = NOTES_DIR, allowed: set[str] = ALLOWED_EXT) -> Path:
    """파일 이름을 folder 안의 경로로 바꾼다. 폴더 밖을 가리키거나 확장자가 다르면 오류."""
    p = (folder / name).resolve()
    if p.parent != folder.resolve():
        raise ToolError(f"{folder.name} 폴더 바로 아래의 파일 이름만 쓸 수 있습니다.")
    if p.suffix.lower() not in allowed:
        raise ToolError(f"확장자는 {sorted(allowed)} 중 하나여야 합니다.")
    return p


# ──────────────────────────────────────────────────────────────
# 문서 → 글 추출
# ──────────────────────────────────────────────────────────────
def _pdf_text(p: Path) -> str:
    from pypdf import PdfReader        # pip install pypdf
    reader = PdfReader(p)
    pages = []
    for i, page in enumerate(reader.pages, 1):
        text = (page.extract_text() or "").strip()
        pages.append(f"[페이지 {i}]\n{text or '(글자 없음: 스캔 이미지일 수 있음)'}")
    return "\n\n".join(pages)


def _docx_text(p: Path) -> str:
    import docx                        # pip install python-docx
    d = docx.Document(p)
    parts = []
    for para in d.paragraphs:
        if not para.text.strip():
            continue
        style = (para.style.name or "").lower() if para.style else ""
        if style.startswith("heading"):                 # 제목은 마크다운 # 로 표시
            level = "".join(c for c in style if c.isdigit()) or "1"
            parts.append("#" * min(int(level), 6) + " " + para.text)
        else:
            parts.append(para.text)
    for ti, table in enumerate(d.tables, 1):            # 표는 | 로 구분한 줄로
        parts.append(f"\n[표 {ti}]")
        for row in table.rows:
            parts.append("| " + " | ".join(c.text.strip() for c in row.cells) + " |")
    return "\n".join(parts)


def _plain_text(p: Path) -> str:
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "cp949"):                  # 윈도우 한글 파일(cp949)도 읽어 본다
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _json_text(p: Path) -> str:
    text = _plain_text(p)
    try:                                                # 보기 좋게 들여쓰기 (실패하면 원문 그대로)
        return json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except json.JSONDecodeError:
        return text


EXTRACTORS = {".pdf": _pdf_text, ".docx": _docx_text, ".json": _json_text,
              ".txt": _plain_text, ".md": _plain_text}


# ──────────────────────────────────────────────────────────────
# 도구
# ──────────────────────────────────────────────────────────────
@mcp.tool()
def now() -> str:
    """현재 한국 시각(KST)을 'YYYY-MM-DD HH:MM (요일)' 형식으로 돌려준다."""
    t = datetime.now(KST)
    return t.strftime("%Y-%m-%d %H:%M ") + "월화수목금토일"[t.weekday()] + "요일"


@mcp.tool()
def list_notes() -> str:
    """notes 폴더에 저장된 학습 노트 파일 이름과 크기(바이트)를 나열한다."""
    files = sorted(f for f in NOTES_DIR.iterdir() if f.is_file())
    if not files:
        return "저장된 노트가 없습니다."
    return "\n".join(f"{f.name} ({f.stat().st_size} bytes)" for f in files)


@mcp.tool()
def read_note(name: str) -> str:
    """notes 폴더 안의 파일 하나를 읽어 내용을 돌려준다. name 예: 'rag-basics.md'"""
    p = _safe_path(name)
    if not p.exists():
        raise ToolError(f"'{name}' 파일이 없습니다.")
    return p.read_text(encoding="utf-8")


@mcp.tool()
def save_note(name: str, content: str) -> str:
    """학습 노트를 notes 폴더에 저장한다(같은 이름이면 덮어씀).
    name 은 'vector-db-intro.html' 처럼 .md / .html / .txt 확장자를 붙인다."""
    p = _safe_path(name)
    p.write_text(content, encoding="utf-8")
    return f"저장 완료: notes/{p.name} ({len(content.encode('utf-8'))} bytes)"


@mcp.tool()
def list_uploads() -> str:
    """사용자가 채팅창에서 첨부한 문서(uploads 폴더)의 파일 이름과 크기를 나열한다."""
    files = sorted((f for f in UPLOAD_DIR.iterdir() if f.is_file()),
                   key=lambda f: f.stat().st_mtime, reverse=True)       # 최근 것부터
    if not files:
        return "첨부된 문서가 없습니다."
    return "\n".join(f"{f.name} ({f.stat().st_size} bytes)" for f in files)


@mcp.tool()
def read_document(name: str, offset: int = 0) -> str:
    """사용자가 첨부한 문서(pdf, docx, txt, json, md)에서 글을 뽑아 돌려준다.
    name 은 uploads 폴더의 파일 이름 (예: '20261206-191500_report.pdf').
    긴 문서는 6000자씩 나뉘어 나온다. 결과 끝에 '다음 offset' 이 있으면
    같은 name 에 그 offset 을 넣어 다시 호출해 나머지를 읽는다."""
    p = _safe_path(name, UPLOAD_DIR, DOC_EXT)
    if not p.exists():
        raise ToolError(f"'{name}' 파일이 없습니다. list_uploads 로 이름을 확인하세요.")
    try:
        text = EXTRACTORS[p.suffix.lower()](p)
    except ImportError as e:
        raise ToolError(f"문서를 읽을 라이브러리가 없습니다: {e}. "
                        "pip install pypdf python-docx 를 실행하세요.")
    except Exception as e:
        raise ToolError(f"문서를 읽지 못했습니다: {e!r}")

    total = len(text)
    offset = max(0, int(offset))
    if offset >= total and total:
        raise ToolError(f"offset 이 문서 길이({total}자)를 넘었습니다. 이미 끝까지 읽었습니다.")
    chunk = text[offset:offset + CHUNK_CHARS]
    end = offset + len(chunk)
    header = f"[{p.name}] 전체 {total}자 중 {offset}~{end}자\n\n"
    footer = (f"\n\n…(계속) 다음 offset={end} 으로 read_document 를 다시 호출하세요."
              if end < total else "\n\n(문서 끝)")
    return header + (chunk or "(추출된 글자가 없습니다)") + footer


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
