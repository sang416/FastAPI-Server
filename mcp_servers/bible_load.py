"""
성경 본문을 chatbot DB 에 넣고 의미 검색용 임베딩을 만든다  (한 번만 돌리면 된다)

    python -m mcp_servers.bible_load              config.json 의 tools.bible.source_url 에서 받는다
    python -m mcp_servers.bible_load 파일.json     내려받아 둔 파일을 쓴다
    python -m mcp_servers.bible_load --reembed    임베딩만 처음부터 다시 만든다 (임베딩 모델을 바꿨을 때)

- JSON 모양 : [{"name": "창세기", "chapters": [["1절", "2절", …], …]}, …] 66권 (github.com/thiagobodruk/bible)
- 중간에 멈춰도 된다. 다시 돌리면 임베딩이 없는 구절부터 이어서 만든다.
- 개역한글 31,103절 × qwen3-embedding:4b 는 이 맥에서 약 33분 (2026-12-21 실측).
"""

import argparse
import asyncio
import json
import time
from pathlib import Path

import asyncpg
import httpx

from config import CONFIG
from mcp_servers.bible_text import BIBLE, BOOKS, INDEX_SQL, embed, schema_sql, vector_text

BATCH = 64                        # 임베딩을 한 번에 만드는 구절 수


def read_source(source: str | None) -> list[dict]:
    if source and Path(source).exists():
        raw = Path(source).read_bytes()
    else:
        url = source or BIBLE.source_url
        print(f"내려받는 중: {url}")
        r = httpx.get(url, timeout=60, follow_redirects=True)
        r.raise_for_status()
        raw = r.content
    books = json.loads(raw.decode("utf-8-sig"))
    if len(books) != 66:
        raise SystemExit(f"책이 66권이 아닙니다: {len(books)}권")
    return books


def rows_from(books: list[dict]) -> list[tuple]:
    rows = []
    for no, book in enumerate(books, 1):
        for c, chapter in enumerate(book["chapters"], 1):
            for v, text in enumerate(chapter, 1):
                text = " ".join(str(text).split())
                if text:
                    rows.append((BIBLE.version, no, c, v, text))
    return rows


async def main(source: str | None, reembed: bool) -> None:
    conn = await asyncpg.connect(CONFIG.database.url)
    try:
        await conn.execute(schema_sql())
        if not reembed:
            rows = rows_from(read_source(source))
            # 본문이 바뀐 구절만 임베딩을 지운다 → 그 구절만 다시 만든다
            await conn.executemany("""
                INSERT INTO bible_verses (version, book, chapter, verse, text) VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (version, book, chapter, verse) DO UPDATE
                   SET text = EXCLUDED.text, embedding = NULL
                 WHERE bible_verses.text IS DISTINCT FROM EXCLUDED.text""", rows)
            print(f"본문: {len(rows):,}절 ({BOOKS[0][0]} ~ {BOOKS[-1][0]})")
        else:
            await conn.execute("UPDATE bible_verses SET embedding = NULL WHERE version = $1", BIBLE.version)

        todo = await conn.fetch("""SELECT book, chapter, verse, text FROM bible_verses
                                    WHERE version = $1 AND embedding IS NULL ORDER BY book, chapter, verse""", BIBLE.version)
        print(f"임베딩 만들 구절: {len(todo):,}절 ({BIBLE.embed_model})")
        started = time.monotonic()
        async with httpx.AsyncClient(timeout=300) as client:
            for i in range(0, len(todo), BATCH):
                batch = todo[i:i + BATCH]
                vectors = await embed(client, [r["text"] for r in batch])
                await conn.executemany(
                    "UPDATE bible_verses SET embedding = $5::halfvec WHERE version = $1 AND book = $2 AND chapter = $3 AND verse = $4",
                    [(BIBLE.version, r["book"], r["chapter"], r["verse"], vector_text(v)) for r, v in zip(batch, vectors)])
                done = i + len(batch)
                if done % (BATCH * 20) < BATCH or done == len(todo):
                    rate = done / max(time.monotonic() - started, 1e-6)
                    print(f"  {done:,}/{len(todo):,}절  ({rate:.1f}절/초, 남은 시간 약 {(len(todo) - done) / rate / 60:.0f}분)", flush=True)

        print("검색 색인(HNSW) 만드는 중…", flush=True)
        await conn.execute(INDEX_SQL)
        await conn.execute("ANALYZE bible_verses")
        total, embedded = await conn.fetchrow(
            "SELECT count(*), count(embedding) FROM bible_verses WHERE version = $1", BIBLE.version)
        print(f"끝: {total:,}절, 임베딩 {embedded:,}절")
    finally:
        await conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="성경 본문을 DB 에 넣고 임베딩을 만든다")
    ap.add_argument("source", nargs="?", help="JSON 파일 경로나 주소 (없으면 config 의 source_url)")
    ap.add_argument("--reembed", action="store_true", help="임베딩만 처음부터 다시 만든다")
    args = ap.parse_args()
    asyncio.run(main(args.source, args.reembed))
