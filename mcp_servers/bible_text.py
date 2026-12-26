"""성경 본문 DB 의 공용 부분 : 책 이름 · 장절 읽기 · 표 만들기 · 임베딩.

(mcp_servers/bible.py 의 검색 도구와 mcp_servers/bible_load.py 의 적재 스크립트가 함께 쓴다)

  표 bible_verses (chatbot DB)
    version  'krv' (개역한글) 처럼 번역본 이름     book  1~66 (창세기 = 1, 요한계시록 = 66)
    chapter · verse                               text  본문
    embedding  qwen3-embedding 으로 만든 벡터 (halfvec : 2,000차원이 넘어도 HNSW 색인을 만들 수 있다)
"""

import re
from typing import Self

import httpx

from config import CONFIG

BIBLE = CONFIG.tools.bible
OLLAMA_URL = CONFIG.ollama.url

# (정식 이름, 줄임말, 다른 이름들)  — 순서 = 책 번호
BOOKS: list[tuple[str, str, tuple[str, ...]]] = [
    ("창세기", "창", ()), ("출애굽기", "출", ()), ("레위기", "레", ()), ("민수기", "민", ()), ("신명기", "신", ()),
    ("여호수아", "수", ()), ("사사기", "삿", ()), ("룻기", "룻", ()), ("사무엘상", "삼상", ()), ("사무엘하", "삼하", ()),
    ("열왕기상", "왕상", ()), ("열왕기하", "왕하", ()), ("역대상", "대상", ()), ("역대하", "대하", ()), ("에스라", "스", ()),
    ("느헤미야", "느", ()), ("에스더", "에", ()), ("욥기", "욥", ()), ("시편", "시", ()), ("잠언", "잠", ()),
    ("전도서", "전", ()), ("아가", "아", ()), ("이사야", "사", ()), ("예레미야", "렘", ()), ("예레미야애가", "애", ("애가",)),
    ("에스겔", "겔", ()), ("다니엘", "단", ()), ("호세아", "호", ()), ("요엘", "욜", ()), ("아모스", "암", ()),
    ("오바댜", "옵", ()), ("요나", "욘", ()), ("미가", "미", ()), ("나훔", "나", ()), ("하박국", "합", ()),
    ("스바냐", "습", ()), ("학개", "학", ()), ("스가랴", "슥", ()), ("말라기", "말", ()),
    ("마태복음", "마", ()), ("마가복음", "막", ()), ("누가복음", "눅", ()), ("요한복음", "요", ()), ("사도행전", "행", ()),
    ("로마서", "롬", ()), ("고린도전서", "고전", ()), ("고린도후서", "고후", ()), ("갈라디아서", "갈", ()), ("에베소서", "엡", ()),
    ("빌립보서", "빌", ()), ("골로새서", "골", ()), ("데살로니가전서", "살전", ()), ("데살로니가후서", "살후", ()),
    ("디모데전서", "딤전", ()), ("디모데후서", "딤후", ()), ("디도서", "딛", ()), ("빌레몬서", "몬", ()), ("히브리서", "히", ()),
    ("야고보서", "약", ()), ("베드로전서", "벧전", ()), ("베드로후서", "벧후", ()),
    ("요한일서", "요일", ("요한1서",)), ("요한이서", "요이", ("요한2서",)), ("요한삼서", "요삼", ("요한3서",)),
    ("유다서", "유", ()), ("요한계시록", "계", ("계시록",)),
]
assert len(BOOKS) == 66

BOOK_NO: dict[str, int] = {}                     # 이름 · 줄임말 → 책 번호
FULL_NAMES: set[str] = set()                     # 줄임말이 아닌 이름 (창세기 · 요한1서 …)
for _no, (_name, _abbr, _others) in enumerate(BOOKS, 1):
    for _key in (_name, _abbr, *_others):
        BOOK_NO[_key] = _no
    FULL_NAMES |= {_name, *_others}


def book_name(no: int) -> str:
    return BOOKS[no - 1][0]


def cite(book: int, chapter: int, verse: int) -> str:
    """장절을 적는다. 예) 요한복음 3:16."""
    return f"{book_name(book)} {chapter}:{verse}"


# ── 장절 읽기 ─────────────────────────────────────────────────
# 예) 요 3:16 · 요한복음 3장 16절 · 요 3:16-18 · 롬 8:28~30 · 창 1:1-2:3 · 시편 23편 · 창세기 1-3장
_NAMES = "|".join(sorted(map(re.escape, BOOK_NO), key=len, reverse=True))   # 긴 이름부터 (요한일서 > 요일 > 요)
REF_RE = re.compile(
    rf"(?<![가-힣A-Za-z])(?P<book>{_NAMES})\s*(?P<c1>\d{{1,3}})"
    r"(?:\s*(?:[:：]|(?P<unit>장|편)\s*)\s*(?P<v1>\d{1,3})\s*절?|\s*(?P<unit2>장|편))?"
    r"(?:\s*[-~–]\s*(?:(?P<c2>\d{1,3})\s*[:：]\s*)?(?P<end>\d{1,3})\s*(?:절|장|편)?)?"
)


