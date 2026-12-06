"""
MCP 서버 : 챗봇 도구 상자  (mcp 2.x / MCPServer)
================================================

agent_main.py 가 이 파일을 '자식 프로세스'로 띄우고 stdio(표준 입출력)로 대화한다.
따라서 이 파일을 직접 실행할 일은 없다.
모델에게는 도구 이름 앞에 서버 이름이 붙어 보인다 (예: notes__web_search).

[도구 목록]
  분류        도구                              하는 일
  ─────────  ────────────────────────────────  ──────────────────────────────────────────
  기본        now()                             현재 한국 시각
  학습 노트   list_notes()                      notes/ 폴더의 파일 목록
              read_note(name)                   notes/ 안의 파일 하나 읽기
              save_note(name, content)          notes/ 에 .md · .html · .txt 저장 (덮어쓰기)
  첨부 문서   list_uploads()                    uploads/ 폴더(채팅창에서 첨부한 파일) 목록
              read_document(name, offset)       pdf · docx · txt · json · md 에서 글을 뽑아 읽기
  웹 검색 *   web_search(query, max_results)    웹 전체 검색 (ddgs : 검색 엔진을 API 키 없이 사용)
  대화 기록 * search_history(query, limit)      PostgreSQL 에 저장된 이전 대화에서 검색

  * 표시 도구는 화면의 스위치를 켰을 때만 agent_main.py 가 모델에게 보여 준다.

[안전장치]
  - 파일 작업은 notes/ · uploads/ 폴더 바로 아래로 제한한다 (../ 같은 경로 탈출 차단)
  - notes/ 에 저장 가능한 확장자는 .md / .html / .txt 뿐이다
  - uploads/ 는 읽기만 한다 (저장은 agent_main.py 의 /api/upload 가 담당)
  - 긴 문서는 CHUNK_CHARS 글자씩 잘라 돌려주고, 이어 읽을 offset 을 알려 준다
  - search_history 는 SELECT 만 한다 (저장은 agent_main.py 가 담당)
  - 오류는 ToolError 로 던진다 → 모델이 오류 글을 읽고 다른 방법을 시도할 수 있다
"""

# ──────────────────────────────────────────────────────────────
# 0. 모듈 import
#    pypdf · python-docx · ddgs · asyncpg 는 각 도구 안에서 import 한다.
#    (라이브러리 하나가 없어도 MCP 서버 전체가 죽지 않고, 그 도구만 오류를 내도록)
# ──────────────────────────────────────────────────────────────
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError   # 모델에게 보여 줄 오류 메시지


# ──────────────────────────────────────────────────────────────
# 1. 설정값
# ──────────────────────────────────────────────────────────────
KST = timezone(timedelta(hours=9))

# 폴더 (agent_main.py 의 UPLOAD_DIR 과 같은 폴더를 써야 한다)
BASE_DIR = Path(__file__).parent
NOTES_DIR = BASE_DIR / "notes"
UPLOAD_DIR = BASE_DIR / "uploads"
NOTES_DIR.mkdir(exist_ok=True)
UPLOAD_DIR.mkdir(exist_ok=True)

# 확장자
NOTE_EXT = {".md", ".html", ".txt"}                    # 노트로 저장 · 읽기 가능
DOC_EXT = {".pdf", ".docx", ".txt", ".json", ".md"}    # 첨부 문서로 읽기 가능

# 첨부 문서 읽기
CHUNK_CHARS = 6000   # read_document 가 한 번에 돌려줄 글자 수 (agent_main 의 MAX_TOOL_CHARS 보다 작게)

# 웹 검색
SEARCH_MAX_RESULTS = 20    # 결과 개수 상한 (화면 슬라이더 최댓값과 같게)
SEARCH_TIME_BUDGET = 30    # 초 : 이 시간 안에 결과를 못 받으면 포기
SEARCH_RETRY_PAUSE = 0.3   # 초 : 시도 사이 쉬는 시간
# 키 없이 검색 사이트를 직접 읽는 방식이라 같은 요청도 가끔 '결과 없음'이 난다.
# 그래서 (엔진, 지역) 조합을 바꿔 가며 결과가 나올 때까지 차례로 시도한다.
# ddgs 9.16 의 엔진: auto · brave · duckduckgo · mojeek · startpage · wikipedia · yahoo
SEARCH_ATTEMPTS: list[tuple[str, str | None]] = [
    ("auto", None), ("yahoo", None), ("auto", "kr-kr"), ("yahoo", "us-en"),
    ("auto", "us-en"), ("startpage", None), ("yahoo", "kr-kr"), ("duckduckgo", None),
    ("brave", None), ("mojeek", None), ("auto", None), ("auto", "kr-kr"),
]

