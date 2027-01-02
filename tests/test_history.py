"""대화이력 : 목록 · 고정 · 삭제 · 공유. 자기 대화만 다룰 수 있고, 공유 화면만 로그인 없이 열린다."""

import asyncio
import inspect
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import agent_main
from chatbot import auth, history
from chatbot.auth import User
from chatbot.database import ATTACH_MARK, Database, db
from chatbot.jobs import Jobs
from mcp_servers import history as history_tool
from mcp_servers.common import ToolError

ME = User("g-1", "me@example.com", "나")


class HistoryApi(unittest.IsolatedAsyncioTestCase):
    async def test_pages(self):
        for found, more in ((history.HISTORY_PAGE, False), (history.HISTORY_PAGE + 1, True)):
            with patch.object(db, "list_sessions", AsyncMock(return_value=[{"id": str(i)} for i in range(found)])) as rows, \
                 patch.object(db, "unpinned_ids", AsyncMock(return_value=["a"] * 70)), \
                 patch.object(db, "list_pinned", AsyncMock(return_value=[{"id": "p"}])) as pinned:
                page = await history.history_list(None, ME)
                next_page = await history.history_list(datetime.now(timezone.utc), ME)
            self.assertEqual((len(page["sessions"]), page["more"]), (history.HISTORY_PAGE, more))
            self.assertEqual(rows.await_args.args[0], ME.id)
            pinned.assert_awaited_once_with(ME.id)               # 고정한 대화는 첫 쪽에만
            self.assertEqual((page["pinned"], next_page["pinned"]), ([{"id": "p"}], []))
            self.assertEqual(page["total"], 70)                  # 한 쪽보다 많아도 전체 수를 알린다

    async def test_missing_conversation_is_404(self):
        for query, call in (("load_session", history.history_open), ("delete_session", history.history_delete),
                            ("set_pinned", history.history_pin), ("set_pinned", history.history_unpin),
                            ("share_session", history.history_share), ("unshare_session", history.history_unshare)):
            with self.subTest(call.__name__), patch.object(db, query, AsyncMock(return_value=None)) as found, \
                 self.assertRaises(HTTPException) as e:
                await call("x", ME)
            self.assertEqual(e.exception.status_code, 404)
            self.assertEqual(found.await_args.args[:2], (ME.id, "x"))

    def test_no_db_is_503(self):
        with patch.object(db, "pool", None), self.assertRaises(HTTPException) as e:
            history.require_db()
        self.assertEqual(e.exception.status_code, 503)


class HistoryRows(unittest.IsolatedAsyncioTestCase):
    async def test_queries_are_limited_to_the_user(self):
        now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        base = Database()
        base.pool = AsyncMock()
        base.pool.fetch.return_value = [{"id": "s", "title": "질문", "updated_at": now, "shared": True}]
        row = {"id": "s", "title": "질문", "updated_at": now.isoformat(), "shared": True}      # 공유 링크의 token 은 목록에 싣지 않는다
        self.assertEqual(await base.list_pinned("g-1"), [row])
        self.assertEqual(await base.list_sessions("g-1", now + timedelta(1), 5), [row])
        sql, *args = base.pool.fetch.await_args.args
        self.assertIn("user_id = $1", sql)
        self.assertEqual(args[0], "g-1")

        base.pool.fetch.return_value = []
        self.assertIsNone(await base.load_session("g-1", "남의 대화"))
        sql, *args = base.pool.fetch.await_args.args
        self.assertIn("s.user_id = $1", sql)
        self.assertEqual(args, ["g-1", "남의 대화"])

    async def test_changes_are_limited_to_the_user(self):
        base = Database()
        base.pool = AsyncMock()
        for call in (base.set_pinned("g-1", "s", True), base.delete_session("g-1", "s"),
                     base.share_session("g-1", "s"), base.unshare_session("g-1", "s")):
            await call
            sql, *args = base.pool.fetchval.await_args.args
            self.assertIn("WHERE id = $2 AND user_id = $1", sql)
            self.assertEqual(args[:2], ["g-1", "s"])


