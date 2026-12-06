"""
예시 MCP 서버 : 학습 노트 도구 상자  (mcp 2.x / MCPServer)
==========================================================

agent_main.py 가 이 파일을 '자식 프로세스'로 띄우고 stdio(표준 입출력)로 대화한다.
따라서 이 파일을 직접 실행할 일은 없다.

제공하는 도구 8개
  now()                          : 현재 한국 시각
  list_notes()                   : notes/ 폴더의 파일 목록
  read_note(name)                : notes/ 안의 파일 하나 읽기
  save_note(name, content)       : notes/ 안에 .md 또는 .html 파일 저장 (덮어쓰기)
  list_uploads()                 : uploads/ 폴더(브라우저에서 첨부한 파일)의 목록
  read_document(name, offset)    : uploads/ 안의 pdf · docx · txt · json · md 파일에서 글을 뽑아 읽기
  web_search(query, max_results) : 웹 전체 검색 (ddgs : 여러 검색 엔진을 키 없이 사용)
  search_history(query, limit)   : PostgreSQL 에 저장된 이전 대화에서 검색

※ web_search / search_history 는 화면의 스위치를 켰을 때만 agent_main.py 가 모델에게 보여 준다.

안전장치
  - 파일 작업은 notes/ · uploads/ 폴더 안으로 제한한다 (../ 같은 경로 탈출 차단)
  - 저장 가능한 확장자는 .md / .html / .txt 뿐이다
  - uploads/ 는 읽기만 한다 (저장은 agent_main.py 의 /api/upload 가 담당)
  - 긴 문서는 한 번에 CHUNK_CHARS 글자씩 잘라 돌려주고, 다음 offset 을 알려 준다
  - search_history 는 SELECT 만 한다 (저장은 agent_main.py 가 담당)
"""

import json
import logging
import os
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

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql:///chatbot")   # agent_main.py 와 같은 DB
SEARCH_MAX = 20                                                    # 웹 검색 결과 최대 개수
# 키 없이 검색 사이트를 직접 읽는 방식이라 같은 요청도 가끔 '결과 없음'이 난다.
# 그래서 (엔진, 지역) 조합을 바꿔 가며 결과가 나올 때까지 차례로 시도한다.
SEARCH_ATTEMPTS = [
    ("auto", None), ("yahoo", None), ("auto", "kr-kr"), ("yahoo", "us-en"),
    ("auto", "us-en"), ("startpage", None), ("yahoo", "kr-kr"), ("duckduckgo", None),
    ("brave", None), ("mojeek", None), ("auto", None), ("auto", "kr-kr"),
]   # ddgs 9.16 의 엔진: auto · brave · duckduckgo · mojeek · startpage · wikipedia · yahoo
SEARCH_TIME_BUDGET = 30   # 초 : 이 시간 안에 결과를 못 찾으면 포기

mcp = MCPServer("notes")

# 웹 검색 라이브러리가 요청마다 남기는 INFO 로그가 서버 콘솔을 덮지 않도록
for _name in ("primp", "ddgs"):
    logging.getLogger(_name).setLevel(logging.WARNING)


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


@mcp.tool()
def web_search(query: str, max_results: int = 5) -> str:
    """웹 전체를 검색해 상위 결과의 제목 · 주소 · 요약을 돌려준다.
    대화 · 첨부 문서 · 이전 대화 기록에 근거가 없거나 최신 정보가 필요할 때 사용한다.
    query 는 핵심 단어 위주로 짧게 쓴다 (예: '2026 노벨 물리학상 수상자')."""
    import time
    from ddgs import DDGS                    # pip install -U ddgs
    n = max(1, min(int(max_results), SEARCH_MAX))
    results, tried = [], 0
    started = time.monotonic()
    for backend, region in SEARCH_ATTEMPTS:
        if time.monotonic() - started > SEARCH_TIME_BUDGET:
            break
        tried += 1
        try:
            kw = {"region": region} if region else {}
            results = DDGS(timeout=8).text(query, max_results=n, backend=backend, **kw)
        except Exception:                    # 'No results found' 등 → 다음 조합으로
            results = []
        if results:
            break
        time.sleep(0.3)
    if not results:
        raise ToolError(f"'{query}' 웹 검색 결과를 받지 못했습니다 ({tried}번 시도). "
                        "검색어를 더 짧게 바꾸거나 영어로 다시 검색해 보세요.")

    lines = [f"웹 검색 '{query}' 상위 {len(results[:n])}개 결과 (답변에 [번호] 로 출처를 표시하세요)"]
    for i, r in enumerate(results[:n], 1):
        lines.append(f"\n[{i}] {r.get('title', '').strip()}\n주소: {r.get('href', '')}\n{r.get('body', '').strip()}")
    return "\n".join(lines)


@mcp.tool()
async def search_history(query: str, limit: int = 10) -> str:
    """PostgreSQL 에 저장된 '이전 대화'에서 query 의 단어가 들어간 메시지를 찾아 돌려준다.
    사용자가 예전에 했던 이야기, 지난번 답변, 저장한 정보 등을 물을 때 사용한다.
    query 는 공백으로 나눈 단어가 모두 들어간 메시지를 찾는다 (예: '프로젝트 마감일')."""
    import asyncpg                           # pip install asyncpg
    words = [w for w in query.split() if w][:5] or [query]
    limit = max(1, min(int(limit), 30))
    where = " AND ".join(f"m.content ILIKE ${i}" for i in range(1, len(words) + 1))
    sql = f"""SELECT m.role, m.content, m.created_at, s.title
                FROM chat_messages m JOIN chat_sessions s ON s.id = m.session_id
               WHERE {where}
               ORDER BY m.created_at DESC, m.id DESC LIMIT {limit}"""
    try:
        conn = await asyncpg.connect(DATABASE_URL, timeout=5)
    except Exception as e:
        raise ToolError(f"대화 기록 DB 에 연결할 수 없습니다: {e!r}")
    try:
        rows = await conn.fetch(sql, *[f"%{w}%" for w in words])
    finally:
        await conn.close()
    if not rows:
        return f"이전 대화에서 '{query}' 를 찾지 못했습니다."
    out = [f"이전 대화 검색 '{query}' : {len(rows)}건 (최근 순)"]
    for r in rows:
        when = r["created_at"].astimezone(KST).strftime("%Y-%m-%d %H:%M")
        who = "사용자" if r["role"] == "user" else "어시스턴트"
        text = r["content"] if len(r["content"]) <= 800 else r["content"][:800] + "…"
        out.append(f"\n[{when} · 대화 '{r['title']}' · {who}]\n{text}")
    return "\n".join(out)


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