# 대화 기록 DB (agent_main.py 와 같은 DB)
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql:///chatbot")
HISTORY_MAX_LIMIT = 30      # search_history 가 돌려줄 최대 메시지 수
HISTORY_MAX_WORDS = 5       # 검색어에서 쓰는 최대 단어 수
HISTORY_MSG_CHARS = 800     # 메시지 하나당 최대 글자 수

# 웹 검색 라이브러리가 요청마다 남기는 INFO 로그가 서버 콘솔을 덮지 않도록
for _logger_name in ("primp", "ddgs"):
    logging.getLogger(_logger_name).setLevel(logging.WARNING)

mcp = MCPServer("notes")


# ──────────────────────────────────────────────────────────────
# 2. 경로 안전장치
# ──────────────────────────────────────────────────────────────
def _safe_path(name: str, folder: Path = NOTES_DIR, allowed: set[str] = NOTE_EXT) -> Path:
    """파일 이름을 folder 바로 아래의 경로로 바꾼다.
    폴더 밖을 가리키거나(../, 하위 폴더, 절대 경로) 확장자가 allowed 에 없으면 ToolError."""
    p = (folder / name).resolve()
    if p.parent != folder.resolve():
        raise ToolError(f"{folder.name} 폴더 바로 아래의 파일 이름만 쓸 수 있습니다.")
    if p.suffix.lower() not in allowed:
        raise ToolError(f"확장자는 {sorted(allowed)} 중 하나여야 합니다.")
    return p


# ──────────────────────────────────────────────────────────────
# 3. 문서 → 글 추출  (read_document 가 확장자별로 골라 쓴다)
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


EXTRACTORS = {
    ".pdf": _pdf_text,
    ".docx": _docx_text,
    ".json": _json_text,
    ".txt": _plain_text,
    ".md": _plain_text,
}


# ──────────────────────────────────────────────────────────────
# 4. 웹 검색 · 대화 기록 도우미
# ──────────────────────────────────────────────────────────────
def _search_with_retry(query: str, n: int) -> tuple[list[dict], int]:
    """SEARCH_ATTEMPTS 의 (엔진, 지역)을 차례로 시도해 처음으로 결과가 나온 목록을 돌려준다.
    돌려주는 값: (결과 목록, 시도 횟수).  끝내 못 받으면 결과 목록은 빈 리스트."""
    from ddgs import DDGS                    # pip install "ddgs>=9.16"

    started = time.monotonic()
    tried = 0
    for backend, region in SEARCH_ATTEMPTS:
        if time.monotonic() - started > SEARCH_TIME_BUDGET:
            break
        tried += 1
        try:
            kwargs = {"region": region} if region else {}
            results = DDGS(timeout=8).text(query, max_results=n, backend=backend, **kwargs)
        except Exception:                    # 'No results found' 등 → 다음 조합으로
            results = []
        if results:
            return results, tried
        time.sleep(SEARCH_RETRY_PAUSE)
    return [], tried


def _format_search_results(query: str, results: list[dict]) -> str:
    """검색 결과를 모델이 출처 번호([1], [2] …)로 인용하기 쉬운 글로 만든다."""
    lines = [f"웹 검색 '{query}' 상위 {len(results)}개 결과 (답변에 [번호] 로 출처를 표시하세요)"]
    for i, r in enumerate(results, 1):
        lines.append(
            f"\n[{i}] {r.get('title', '').strip()}"
            f"\n주소: {r.get('href', '')}"
            f"\n{r.get('body', '').strip()}"
        )
    return "\n".join(lines)


def _format_history_row(row) -> str:
    """DB 메시지 한 줄 → '[날짜 · 대화 제목 · 누가]\n내용'"""
    when = row["created_at"].astimezone(KST).strftime("%Y-%m-%d %H:%M")
    who = "사용자" if row["role"] == "user" else "어시스턴트"
    text = row["content"]
    if len(text) > HISTORY_MSG_CHARS:
        text = text[:HISTORY_MSG_CHARS] + "…"
    return f"\n[{when} · 대화 '{row['title']}' · {who}]\n{text}"


# ──────────────────────────────────────────────────────────────
# 5. 도구 : 기본
# ──────────────────────────────────────────────────────────────
@mcp.tool()
def now() -> str:
    """현재 한국 시각(KST)을 'YYYY-MM-DD HH:MM (요일)' 형식으로 돌려준다."""
    t = datetime.now(KST)
    return t.strftime("%Y-%m-%d %H:%M ") + "월화수목금토일"[t.weekday()] + "요일"