class SearchHistory(unittest.IsolatedAsyncioTestCase):
    async def test_same_shape_and_own_conversations(self):
        with patch.object(db, "list_sessions", AsyncMock(return_value=[{"id": str(i)} for i in range(history.HISTORY_PAGE + 1)])) as rows, \
             patch.object(db, "list_pinned", AsyncMock(return_value=[{"id": "p"}])) as pinned:
            page = await history.history_search(history.HistorySearch(text="  \u1100\u1161 고장 "), ME)
            next_page = await history.history_search(history.HistorySearch(text="고장", before=datetime.now(timezone.utc)), ME)
        self.assertEqual((len(page["sessions"]), page["more"], page["pinned"]), (history.HISTORY_PAGE, True, [{"id": "p"}]))
        self.assertEqual(next_page["pinned"], [])
        pinned.assert_awaited_once_with(ME.id, "가 고장")          # 앞뒤 빈칸은 떼고, 풀린 자모는 합친다
        self.assertEqual(rows.await_args_list[0].args, (ME.id, None, history.HISTORY_PAGE + 1, "가 고장"))

    def test_text_is_required(self):
        for text in ("", "   ", "가" * 201):
            with self.assertRaises(ValueError):
                history.HistorySearch(text=text)

    async def test_signs_are_searched_as_they_are(self):
        base = Database()
        base.pool = AsyncMock()
        base.pool.fetch.return_value = []
        for call in (base.list_sessions("g-1", None, 5, "100%_a"), base.list_pinned("g-1", "100%_a")):
            await call
            sql, *args = base.pool.fetch.await_args.args
            self.assertIn("WHERE user_id = $1", sql)
            self.assertEqual((args[0], args[-1]), ("g-1", "%100\\%\\_a%"))
            self.assertIn(f"m.content ILIKE ${len(args)}", sql)
        await base.list_pinned("g-1")
        self.assertIsNone(base.pool.fetch.await_args.args[-1])   # 검색하지 않으면 모두


class ClearHistory(unittest.IsolatedAsyncioTestCase):
    async def test_only_own_unpinned_conversations(self):
        base = Database()
        base.pool = AsyncMock()
        base.pool.fetch.return_value = [{"id": "a"}, {"id": "b"}]
        for call in (base.unpinned_ids, base.clear_sessions):
            self.assertEqual(await call("g-1"), ["a", "b"])
            sql, *args = base.pool.fetch.await_args.args
            self.assertIn("WHERE user_id = $1 AND pinned_at IS NULL", sql)
            self.assertEqual(args, ["g-1"])

    async def test_answers_stop_before_deleting(self):
        """지운 뒤에 답이 저장되면 대화가 되살아난다."""
        order = []
        with patch.object(db, "unpinned_ids", AsyncMock(return_value=["a", "b"])), \
             patch.object(history.jobs, "cancel_conversation", AsyncMock(side_effect=lambda *a: order.append(a))), \
             patch.object(db, "clear_sessions", AsyncMock(side_effect=lambda u: order.append(u) or ["a", "b"])):
            self.assertEqual(await history.history_clear(ME), {"deleted": ["a", "b"]})
        self.assertEqual(order, [(ME.id, "a", "b"), ME.id])

    async def test_no_conversation_id_never_means_everything(self):
        """대화 하나를 지우는 주소에서 id 가 빠져도 전체 삭제로 이어지지 않는다."""
        with patch.object(auth, "APP_PASSWORD", ""), patch.object(auth, "GOOGLE_ON", False), patch.object(db, "pool", object()), \
             patch.object(db, "clear_sessions", AsyncMock()) as clear:
            client = TestClient(agent_main.app)
            for path in ("/api/history", "/api/history/"):
                self.assertIn(client.delete(path).status_code, (404, 405), path)
        clear.assert_not_awaited()


class LocalRecords(unittest.IsolatedAsyncioTestCase):
    """'/file' · '/remote' 의 기록에는 컴퓨터의 파일 내용이 있을 수 있다 → 대화이력에서만 보인다."""

    async def test_left_out_of_memory_search_and_share(self):
        base = Database()
        base.pool = AsyncMock()
        base.pool.fetch.return_value = []
        await base.load_memory("g-1", None)
        await base.load_shared("abc")
        for call in base.pool.fetch.await_args_list:
            self.assertIn("AND NOT m.meta ? 'local'", call.args[0])
        self.assertIn("AND NOT m.meta ? 'local'", inspect.getsource(history_tool.search))

    async def test_only_local_records_cannot_be_shared(self):
        for shared, ok in (([{"role": "user"}], True), (None, False)):
            with patch.object(db, "share_session", AsyncMock(return_value="abc")), \
                 patch.object(db, "load_shared", AsyncMock(return_value=shared)), \
                 patch.object(db, "unshare_session", AsyncMock(return_value=True)) as undo:
                if ok:
                    self.assertEqual(await history.history_share("s", ME), {"path": "/share/abc"})
                else:
                    with self.assertRaises(HTTPException) as e:
                        await history.history_share("s", ME)
                    self.assertEqual(e.exception.status_code, 400)
            self.assertEqual(undo.await_count, 0 if ok else 1)


