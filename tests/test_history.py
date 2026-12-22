"""대화이력 (/api/history) : 자기 대화만, 최근 순으로, 쪽을 나눠."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

import agent_main
from chatbot.auth import User
from chatbot.database import Database, db

ME = User("g-1", "me@example.com", "나")


class HistoryApi(unittest.IsolatedAsyncioTestCase):
    async def test_pages(self):
        for found, more in ((agent_main.HISTORY_PAGE, False), (agent_main.HISTORY_PAGE + 1, True)):
            with patch.object(db, "list_sessions", AsyncMock(return_value=[{"id": str(i)} for i in range(found)])) as rows:
                page = await agent_main.history_list(None, ME)
            self.assertEqual((len(page["sessions"]), page["more"]), (agent_main.HISTORY_PAGE, more))
            self.assertEqual(rows.await_args.args[0], ME.id)

    async def test_missing_conversation_is_404(self):
        with patch.object(db, "load_session", AsyncMock(return_value=None)), self.assertRaises(HTTPException) as e:
            await agent_main.history_open("x", ME)
        self.assertEqual(e.exception.status_code, 404)

    def test_no_db_is_503(self):
        with patch.object(db, "pool", None), self.assertRaises(HTTPException) as e:
            agent_main.require_db()
        self.assertEqual(e.exception.status_code, 503)


class HistoryRows(unittest.IsolatedAsyncioTestCase):
    async def test_queries_are_limited_to_the_user(self):
        now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        base = Database()
        base.pool = AsyncMock()
        base.pool.fetch.return_value = [{"id": "s", "title": "질문", "updated_at": now}]
        self.assertEqual(await base.list_sessions("g-1", now + timedelta(1), 5),
                         [{"id": "s", "title": "질문", "updated_at": now.isoformat()}])
        sql, *args = base.pool.fetch.await_args.args
        self.assertIn("user_id = $1", sql)
        self.assertEqual(args[0], "g-1")

        base.pool.fetch.return_value = []
        self.assertIsNone(await base.load_session("g-1", "남의 대화"))
        sql, *args = base.pool.fetch.await_args.args
        self.assertIn("s.user_id = $1", sql)
        self.assertEqual(args, ["g-1", "남의 대화"])


if __name__ == "__main__":
    unittest.main()
