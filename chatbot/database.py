"""
대화 기록 DB (PostgreSQL) : 질문 · 답변 저장, 최근 대화 불러오기

DB 에 연결하지 못해도 챗봇은 동작한다 (저장 · 이전 대화 참조만 꺼진다).
"""

import json

import asyncpg

from chatbot.log import log
from chatbot.schema import ChatRequest
from config import CONFIG

DB = CONFIG.database            # url · memory_messages · memory_msg_chars
ATTACH_MARK = CONFIG.upload.attach_mark

DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    id         TEXT PRIMARY KEY,                       -- 브라우저가 대화마다 만든 id
    title      TEXT NOT NULL,                          -- 첫 질문 앞부분
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id         BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    role       TEXT NOT NULL,                          -- 'user' | 'assistant'
    content    TEXT NOT NULL,
    meta       JSONB NOT NULL DEFAULT '{}'::jsonb,     -- 이미지 수, 사용한 도구, 스위치 상태 등
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chat_messages_session_idx ON chat_messages (session_id, id);
CREATE INDEX IF NOT EXISTS chat_messages_created_idx ON chat_messages (created_at DESC);
"""


class Database:
    """연결 풀을 들고 있다.  pool 이 None 이면 DB 를 쓸 수 없는 상태."""

    def __init__(self):
        self.pool: asyncpg.Pool | None = None

    @property
    def available(self) -> bool:
        return self.pool is not None

    async def connect(self) -> None:
        """연결 풀을 만들고 테이블을 준비한다. 실패하면 DB 없이 계속한다."""
        try:
            pool = await asyncpg.create_pool(DB.url, min_size=1, max_size=5, timeout=5)
            async with pool.acquire() as conn:
                await conn.execute(DB_SCHEMA)
        except Exception as e:
            log(f"[DB] 연결 실패 → 대화 저장 · 이전 대화 참조 꺼짐: {e!r}")
            return
        self.pool = pool
        log(f"[DB] PostgreSQL 연결됨: {DB.url}")

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()
            self.pool = None

    async def load_memory(self, exclude_session: str | None) -> str:
        """지금 대화를 뺀 이전 대화 중 최근 memory_messages 개를 '오래된 것 → 최근' 순 글로 만든다."""
        if not self.pool or DB.memory_messages == 0:
            return ""
        # 질문과 답변은 같은 트랜잭션이라 created_at 이 같다 → id 로 순서를 확정한다
        rows = await self.pool.fetch(
            """SELECT m.role, m.content, m.created_at, s.title
                 FROM chat_messages m
                 JOIN chat_sessions s ON s.id = m.session_id
                WHERE m.session_id IS DISTINCT FROM $1
                ORDER BY m.created_at DESC, m.id DESC
                LIMIT $2""",
            exclude_session, DB.memory_messages,
        )
        if not rows:
            return "(저장된 이전 대화가 없습니다)"

        lines = []
        for r in reversed(rows):
            text = r["content"]
            if len(text) > DB.memory_msg_chars:
                text = text[:DB.memory_msg_chars] + "…"
            who = "사용자" if r["role"] == "user" else "어시스턴트"
            when = r["created_at"].astimezone()                     # 서버 시간대(KST)로
            lines.append(f"[{when:%Y-%m-%d %H:%M} · '{r['title']}' · {who}] {text}")
        return "\n".join(lines)

    async def save_turn(self, req: ChatRequest, answer: str, meta: dict) -> bool:
        """마지막 질문과 최종 답변을 한 트랜잭션으로 저장한다.
        돌려주는 값: 정말 저장됐는지. 실패해도 예외를 던지지 않으므로 대화는 계속된다."""
        if not self.pool or not req.session_id or not req.messages:
            return False
        user = req.messages[-1]
        # 대화 제목 = 첫 질문 앞 40자 (첨부 목록은 빼고). 이미 있는 대화면 updated_at 만 갱신
        title = (user.content.split(ATTACH_MARK)[0].strip() or "첨부 파일")[:40]
        user_meta = {"images": len(user.images or [])}   # 이미지 자체(base64)는 너무 커서 개수만
        try:
            async with self.pool.acquire() as conn, conn.transaction():
                await conn.execute(
                    """INSERT INTO chat_sessions (id, title) VALUES ($1, $2)
                       ON CONFLICT (id) DO UPDATE SET updated_at = now()""",
                    req.session_id, title,
                )
                await conn.executemany(
                    """INSERT INTO chat_messages (session_id, role, content, meta)
                       VALUES ($1, $2, $3, $4::jsonb)""",
                    [(req.session_id, "user", user.content, json.dumps(user_meta)),
                     (req.session_id, "assistant", answer, json.dumps(meta, ensure_ascii=False))],
                )
        except Exception as e:
            log(f"[DB] 저장 실패: {e!r}")
            return False
        return True

    async def status(self) -> dict:
        """첫 화면의 DB 카드에 보여 줄 상태."""
        if not self.pool:
            return {"available": False}
        row = await self.pool.fetchrow(
            """SELECT (SELECT count(*)        FROM chat_sessions) AS sessions,
                      (SELECT count(*)        FROM chat_messages) AS messages,
                      (SELECT max(created_at) FROM chat_messages) AS last_at"""
        )
        return {"available": True, "sessions": row["sessions"], "messages": row["messages"],
                "last_at": row["last_at"].isoformat() if row["last_at"] else None}


db = Database()      # 앱 전체가 함께 쓰는 하나 (agent_main.py 의 lifespan 이 연결하고 닫는다)
