"""MCP 서버 'bible' : 성경(개역한글) 검색 (DB 에 연결돼 있으면 늘 켜짐).

도구
  search(query, limit)   장절 표기 · 단어 · 뜻으로 구절 찾기
  read(reference)        장절 범위의 본문 읽기 (예: 요 3:16-21, 시편 23편)

검색은 세 가지를 합친다
  ① 장절   : '요 3:16' · '요한복음 3장 16절' 같은 표기가 있으면 그 구절을 맨 앞에
  ② 단어   : 질문의 낱말이 들어간 구절 (많이 들어간 순)
  ③ 의미   : qwen3-embedding 벡터가 가까운 구절 ('남을 용서하는 것' → 마 18:21-22 …)
  ②와 ③은 순위를 합쳐(RRF) 위에서부터 limit 개를 돌려준다.
  ②에서 같은 수의 낱말이 든 구절끼리는 뜻이 가까운 순으로 놓는다 (책 순서로 두면 창세기가 늘 앞에 온다).

- 본문은 python -m mcp_servers.bible_load 로 넣는다 (mcp_servers/bible_load.py)
- SELECT 만 한다. 도구 호출이 드물어서 연결 풀 없이 호출마다 연결한다
- 임베딩 모델이 없거나 Ollama 가 응답하지 않으면 ①②만으로 찾는다
"""

import re

import asyncpg
import httpx
from mcp.server.mcpserver import MCPServer

from config import CONFIG
from mcp_servers.bible_text import BIBLE, Ref, book_name, cite, embed, find_refs, parse_ref, vector_text
from mcp_servers.common import ToolError, quiet_loggers

DATABASE_URL = CONFIG.database.url
RRF_K = 60                         # 순위 합치기 상수 (흔히 쓰는 값)
CANDIDATES = 50                    # 단어 · 의미 검색에서 각각 가져오는 후보 수

mcp = MCPServer("bible")
quiet_loggers("httpx")

# 낱말 끝의 조사 (단어 검색에서 '다윗이' → '다윗')
PARTICLES = ("것에", "에게서", "으로서", "으로써", "에서는", "에게", "에서", "으로", "부터", "까지", "처럼", "보다", "라는", "이란",
             "이라", "하고", "이나", "은", "는", "이", "가", "을", "를", "의", "에", "와", "과", "로", "도", "만", "나")
# 검색에 쓸모없는 말
STOPWORDS = {"성경", "말씀", "구절", "어디", "어디에", "무엇", "관련", "관한", "대해", "대한", "내용", "알려줘", "알려", "주세요",
             "있는", "있나요", "나오는", "나와", "찾아줘", "찾아", "설명", "설명해줘", "뭐야", "무슨", "어떤", "어떻게", "개역한글"}


def keywords(text: str) -> list[str]:
    """단어 검색에 쓸 낱말들을 고른다. 조사를 떼고, 한 글자 · 쓸모없는 말은 뺀다."""
    words = []
    for w in re.findall(r"[가-힣A-Za-z0-9]+", text):
        if w in STOPWORDS:
            continue
        for p in PARTICLES:
            if w.endswith(p) and len(w) - len(p) >= 2:
                w = w[:-len(p)]
                break
        if len(w) >= 2 and w not in STOPWORDS and w not in words:
            words.append(w)
    return words[:8]


def like(word: str) -> str:
    """ILIKE 패턴을 만든다. 낱말 안의 %, _ 는 글자 그대로 찾게 한다."""
    return "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def line(row: asyncpg.Record) -> str:
    return f"{cite(row['book'], row['chapter'], row['verse'])}  {row['text']}"


async def connect() -> asyncpg.Connection:
    try:
        conn = await asyncpg.connect(DATABASE_URL, timeout=5)
    except Exception as e:
        raise ToolError(f"성경 DB 에 연결할 수 없습니다: {e!r}")
    if not await conn.fetchval("SELECT to_regclass('bible_verses') IS NOT NULL"):
        await conn.close()
        raise ToolError("성경 본문이 아직 DB 에 없습니다. 서버에서 python -m mcp_servers.bible_load 를 먼저 실행해야 합니다.")
    return conn


async def fetch_ref(conn: asyncpg.Connection, ref: Ref, limit: int) -> list[asyncpg.Record]:
    book, c1, v1, c2, v2 = ref
    return await conn.fetch("""
        SELECT book, chapter, verse, text FROM bible_verses
         WHERE version = $1 AND book = $2 AND (chapter, verse) BETWEEN ($3, $4) AND ($5, $6)
         ORDER BY chapter, verse LIMIT $7""",
        BIBLE.version, book, c1, v1 or 1, c2, v2 or 999, limit)


async def query_vector(query: str) -> str | None:
    """질문의 임베딩을 만든다.

    Args:
        query: 질문.

    Returns:
        SQL 에 넣을 글자 표기. 임베딩 모델을 쓸 수 없으면 None.
    """
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            return vector_text((await embed(client, [query], query=True))[0])
    except (httpx.HTTPError, ValueError, KeyError):
        return None


