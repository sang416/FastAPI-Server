"""대화 기록 DB (PostgreSQL) : 질문 · 답변 저장, 최근 대화 불러오기, 대화이력 (화면의 메뉴).

모든 대화에는 주인(user_id)이 있고, 읽을 때는 반드시 user_id 로 거른다 (예외는 공유한 대화를 읽는 load_shared 하나).

DB 에 연결하지 못해도 챗봇은 동작한다 (저장 · 이전 대화 참조만 꺼진다).
"""

import json
import secrets
from datetime import datetime

import asyncpg

from chatbot.log import log
from chatbot.schema import ChatRequest
from config import CONFIG, OWNER_ID
from mcp_servers.common import like

DB = CONFIG.database            # url · memory_messages · memory_msg_chars
ATTACH_MARK = CONFIG.upload.attach_mark
TITLE_CHARS = 40
# meta 에 이 이름이 있으면 '/file' · '/remote' 의 기록이다 (chatbot/remote.py). 컴퓨터의 파일 내용이 들어 있을 수 있어
# 대화이력에서만 보인다 : 다른 대화의 기억 · 지난 대화 검색(mcp_servers/history.py) · 공유 화면에는 넣지 않는다
LOCAL_META = "local"

# 대화이력 검색 : 제목이나 질문 · 답변에 찾는 글이 있는 대화 (pattern 이 NULL 이면 모두). 이력에 보이는 것이라 '/file' · '/remote' 의 기록도 찾는다
FOUND = """({pattern}::text IS NULL OR title ILIKE {pattern} OR EXISTS (
                      SELECT 1 FROM chat_messages m WHERE m.session_id = chat_sessions.id AND m.content ILIKE {pattern}))"""