class Ref(tuple):
    """성경 장절 : (책, 시작 장, 시작 절, 끝 장, 끝 절).

    절이 None 이면 그 장 전체다.
    """
    __slots__ = ()

    def __new__(cls, book: int, c1: int, v1: int | None, c2: int, v2: int | None) -> Self:
        return super().__new__(cls, (book, c1, v1, c2, v2))

    def __str__(self) -> str:
        book, c1, v1, c2, v2 = self
        name = book_name(book)
        unit = "편" if book == 19 else "장"         # 시편은 '편'
        if v1 is None:
            return f"{name} {c1}{unit}" if c1 == c2 else f"{name} {c1}-{c2}{unit}"
        if (c1, v1) == (c2, v2):
            return f"{name} {c1}:{v1}"
        return f"{name} {c1}:{v1}-{v2}" if c1 == c2 else f"{name} {c1}:{v1}-{c2}:{v2}"


def find_refs(text: str, full_names_only: bool = False) -> list[tuple[Ref, tuple[int, int]]]:
    """글 안의 장절 표기들을 찾는다.

    Args:
        text: 찾을 글.
        full_names_only: 정식 이름으로 쓴 것만 찾는다 ('요한복음 3:16' ○, '요 3:16' ×).
            줄임말은 일반 낱말과 겹친다 — '약 3:30'(약 3시 30분), '전 3장', '대상 3장' …

    Returns:
        [(Ref, (시작 위치, 끝 위치))].
    """
    found = []
    for m in REF_RE.finditer(text):
        book, c1 = BOOK_NO[m["book"]], int(m["c1"])
        marked = m["v1"] or m["unit"] or m["unit2"] or m["end"]
        if len(m["book"]) == 1 and not marked:   # '요 3' 처럼 한 글자 줄임말 + 숫자만 → 장절인지 알 수 없어 건너뛴다
            continue
        if full_names_only and (m["book"] not in FULL_NAMES or not marked):   # '시편 23' 처럼 장 표시가 없으면 건너뛴다
            continue
        v1 = int(m["v1"]) if m["v1"] else None
        if m["end"] is None:
            ref = Ref(book, c1, v1, c1, v1)
        elif v1 is None:                          # 창세기 1-3장
            ref = Ref(book, c1, None, max(c1, int(m["end"])), None)
        else:
            c2 = int(m["c2"]) if m["c2"] else c1
            ref = Ref(book, c1, v1, c2, int(m["end"]))
        found.append((ref, m.span()))
    return found


def parse_ref(text: str) -> Ref | None:
    """장절 하나를 읽는다. 글 전체가 장절 하나가 아니면 None."""
    refs = find_refs(text.strip())
    if len(refs) == 1 and refs[0][1] == (0, len(text.strip())):
        return refs[0][0]
    return None


# ── DB ─────────────────────────────────────────────────────────
def schema_sql() -> str:
    return f"""
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS bible_verses (
    version   TEXT     NOT NULL,                 -- 'krv' = 개역한글
    book      SMALLINT NOT NULL,                 -- 1(창세기) ~ 66(요한계시록)
    chapter   SMALLINT NOT NULL,
    verse     SMALLINT NOT NULL,
    text      TEXT     NOT NULL,
    embedding halfvec({BIBLE.embed_dim}),        -- {BIBLE.embed_model}
    PRIMARY KEY (version, book, chapter, verse)
);"""


INDEX_SQL = "CREATE INDEX IF NOT EXISTS bible_verses_embedding_idx ON bible_verses USING hnsw (embedding halfvec_cosine_ops)"


def vector_text(values: list[float]) -> str:
    """벡터를 PostgreSQL 글자 표기 '[0.1,0.2,…]' 로 바꾼다 (SQL 에서 ::halfvec 로 바꾼다)."""
    return "[" + ",".join(f"{v:.6g}" for v in values) + "]"


async def embed(client: httpx.AsyncClient, texts: list[str], query: bool = False) -> list[list[float]]:
    """Ollama 로 임베딩을 만든다.

    Args:
        client: Ollama 를 부를 HTTP 클라이언트.
        texts: 임베딩을 만들 글들.
        query: 질문이면 True. qwen3-embedding 이 권하는 지시문을 앞에 붙인다.

    Returns:
        글마다의 벡터.
    """
    if query:
        texts = [f"Instruct: {BIBLE.query_instruction}\nQuery: {t}" for t in texts]
    r = await client.post(f"{OLLAMA_URL}/api/embed", json={"model": BIBLE.embed_model, "input": texts})
    r.raise_for_status()
    vectors = r.json()["embeddings"]
    if len(vectors) != len(texts) or any(len(v) != BIBLE.embed_dim for v in vectors):
        raise ValueError(f"임베딩 모양이 다릅니다 (기대: {len(texts)}개 × {BIBLE.embed_dim}차원)")
    return vectors