class DeleteWhileAnswering(unittest.IsolatedAsyncioTestCase):
    async def test_only_that_conversation_stops(self):
        async def endless():
            yield "{}"
            await asyncio.Event().wait()
        jobs = Jobs()
        mine, other_chat, other_user = (jobs.start(u, r, endless, s) for u, r, s in
                                        (("g-1", "1", "s"), ("g-1", "2", "t"), ("g-2", "3", "s")))
        await jobs.cancel_conversation("g-1", "s")
        self.assertTrue(mine.task.cancelled())
        self.assertFalse(other_chat.task.done() or other_user.task.done())
        await jobs.shutdown(0)


class SharePage(unittest.TestCase):
    """로그인이 켜진 서버에 로그인하지 않은 사람이 왔을 때."""

    def setUp(self):
        for target, name, value in ((auth, "APP_PASSWORD", "pw"), (auth, "GOOGLE_ON", False), (db, "pool", object())):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(agent_main.app, base_url="https://chat.test")      # lifespan 은 돌리지 않는다

    def test_opens_without_login(self):
        rows = [{"role": "user", "images": 1, "content":
                 f"</script><script>bad()</script> __CONTACT__\n\n{ATTACH_MARK}\n- 20261222-1_x.pdf  (원래 이름: 보고서.pdf)"},
                {"role": "assistant", "images": 0, "content": "답"}]
        with patch.object(db, "load_shared", AsyncMock(return_value=rows)) as load:
            r = self.client.get("/share/abc")
        load.assert_awaited_once_with("abc")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("<script>bad", r.text)
        self.assertIn("__CONTACT__", r.text)                      # 대화 글은 자리표시자로 보지 않는다
        self.assertIn("보고서.pdf", r.text)
        self.assertNotIn("20261222-1_x", r.text)                  # 서버에 저장한 파일 이름은 보이지 않는다
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertIn("script-src 'self'", r.headers["content-security-policy"])

    def test_page_files_open_and_others_stay_closed(self):
        page = (agent_main.STATIC_DIR / "public" / "share.html").read_text(encoding="utf-8")
        files = [part.split("?")[0] for part in page.split('"') if part.startswith("/static/")]
        self.assertEqual(len(files), 8)
        for file in files:
            self.assertEqual(self.client.get(file).status_code, 200, file)
        for closed in ("/static/js/app.js", "/api/history", "/api/history/s", "/share"):
            self.assertEqual(self.client.get(closed).status_code, 401, closed)
        for closed in ("/api/history/s/share", "/api/history/clear", "/api/history/search"):
            self.assertEqual(self.client.post(closed).status_code, 401, closed)

    def test_unknown_link_is_404(self):
        with patch.object(db, "load_shared", AsyncMock(return_value=None)):
            self.assertEqual(self.client.get("/share/abc").status_code, 404)


class SearchToolTest(unittest.IsolatedAsyncioTestCase):
    """이전 대화 검색 도구 (mcp_servers/history.py)."""

    async def search(self, query):
        conn = AsyncMock()
        conn.fetch.return_value = []
        with patch("asyncpg.connect", AsyncMock(return_value=conn)), patch.object(history_tool, "caller_id", lambda _: ME.id):
            await history_tool.search(query, None)
        return conn.fetch.await_args.args

    async def test_signs_are_searched_as_they_are(self):
        sql, user, *words = await self.search("100% snake_case")
        self.assertEqual((user, words), (ME.id, ["%100\\%%", "%snake\\_case%"]))
        self.assertIn("s.user_id = $1", sql)

    async def test_empty_query_does_not_match_everything(self):
        with self.assertRaises(ToolError):
            await self.search("  ")


if __name__ == "__main__":
    unittest.main()