async def keyword_hits(conn: asyncpg.Connection, words: list[str], vector: str | None) -> list[asyncpg.Record]:
    """낱말이 많이 들어간 순으로 구절을 찾는다.

    같으면 뜻이 가까운 순으로 놓는다 (임베딩이 없으면 책 순서).
    """
    if not words:
        return []
    n = len(words) + 2                                    # $1 = 번역본, $2.. = 낱말, ${n} = 질문 벡터
    score = " + ".join(f"(text ILIKE ${i})::int" for i in range(2, n))
    tie = f"embedding <=> ${n}::halfvec" if vector else "book, chapter, verse"
    return await conn.fetch(f"""
        SELECT book, chapter, verse, text, {score} AS hits FROM bible_verses
         WHERE version = $1 AND ({score.replace(' + ', ' OR ').replace('::int', '')})
         ORDER BY hits DESC, {tie} LIMIT {CANDIDATES}""",
        BIBLE.version, *map(like, words), *([vector] if vector else []))


async def meaning_hits(conn: asyncpg.Connection, vector: str | None) -> list[asyncpg.Record]:
    """뜻이 가까운 순으로 구절을 찾는다. 임베딩이 없으면 빈 목록."""
    if not vector:
        return []
    async with conn.transaction():
        await conn.execute("SET LOCAL hnsw.ef_search = 100")
        return await conn.fetch(f"""
            SELECT book, chapter, verse, text FROM bible_verses
             WHERE version = $1 AND embedding IS NOT NULL
             ORDER BY embedding <=> $2::halfvec LIMIT {CANDIDATES}""",
            BIBLE.version, vector)


def fuse(*ranked_lists: list[asyncpg.Record]) -> list[asyncpg.Record]:
    """여러 순위 목록을 하나로 합친다 (Reciprocal Rank Fusion)."""
    score, rows = {}, {}
    for ranked in ranked_lists:
        for rank, row in enumerate(ranked):
            key = (row["book"], row["chapter"], row["verse"])
            score[key] = score.get(key, 0) + 1 / (RRF_K + rank + 1)
            rows[key] = row
    return [rows[k] for k in sorted(score, key=score.get, reverse=True)]


@mcp.tool()
async def search(query: str, limit: int = 10) -> str:
    """성경(개역한글)에서 구절을 찾는다.

    성경 구절 · 인물 · 사건 · 주제 · 가르침을 물을 때 먼저 사용한다.
    장절 표기가 있으면 그 구절을, 없으면 낱말과 뜻이 가까운 구절을 관련 높은 순으로 돌려준다.

    Args:
        query: 질문을 그대로 넣어도 된다 (예: '원수를 사랑하라는 말씀', '다윗과 골리앗', '요 3:16').
        limit: 찾을 구절 수.
    """
    limit = max(1, min(int(limit), BIBLE.max_limit))
    conn = await connect()
    try:
        refs = find_refs(query)
        parts, seen = [], set()
        for ref, _ in refs[:5]:
            rows = await fetch_ref(conn, ref, limit)
            seen |= {(r["book"], r["chapter"], r["verse"]) for r in rows}
            parts.append(f"[{ref}]\n" + ("\n".join(map(line, rows)) if rows else "(그런 장절이 없습니다)"))

        rest = query
        for _, (start, end) in reversed(refs):
            rest = rest[:start] + " " + rest[end:]
        if len(rest.strip()) >= 2:
            vector = await query_vector(rest.strip())
            found = fuse(await keyword_hits(conn, keywords(rest), vector), await meaning_hits(conn, vector))
            found = [r for r in found if (r["book"], r["chapter"], r["verse"]) not in seen][:limit]
            if found:
                parts.append("[관련 구절 (관련 높은 순)]\n" + "\n".join(map(line, found)))
    finally:
        await conn.close()

    if not parts:
        return f"성경({BIBLE.version_name})에서 '{query}' 와 관련된 구절을 찾지 못했습니다."
    return (f"성경({BIBLE.version_name}) 검색 '{query}'\n"
            "앞뒤 문맥이 필요하면 read 로 그 장을 읽으세요.\n\n" + "\n\n".join(parts))


@mcp.tool()
async def read(reference: str) -> str:
    """성경(개역한글) 본문을 장절로 읽는다.

    앞뒤 문맥을 확인하거나 한 장 전체를 볼 때 사용한다.

    Args:
        reference: 장절. 예: '요 3:16-21', '요한복음 3장', '시편 23편', '창 1:1-2:3', '롬 8:28~39'.
    """
    ref = parse_ref(reference)
    if ref is None:
        raise ToolError("장절을 알아볼 수 없습니다. '요 3:16-21', '시편 23편', '창세기 1장' 처럼 써 주세요.")
    conn = await connect()
    try:
        rows = await fetch_ref(conn, ref, BIBLE.max_verses + 1)
    finally:
        await conn.close()
    if not rows:
        return f"{ref} 은(는) 성경({BIBLE.version_name})에 없는 장절입니다."
    more = len(rows) > BIBLE.max_verses
    rows = rows[:BIBLE.max_verses]
    text = "\n".join(f"{r['chapter']}:{r['verse']}  {r['text']}" for r in rows)
    tail = f"\n\n(길어서 {BIBLE.max_verses}절까지만 보였습니다. 이어서 읽으려면 {book_name(ref[0])} {rows[-1]['chapter']}:{rows[-1]['verse'] + 1} 부터 다시 부르세요.)" if more else ""
    return f"{ref} ({BIBLE.version_name})\n{text}{tail}"


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