DB_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS chat_users (
    id         TEXT PRIMARY KEY,                       -- '{OWNER_ID}' 또는 'g-<Google 계정 번호>'
    email      TEXT NOT NULL,
    name       TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login TIMESTAMPTZ NOT NULL DEFAULT now()
);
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
    meta       JSONB NOT NULL DEFAULT '{{}}'::jsonb,     -- 이미지 수, 사용한 도구, 스위치 상태 등
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- 사용자 구분이 없던 때의 대화는 소유자의 것으로 한다. 그 뒤로는 기본값을 없애 user_id 를 빠뜨린 저장이 실패하게 한다
ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS user_id TEXT NOT NULL DEFAULT '{OWNER_ID}';
ALTER TABLE chat_sessions ALTER COLUMN user_id DROP DEFAULT;
-- 대화이력의 고정 · 공유 (chatbot/history.py)
ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS pinned_at   TIMESTAMPTZ;   -- 고정한 시각. 없으면 고정하지 않은 대화
ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS share_token TEXT;          -- 공유 링크의 주소. 없으면 공유하지 않은 대화
ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS share_upto  BIGINT;        -- 공유한 마지막 메시지의 id
CREATE UNIQUE INDEX IF NOT EXISTS chat_sessions_share_idx ON chat_sessions (share_token);
CREATE INDEX IF NOT EXISTS chat_sessions_user_idx ON chat_sessions (user_id);
CREATE INDEX IF NOT EXISTS chat_messages_session_idx ON chat_messages (session_id, id);
CREATE INDEX IF NOT EXISTS chat_messages_created_idx ON chat_messages (created_at DESC);
-- 외부 모델에 쓴 돈 (chatbot/external.py). 대화 내용은 적지 않는다
CREATE TABLE IF NOT EXISTS external_usage (
    id            BIGSERIAL PRIMARY KEY,
    model         TEXT NOT NULL,
    usd           DOUBLE PRECISION NOT NULL,           -- 부르기 전에는 최대 요금, 끝나면 실제 요금
    input_tokens  INTEGER,                             -- 끝까지 받지 못했으면 NULL
    cached_tokens INTEGER,
    output_tokens INTEGER,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

# 그 모델과 같은 회사의 합계. 회사는 이름으로 가른다 → 이달에 모델을 바꿔도 이어서 센다
MONTH_SPEND = """SELECT COALESCE(sum(usd), 0) FROM external_usage
                 WHERE created_at >= date_trunc('month', now()) AND (model LIKE 'claude%') = ($1::text LIKE 'claude%')"""
SPENDS = """SELECT COALESCE(sum(usd) FILTER (WHERE created_at >= greatest(date_trunc('month', now()), $2::timestamptz)), 0) AS month,
                   COALESCE(sum(usd) FILTER (WHERE created_at >= $3::timestamptz), 0) AS since_balance
            FROM external_usage WHERE (model LIKE 'claude%') = ($1::text LIKE 'claude%')"""


class Database:
    """연결 풀을 들고 있는 대화 기록 DB.

    Attributes:
        pool: 연결 풀. None 이면 DB 를 쓸 수 없는 상태.
    """

    def __init__(self) -> None:
        self.pool: asyncpg.Pool | None = None

    @property
    def available(self) -> bool:
        return self.pool is not None

    async def connect(self) -> None:
        """연결 풀을 만들고 테이블을 준비한다. 실패하면 DB 없이 계속한다."""
        try:
            # timeout : 연결 한 번,  command_timeout : 질의 하나 (없으면 DB 가 멈췄을 때 답변도 끝없이 기다린다)
            pool = await asyncpg.create_pool(DB.url, min_size=1, max_size=5, timeout=5,
                                             command_timeout=DB.command_timeout_sec)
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

    async def save_user(self, user_id: str, email: str, name: str) -> None:
        """로그인한 사용자를 기록한다. 실패해도 로그인은 된다.

        처음이면 추가하고, 아니면 이메일 · 이름 · 마지막 로그인을 갱신한다.
        """
        if not self.pool:
            return
        try:
            await self.pool.execute(
                """INSERT INTO chat_users (id, email, name) VALUES ($1, $2, $3)
                   ON CONFLICT (id) DO UPDATE SET email = $2, name = $3, last_login = now()""", user_id, email, name)
        except Exception as e:
            log(f"[DB] 사용자 저장 실패: {e!r}")

    async def save_messages(self, user_id: str, session_id: str | None, rows: list[tuple[str, str, dict]],
                            title: str = "") -> bool:
        """대화에 메시지들을 한 트랜잭션으로 더한다.

        Args:
            user_id: 사용자 id.
            session_id: 대화 id. 없으면 저장하지 않는다.
            rows: (role, content, meta) 들.
            title: 처음 저장하는 대화의 제목. 비우면 이미 있는 대화에만 더한다 (그새 지운 대화가 되살아나지 않게).

        Returns:
            정말 저장됐는지. 실패해도 예외를 던지지 않으므로 대화는 계속된다.
        """
        if not self.pool or not session_id:
            return False
        try:
            async with self.pool.acquire() as conn, conn.transaction():
                # 대화 id 는 브라우저가 만든 값이다 → 이미 있는 대화면 주인이 같을 때만 이어 쓴다
                if title:
                    mine = await conn.fetchval(
                        """INSERT INTO chat_sessions (id, title, user_id) VALUES ($1, $2, $3)
                           ON CONFLICT (id) DO UPDATE SET updated_at = now() WHERE chat_sessions.user_id = $3
                           RETURNING true""", session_id, title[:TITLE_CHARS], user_id)
                else:
                    mine = await conn.fetchval(
                        "UPDATE chat_sessions SET updated_at = now() WHERE id = $1 AND user_id = $2 RETURNING true",
                        session_id, user_id)
                if not mine:
                    log("[DB] 저장하지 않음: 지웠거나 다른 사용자의 대화 id")
                    return False
                await conn.executemany(
                    """INSERT INTO chat_messages (session_id, role, content, meta)
                       VALUES ($1, $2, $3, $4::jsonb)""",
                    [(session_id, role, content, json.dumps(meta, ensure_ascii=False)) for role, content, meta in rows])
        except Exception as e:
            log(f"[DB] 저장 실패: {e!r}")
            return False
        return True

    async def load_memory(self, user_id: str, exclude_session: str | None) -> str:
        """이 사용자의 이전 대화 중 최근 memory_messages 개를 글로 만든다.

        Args:
            user_id: 사용자 id.
            exclude_session: 뺄 대화 (지금 대화).

        Returns:
            '오래된 것 → 최근' 순으로 이은 글. DB 를 쓸 수 없으면 빈 글.
        """
        if not self.pool or DB.memory_messages == 0:
            return ""
        # 질문과 답변은 같은 트랜잭션이라 created_at 이 같다 → id 로 순서를 확정한다
        rows = await self.pool.fetch(
            f"""SELECT m.role, m.content, m.created_at, s.title
                 FROM chat_messages m
                 JOIN chat_sessions s ON s.id = m.session_id
                WHERE s.user_id = $3 AND m.session_id IS DISTINCT FROM $1 AND NOT m.meta ? '{LOCAL_META}'
                ORDER BY m.created_at DESC, m.id DESC
                LIMIT $2""",
            exclude_session, DB.memory_messages, user_id,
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

    async def save_turn(self, user_id: str, req: ChatRequest, answer: str, meta: dict) -> bool:
        """마지막 질문과 최종 답변을 저장한다.

        Args:
            user_id: 사용자 id.
            req: 화면이 보낸 질문과 대화.
            answer: 최종 답변.
            meta: 답변과 함께 남길 부가 정보.

        Returns:
            정말 저장됐는지.
        """
        if not req.messages:
            return False
        user = req.messages[-1]
        # 대화 제목 = 첫 질문 앞 40자 (첨부 목록은 빼고). 이미 있는 대화면 updated_at 만 갱신
        title = user.content.split(ATTACH_MARK)[0].strip() or "첨부 파일"
        user_meta = {"images": len(user.images or [])}   # 이미지 자체(base64)는 너무 커서 개수만
        return await self.save_messages(user_id, req.session_id,
                                        [("user", user.content, user_meta), ("assistant", answer, meta)], title)

    # ── 대화이력 (화면의 메뉴) ─────────────────────────────────
    async def list_sessions(self, user_id: str, before: datetime | None, limit: int, text: str = "") -> list[dict]:
        """고정하지 않은 대화들을 최근 것부터 돌려준다.

        Args:
            user_id: 사용자 id.
            before: 이 시각보다 먼저 쓴 대화만 (다음 쪽을 받을 때, 앞쪽 마지막 대화의 updated_at).
            limit: 최대 개수.
            text: 이 글이 들어 있는 대화만. 비우면 모두.

        Returns:
            대화들 (최근 → 오래된 순). title 은 첫 질문의 앞부분, shared 는 공유 중인지다.
        """
        rows = await self.pool.fetch(
            f"""SELECT id, title, updated_at, share_token IS NOT NULL AS shared FROM chat_sessions
                WHERE user_id = $1 AND pinned_at IS NULL AND ($2::timestamptz IS NULL OR updated_at < $2)
                  AND {FOUND.format(pattern="$4")}
                ORDER BY updated_at DESC LIMIT $3""", user_id, before, limit, like(text) if text else None)
        return [self._session(r) for r in rows]

    async def list_pinned(self, user_id: str, text: str = "") -> list[dict]:
        """고정한 대화들을 돌려준다. text 가 있으면 그 글이 들어 있는 것만.

        먼저 고정한 것이 위 → 이어서 대화해도, 새로 고정해도 순서가 바뀌지 않는다.
        """
        rows = await self.pool.fetch(
            f"""SELECT id, title, updated_at, share_token IS NOT NULL AS shared FROM chat_sessions
                WHERE user_id = $1 AND pinned_at IS NOT NULL AND {FOUND.format(pattern="$2")}
                ORDER BY pinned_at, id""", user_id, like(text) if text else None)
        return [self._session(r) for r in rows]

    @staticmethod
    def _session(row: asyncpg.Record) -> dict:
        return {"id": row["id"], "title": row["title"], "updated_at": row["updated_at"].isoformat(), "shared": row["shared"]}

    async def load_session(self, user_id: str, session_id: str) -> list[dict] | None:
        """대화 하나의 질문 · 답변을 읽는다.

        Args:
            user_id: 사용자 id.
            session_id: 대화 id.

        Returns:
            메시지들 (오래된 → 최근 순). 없거나 다른 사용자의 대화면 None.
            images 는 질문에 붙였던 이미지 수 (이미지 자체는 저장하지 않는다), downloads 는 답변과 함께 만든 파일 이름들,
            picture 는 그림을 그린 답변이면 그때의 도구 인자다 (schema.Message).
            local 은 '/file' · '/remote' 의 기록이면 화면에 그리는 데 쓰는 값이다 (remote.py). 아니면 None.
        """
        rows = await self.pool.fetch(
            f"""SELECT m.role, m.content, (m.meta->>'images')::int AS images, m.meta->>'downloads' AS downloads,
                      m.meta->>'picture' AS picture, m.meta->>'{LOCAL_META}' AS local
                 FROM chat_messages m JOIN chat_sessions s ON s.id = m.session_id
                WHERE s.id = $2 AND s.user_id = $1
                ORDER BY m.id""", user_id, session_id)
        messages = self._messages(rows) or []
        for message, row in zip(messages, rows):
            message["downloads"] = json.loads(row["downloads"] or "[]")
            message["picture"] = json.loads(row["picture"] or "null")
            message["local"] = json.loads(row["local"] or "null")
        return messages or None

    # 아래 넷은 바꾼 대화가 없으면(없는 대화 · 다른 사용자의 대화) None 을 돌려준다
    async def set_pinned(self, user_id: str, session_id: str, pinned: bool) -> bool | None:
        return await self.pool.fetchval(
            """UPDATE chat_sessions SET pinned_at = CASE WHEN $3 THEN COALESCE(pinned_at, now()) END
                WHERE id = $2 AND user_id = $1 RETURNING true""", user_id, session_id, pinned)

    async def delete_session(self, user_id: str, session_id: str) -> bool | None:
        """대화와 그 질문 · 답변을 지운다.

        chat_messages 는 ON DELETE CASCADE 로 함께 지워진다.
        """
        return await self.pool.fetchval(
            "DELETE FROM chat_sessions WHERE id = $2 AND user_id = $1 RETURNING true", user_id, session_id)

    async def unpinned_ids(self, user_id: str) -> list[str]:
        """고정하지 않은 대화들의 id. '전체 삭제'가 지울 대화다."""
        rows = await self.pool.fetch("SELECT id FROM chat_sessions WHERE user_id = $1 AND pinned_at IS NULL", user_id)
        return [r["id"] for r in rows]

    async def clear_sessions(self, user_id: str) -> list[str]:
        """고정하지 않은 대화를 모두 지우고, 지운 대화들의 id 를 돌려준다."""
        rows = await self.pool.fetch(
            "DELETE FROM chat_sessions WHERE user_id = $1 AND pinned_at IS NULL RETURNING id", user_id)
        return [r["id"] for r in rows]

    async def share_session(self, user_id: str, session_id: str) -> str | None:
        """지금까지의 대화를 공유한다. 이미 공유한 대화면 같은 링크에 새 대화까지 더한다.

        Args:
            user_id: 사용자 id.
            session_id: 대화 id.

        Returns:
            공유 링크의 token. 없거나 다른 사용자의 대화면 None.
        """
        return await self.pool.fetchval(
            """UPDATE chat_sessions SET share_token = COALESCE(share_token, $3),
                      share_upto = (SELECT max(id) FROM chat_messages WHERE session_id = $2)
                WHERE id = $2 AND user_id = $1 RETURNING share_token""",
            user_id, session_id, secrets.token_urlsafe(16))

    async def unshare_session(self, user_id: str, session_id: str) -> bool | None:
        return await self.pool.fetchval(
            """UPDATE chat_sessions SET share_token = NULL, share_upto = NULL
                WHERE id = $2 AND user_id = $1 RETURNING true""", user_id, session_id)

    async def load_shared(self, token: str) -> list[dict] | None:
        """공유한 대화의 질문 · 답변을 읽는다.

        user_id 로 거르지 않는 유일한 읽기다. token 을 아는 것이 권한이다.

        Args:
            token: 공유 링크의 token.

        Returns:
            질문 · 답변들. 없는 링크면 None.
        """
        rows = await self.pool.fetch(
            f"""SELECT m.role, m.content, (m.meta->>'images')::int AS images
                 FROM chat_messages m JOIN chat_sessions s ON s.id = m.session_id
                WHERE s.share_token = $1 AND m.id <= s.share_upto AND NOT m.meta ? '{LOCAL_META}'
                ORDER BY m.id""", token)
        return self._messages(rows)

    @staticmethod
    def _messages(rows: list[asyncpg.Record]) -> list[dict] | None:
        return [{"role": r["role"], "content": r["content"], "images": r["images"] or 0} for r in rows] or None

    async def recent_timings(self) -> list[dict]:
        """최근 답변들에 걸린 시간 · 글자 수 · 조건을 읽는다.

        Returns:
            기록들 (최근 → 오래된 순). 예상 시간용이라, 실패하면 빈 목록으로 두고 답변은 계속한다.
        """
        if not self.pool:
            return []
        try:
            rows = await self.pool.fetch(
                """SELECT (meta->>'seconds')::float AS seconds, char_length(content) AS chars, meta->>'timing' AS timing
                     FROM chat_messages
                    WHERE role = 'assistant' AND meta ? 'seconds' AND meta ? 'timing'
                    ORDER BY id DESC LIMIT 200""")
        except Exception as e:
            log(f"[DB] 걸린 시간 읽기 실패: {e!r}")
            return []
        return [{"seconds": r["seconds"], "chars": r["chars"], "timing": json.loads(r["timing"])} for r in rows]

    # ── 외부 모델 (chatbot/external.py) ────────────────────────
    async def spends(self, model: str, reset_at: datetime | None, balance_at: datetime | None) -> tuple[float, float] | None:
        """그 모델의 회사에 쓴 금액(달러) : (이번 달에 reset_at 부터 쓴 것, balance_at 부터 쓴 것). 알 수 없으면 None."""
        try:
            row = await self.pool.fetchrow(SPENDS, model, reset_at, balance_at)
            return row["month"], row["since_balance"]
        except Exception as e:
            log(f"[DB] 외부 모델 사용 금액 읽기 실패: {e!r}")
            return None

    async def reserve_spend(self, model: str, usd: float, limit: float) -> int | None:
        """그 모델의 회사에 이번 달에 쓴 합계가 한도를 넘지 않으면 usd 를 적는다.

        두 질문이 동시에 확인하고 함께 넘기지 않게 한 번에 하나씩 한다 (advisory lock).

        Args:
            model: 모델 이름.
            usd: 적을 금액.
            limit: 그 회사의 한 달 한도.

        Returns:
            적은 줄의 번호. 한도를 넘게 되면 None.
        """
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('external_usage'))")
            if await conn.fetchval(MONTH_SPEND, model) + usd > limit:
                return None
            return await conn.fetchval("INSERT INTO external_usage (model, usd) VALUES ($1, $2) RETURNING id", model, usd)

    async def settle_spend(self, spend_id: int, usd: float, input_tokens: int = 0, cached_tokens: int = 0, output_tokens: int = 0) -> None:
        """적어 둔 최대 요금을 실제 요금으로 고친다. 실패하면 최대 요금이 남는다."""
        try:
            await self.pool.execute(
                """UPDATE external_usage SET usd = $2, input_tokens = $3, cached_tokens = $4, output_tokens = $5 WHERE id = $1""",
                spend_id, usd, input_tokens, cached_tokens, output_tokens)
        except Exception as e:
            log(f"[DB] 외부 모델 요금 고치기 실패: {e!r}")


db = Database()      # 앱 전체가 함께 쓰는 하나 (agent_main.py 의 lifespan 이 연결하고 닫는다)