# ──────────────────────────────────────────────────────────────
# 6. 도구 : 학습 노트 (notes/)
# ──────────────────────────────────────────────────────────────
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


# ──────────────────────────────────────────────────────────────
# 7. 도구 : 첨부 문서 (uploads/, 읽기 전용)
# ──────────────────────────────────────────────────────────────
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
    # ① 파일 확인
    p = _safe_path(name, UPLOAD_DIR, DOC_EXT)
    if not p.exists():
        raise ToolError(f"'{name}' 파일이 없습니다. list_uploads 로 이름을 확인하세요.")

    # ② 확장자에 맞는 방법으로 글 추출
    try:
        text = EXTRACTORS[p.suffix.lower()](p)
    except ImportError as e:
        raise ToolError(f"문서를 읽을 라이브러리가 없습니다: {e}. "
                        "pip install pypdf python-docx 를 실행하세요.")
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
        footer = f"\n\n…(계속) 다음 offset={end} 으로 read_document 를 다시 호출하세요."
    else:
        footer = "\n\n(문서 끝)"
    return header + (chunk or "(추출된 글자가 없습니다)") + footer


# ──────────────────────────────────────────────────────────────
# 8. 도구 : 웹 검색  (화면의 '웹 검색' 스위치를 켰을 때만 모델에게 보임)
# ──────────────────────────────────────────────────────────────
@mcp.tool()
def web_search(query: str, max_results: int = 5) -> str:
    """웹 전체를 검색해 상위 결과의 제목 · 주소 · 요약을 돌려준다.
    대화 · 첨부 문서 · 이전 대화 기록에 근거가 없거나 최신 정보가 필요할 때 사용한다.
    query 는 핵심 단어 위주로 짧게 쓴다 (예: '2026 노벨 물리학상 수상자')."""
    # max_results 는 agent_main.py 가 화면 슬라이더 값으로 덮어써서 보낸다
    n = max(1, min(int(max_results), SEARCH_MAX_RESULTS))
    results, tried = _search_with_retry(query, n)
    if not results:
        raise ToolError(f"'{query}' 웹 검색 결과를 받지 못했습니다 ({tried}번 시도). "
                        "검색어를 더 짧게 바꾸거나 영어로 다시 검색해 보세요.")
    return _format_search_results(query, results[:n])


# ──────────────────────────────────────────────────────────────
# 9. 도구 : 이전 대화 검색  (첫 화면에서 '이전 대화 참조'를 켰을 때만 모델에게 보임)
# ──────────────────────────────────────────────────────────────
@mcp.tool()
async def search_history(query: str, limit: int = 10) -> str:
    """PostgreSQL 에 저장된 '이전 대화'에서 query 의 단어가 들어간 메시지를 찾아 돌려준다.
    사용자가 예전에 했던 이야기, 지난번 답변, 저장한 정보 등을 물을 때 사용한다.
    query 는 공백으로 나눈 단어가 모두 들어간 메시지를 찾는다 (예: '프로젝트 마감일')."""
    import asyncpg                           # pip install asyncpg

    # ① 단어마다 'content ILIKE %단어%' 조건을 AND 로 잇는다.
    #    단어 값은 $1, $2 … 자리표시자로 넘기므로 SQL 주입이 생기지 않는다.
    #    (SQL 문자열에 직접 들어가는 limit 은 int 로 바꾼 숫자라 안전하다)
    words = query.split()[:HISTORY_MAX_WORDS] or [query]
    limit = max(1, min(int(limit), HISTORY_MAX_LIMIT))
    where = " AND ".join(f"m.content ILIKE ${i}" for i in range(1, len(words) + 1))
    sql = f"""
        SELECT m.role, m.content, m.created_at, s.title
          FROM chat_messages m
          JOIN chat_sessions s ON s.id = m.session_id
         WHERE {where}
         ORDER BY m.created_at DESC, m.id DESC
         LIMIT {limit}"""

    # ② 실행 (도구 호출이 드물어서 풀 없이 그때그때 연결한다)
    try:
        conn = await asyncpg.connect(DATABASE_URL, timeout=5)
    except Exception as e:
        raise ToolError(f"대화 기록 DB 에 연결할 수 없습니다: {e!r}")
    try:
        rows = await conn.fetch(sql, *[f"%{w}%" for w in words])
    finally:
        await conn.close()

    # ③ 결과 글 만들기
    if not rows:
        return f"이전 대화에서 '{query}' 를 찾지 못했습니다."
    header = f"이전 대화 검색 '{query}' : {len(rows)}건 (최근 순)"
    return "\n".join([header] + [_format_history_row(r) for r in rows])


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
