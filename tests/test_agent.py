"""chatbot/agent.py : 가짜 Ollama · 가짜 MCP · 가짜 DB 로 질문 하나를 끝까지 돌려 본다."""

import asyncio
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from mcp_types import TextContent

from chatbot import agent, mcp_hub, models, review
from chatbot.database import db
from chatbot.mcp_hub import hub
from chatbot.schema import ChatRequest
from chatbot.timing import expectation
from config import BASE_DIR, CONFIG, OWNER_ID

READ, SEARCH = "docs__read_document", "web__search"


def say(text):
    return [{"message": {"content": text}}, {"done": True}]


def use(*names):
    return [{"message": {"tool_calls": [{"function": {"name": n, "arguments": {}}} for n in names]}}, {"done": True}]


class BrokenStream(httpx.AsyncByteStream):
    """글 한 조각을 보낸 뒤 끊기는 응답."""
    async def __aiter__(self):
        yield json.dumps({"message": {"content": "앞부분"}}).encode() + b"\n"
        raise httpx.ReadError("끊김")


def verdict(issues, level):
    """점검자의 응답."""
    return {"message": {"content": json.dumps({"issues": issues, "level": level})}}


def lies(**found):
    """거짓말 검사의 응답."""
    return {"message": {"content": json.dumps({"unsourced": False, "undone": False} | found)}}


class FakeMcpClient:
    def __init__(self, delay=0):
        self.delay, self.calls = delay, []

    async def call_tool(self, name, args, meta=None):
        self.calls.append(name)
        self.meta = meta
        await asyncio.sleep(self.delay)
        return SimpleNamespace(is_error=False, content=[TextContent(type="text", text="결과")], structured_content=None)


class FakePool:
    """저장한 내용을 모은다. broken 이면 연결부터 실패한다."""
    def __init__(self, broken=False):
        self.broken, self.saved, self.timings = broken, [], []

    def acquire(self):
        if self.broken:
            raise OSError("DB 끊김")
        return self

    def transaction(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def fetchval(self, *_):                   # 대화 저장 : 주인이 맞음
        return True

    async def executemany(self, _sql, rows):
        self.saved += rows

    async def fetch(self, *_):
        return self.timings


class AgentTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mcp = FakeMcpClient()
        hub.clients.update(docs=self.mcp, web=self.mcp)
        for name in (READ, SEARCH):
            hub.routes[name] = tuple(name.split("__"))
            hub.tools.append({"type": "function", "function": {"name": name, "description": "", "parameters": {}}})
        self.addCleanup(hub.clear)
        db.pool = self.pool = FakePool()
        self.addCleanup(setattr, db, "pool", None)
        context = patch.object(models, "context", AsyncMock(return_value=CONFIG.ollama.num_ctx))   # /api/show 를 묻지 않게
        context.start()
        self.addCleanup(context.stop)
        quick = patch.object(CONFIG.agent, "quick_check", False)      # 거짓말 검사는 그 테스트에서만 켠다 (모델 호출 수가 달라지므로)
        quick.start()
        self.addCleanup(quick.stop)

    async def ask(self, *replies, reflect=False, question="질문", before=(), user="g-1", **request):
        """질문 하나를 끝까지 돌린다.

        Args:
            *replies: 모델이 차례로 낼 응답. 마지막 것은 되풀이된다.
            reflect: 답변 점검을 켤지.
            question: 질문.
            before: 질문 앞의 대화.
            user: 질문한 사용자의 id.
            **request: 요청에 더 넣을 값.

        Returns:
            이벤트 목록.
        """
        self.requests = []

        def ollama(request):
            self.requests.append(json.loads(request.content))
            reply = replies[min(len(self.requests), len(replies)) - 1]
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply, list):
                return httpx.Response(200, text="".join(json.dumps(c) + "\n" for c in reply))
            if isinstance(reply, dict):
                return httpx.Response(200, json=reply)
            return httpx.Response(200, stream=reply)

        real = httpx.AsyncClient
        with patch.object(agent.httpx, "AsyncClient", lambda **_: real(transport=httpx.MockTransport(ollama))):
            req = ChatRequest(messages=[*before, {"role": "user", "content": question}], session_id="s", reflect=reflect, **request)
            return [json.loads(line) async for line in agent.stream_agent(req, user)]

    def tool_names(self, i):
        return [t["function"]["name"] for t in self.requests[i].get("tools", [])]

    async def test_chosen_model_is_used_for_every_call(self):
        with patch.dict(models.known, {"고른 모델": ["completion"]}):
            await self.ask(say("초안"), verdict("", "없음"), reflect=True, model="고른 모델")
        self.assertEqual([r["model"] for r in self.requests], ["고른 모델"] * 2)      # 답변 · 점검
        self.assertFalse(self.tool_names(0))                                          # 도구 · 추론을 못 하는 모델
        self.assertFalse(self.requests[0]["think"])

    async def test_thinking_in_korean_is_asked_only_when_thinking(self):
        line = CONFIG.prompts.think[0]
        with patch.dict(models.known, {"추론 못 함": ["completion", "tools"], "추론 함": ["completion", "thinking"]}):
            for model, think, asked in (("추론 함", True, True), ("추론 함", False, False), ("추론 못 함", True, False)):
                await self.ask(say("답"), model=model, think=think)
                self.assertEqual(line in self.requests[0]["messages"][0]["content"], asked, (model, think))

    async def test_source_list_is_added_before_check_and_saved(self):
        page = SimpleNamespace(is_error=False, structured_content=None,
                               content=[TextContent(type="text", text="머리말\n\n[1] 제목\n주소: https://a.com/1\n요약")])
        with patch.object(self.mcp, "call_tool", AsyncMock(return_value=page)):
            events = await self.ask(use(SEARCH), say("답 [1]"), verdict("", "없음"), reflect=True)
        answer = "답 [1]\n\n**출처**\n\n- [1] [제목](https://a.com/1)"
        self.assertEqual("".join(e.get("content", "") for e in events), answer)
        kinds = [next(iter(e)) for e in events]
        self.assertEqual(events[kinds.index("sources")], {"sources": {"1": "https://a.com/1"}})
        self.assertLess(kinds.index("sources"), kinds.index("content"))         # 본문보다 먼저 온다
        self.assertIn(answer, json.dumps(self.requests[2]["messages"], ensure_ascii=False).replace("\\n", "\n"))     # 점검자
        self.assertEqual(self.pool.saved[-1][2], answer)

    async def test_file_from_an_earlier_answer_keeps_its_sources(self):
        """'방금 답변을 HTML 로' : 이번에는 웹을 찾지 않았어도 파일에 앞 답변의 출처 주소가 들어간다."""
        hub.routes[agent.HTML_TOOL] = ("files", "create_html")
        hub.clients["files"] = self.mcp
        make = [{"message": {"tool_calls": [{"function": {"name": agent.HTML_TOOL, "arguments": {"title": "글", "content": "하늘은 파랗다. [7]"}}}]}},
                {"done": True}]
        before = [{"role": "user", "content": "하늘은?"},
                  {"role": "assistant", "content": "하늘은 파랗다. [7]\n\n**출처**\n\n- [7] [하늘](https://sky.org)"}]
        with patch.object(self.mcp, "call_tool", AsyncMock(return_value=SimpleNamespace(is_error=False, content=[], structured_content=None))) as call:
            await self.ask(make, say("만들었습니다"), question="HTML 로 만들어 줘", before=before)
        self.assertEqual(call.call_args.args[1]["content"], "하늘은 파랗다. [7]\n\n**출처**\n\n- [7] [하늘](https://sky.org)")

    async def test_answer_is_saved(self):
        events = await self.ask(use(READ), say("답"))
        self.assertTrue(events[-1]["done"] and events[-1]["saved"])
        self.assertEqual([row[2] for row in self.pool.saved], ["질문", "답"])

    async def test_document_can_be_read_more_than_three_times(self):
        await self.ask(*[use(READ)] * 5, say("답"))
        self.assertEqual(self.mcp.calls, ["read_document"] * 5)

    async def test_web_search_stops_at_limit(self):
        limit = CONFIG.agent.tool_limits[SEARCH]
        events = await self.ask(use(*[SEARCH] * (limit + 1)), say("답"))
        self.assertEqual(len(self.mcp.calls), limit)
        self.assertTrue([e for e in events if "tool_result" in e][-1]["tool_result"]["error"])
        self.assertEqual(self.tool_names(1), [READ])          # 다 쓴 도구는 더 보여 주지 않는다

    async def test_last_step_has_no_tools_so_model_must_answer(self):
        steps = CONFIG.agent.max_steps
        events = await self.ask(*[use(READ)] * (steps - 1), say("답"))
        self.assertEqual(self.tool_names(steps - 1), [])
        self.assertEqual(events[-1]["steps"], steps)
        self.assertTrue(events[-1]["saved"])

    def test_drawing_tool_is_offered_only_when_needed(self):
        def offered(step=1, must_draw=False, downloads=(), check=None, tries=0):
            turn = agent.AgentTurn(ChatRequest(messages=[{"role": "user", "content": "질문"}], model="m"), None, "u")
            turn.step, turn.must_draw, turn.downloads, turn.check = step, must_draw, list(downloads), check
            turn.used_tools = [agent.INFO_TOOL] * tries
            return [t["function"]["name"] for t in turn.choose_tools()]
        tools = [{"function": {"name": name}} for name in (READ, agent.INFO_TOOL)]
        both, last = [READ, agent.INFO_TOOL], CONFIG.agent.max_steps
        with patch.object(hub, "enabled_tools", lambda *_: tools), patch.dict(models.known, {"m": ["completion", "tools"]}):
            self.assertEqual(offered(), both)
            self.assertEqual(offered(step=last), [])                                            # 마지막에는 답만
            self.assertEqual(offered(step=last - 1, must_draw=True), [agent.INFO_TOOL])         # 그릴 차례를 놓치지 않게
            self.assertEqual(offered(downloads=["a.png"]), [READ])                              # 그림은 한 장
            self.assertEqual(offered(downloads=["a.png"], check={"status": "revise"}), both)    # 고칠 때는 다시 그린다
            self.assertEqual(offered(tries=agent.DRAW_TRIES), [READ])

    async def test_system_prompt_has_the_date_but_not_the_time(self):
        """시각이 들어가면 1분만 지나도 모델이 대화 전체를 다시 읽는다."""
        systems = []
        for now in ("시각 하나", "시각 둘"):
            with patch("chatbot.prompts.now_text", return_value=now), patch("chatbot.prompts.today_text", return_value="오늘 날짜임"):
                await self.ask(say("답"))
            systems.append(self.requests[0]["messages"][0]["content"])
        self.assertIn("오늘 날짜임", systems[0])
        self.assertEqual(systems[0], systems[1])

    async def test_error_in_the_middle_of_stream(self):
        for reply in ([{"message": {"content": "앞"}}, {"error": "out of memory"}],   # 오류 조각
                      BrokenStream(),                                                  # 연결 끊김
                      [{"message": {"content": "앞"}}],                                # done 없이 끝남
                      httpx.ReadTimeout("느림"), httpx.ConnectError("꺼짐")):
            with self.subTest(reply=reply):
                events = await self.ask(reply)
                self.assertIn("error", events[-1])
                self.assertEqual(self.pool.saved, [])

    async def test_broken_tool_call_is_asked_again(self):
        """모델이 도구 요청의 형식을 깨뜨리면 Ollama 가 오류를 낸다 → 답변 전체를 버리지 않고 다시 부른다."""
        broken = [{"message": {"content": "앞"}}, {"error": "expected element type <function> but have <parameter>"}]
        events = await self.ask(broken, use(READ), broken, say("답"))
        self.assertFalse(any("error" in e for e in events))
        self.assertEqual([e["replace"] for e in events if "replace" in e], ["", ""])     # 받다 만 글은 지운다
        self.assertEqual((events[-1]["steps"], self.pool.saved[-1][2]), (2, "답"))

    async def test_expected_time_comes_from_past_answers(self):
        self.assertNotIn("past_seconds", (await self.ask(say("답")))[0])          # 기록이 없으면 알리지 않는다
        meta = json.loads(self.pool.saved[-1][3])
        self.assertGreaterEqual(meta["seconds"], 0)
        self.pool.timings = [{"seconds": s, "chars": c, "timing": json.dumps(meta["timing"])}
                             for s, c in ((10, 300), (90, 2000), (20, 0))]
        self.assertEqual((await self.ask(say("답")))[0],
                         {"past_seconds": [10, 20, 90], "past_chars": [300, 2000], "check": False})

    def test_expected_time_prefers_same_conditions(self):
        now = {"model": "m", "think": True, "check": False, "attach": False, "switches": ["web"]}

        def past(seconds, **other):
            return {"seconds": seconds, "chars": seconds * 10, "timing": {**now, **other}}
        slow = [past(100, check=True)] * 5
        same = expectation([*slow, past(14), past(10), past(12)], now)
        self.assertEqual((same["past_seconds"], same["past_chars"]), ([10, 12, 14], [100, 120, 140]))
        self.assertEqual(expectation([*slow, past(10)], now)["past_seconds"], [10] + [100] * 5)   # 같은 조건이 모자라면 넓혀서 본다
        self.assertIsNone(expectation([past(10, model="다른 모델")], now))

    async def test_empty_answer_is_an_error_and_not_saved(self):
        events = await self.ask(say(""))
        self.assertEqual(len(self.requests), 2)               # 한 번 다시 불러 본다
        self.assertIn("error", events[-2])
        self.assertFalse(events[-1]["saved"])
        self.assertEqual(self.pool.saved, [])

    async def test_failed_save_is_reported(self):
        self.pool.broken = True
        events = await self.ask(say("답"))
        self.assertIs(events[-1]["saved"], False)

    async def test_slow_tool_times_out(self):
        self.mcp.delay = 5
        with patch.object(mcp_hub.AGENT, "tool_timeout_sec", 0.05):
            events = await self.ask(use(READ), say("답"))
        self.assertTrue(next(e for e in events if "tool_result" in e)["tool_result"]["error"])
        self.assertTrue(events[-1]["saved"])

    async def test_review_rewrites_answer(self):
        await self.ask(say("초안"), verdict("틀림", "고쳐야 함"), say("고친 답"), reflect=True, think=False)
        self.assertEqual(self.pool.saved[-1][2], "고친 답")
        self.assertTrue(self.requests[1]["think"])            # 화면의 추론 스위치가 꺼져 있어도 점검은 추론을 켠다
        self.assertFalse(self.requests[2]["think"])

    async def test_minor_issue_does_not_rewrite(self):
        for reply in (verdict("말투가 딱딱함", "사소함"), verdict("", "없음"), verdict("", "고쳐야 함")):
            events = await self.ask(say("초안"), reply, reflect=True)
            self.assertEqual(self.pool.saved[-1][2], "초안")
            self.assertEqual((len(self.requests), events[-1]["check_status"]), (2, "ok"))

    async def test_review_is_asked_again_without_thinking(self):
        """추론만 하다 길이 상한에 걸리면 답이 비어 온다 → 추론 없이 한 번 더 묻고, 그래도 안 되면 초안을 쓴다."""
        cut = {"message": {"content": ""}}
        await self.ask(say("초안"), cut, verdict("틀림", "고쳐야 함"), say("고친 답"), reflect=True, think=False)
        self.assertEqual(self.pool.saved[-1][2], "고친 답")
        self.assertEqual([r["think"] for r in self.requests[1:3]], [True, False])
        events = await self.ask(say("초안"), cut, reflect=True)
        self.assertEqual((self.pool.saved[-1][2], events[-1]["check_status"]), ("초안", "skipped"))

    async def test_review_sees_old_requests_but_few_answers(self):
        chat = [{"role": role, "content": f"{role}{i}"} for i in range(12) for role in ("user", "assistant")]
        shown = review.earlier_messages([*chat, {"role": "user", "content": "지금"}], len(chat))
        self.assertEqual([m["content"] for m in shown if m["role"] == "user"], [f"user{i}" for i in range(2, 12)])
        self.assertEqual([m["content"] for m in shown if m["role"] == "assistant"], ["assistant10", "assistant11"])
        self.assertEqual(shown[-1]["content"], "assistant11")          # 순서는 대화 그대로

    async def test_risky_answers_are_reviewed_even_when_review_is_off(self):
        link = "3.15 입니다. https://www.python.org/downloads/"
        for why, question, replies in (("계산", "질문", [say("333 + 200 - 66 = 467 입니다")]),
                                       ("첨부 문서", "질문", [use(READ), say("답")]),
                                       ("첨부 문서", f"요약해 줘\n\n{CONFIG.upload.attach_mark}\n- a.pdf", [say("답")]),
                                       ("출처 없음", "질문", [use(SEARCH), say("답")]),
                                       (None, "질문", [use(SEARCH), say(link)]),
                                       (None, "하늘은 왜 파래?", [say("파란빛이 더 많이 흩어지기 때문입니다.")])):
            with self.subTest(why=why, question=question):
                with patch.object(CONFIG.agent, "auto_check", True):
                    events = await self.ask(*replies, verdict("", "없음"), question=question)
                checks = [e["check"] for e in events if "check" in e]
                self.assertEqual([(c["status"], c.get("why")) for c in checks], [("running", why), ("ok", why)] if why else [])
                with patch.object(CONFIG.agent, "auto_check", False):
                    self.assertFalse(any("check" in e for e in await self.ask(*replies, question=question)))

    async def test_lie_is_wiped_and_answered_again_once(self):
        with patch.object(CONFIG.agent, "quick_check", True):
            events = await self.ask(say("내일은 맑습니다"), lies(unsourced=True), use(SEARCH), say("찾아보니 비가 옵니다"), lies())
        self.assertIn({"replace": ""}, events)
        self.assertFalse(any("notice" in e for e in events))
        retry = self.requests[2]["messages"]                      # 거짓말한 답과 무엇이 문제였는지를 함께 보낸다
        self.assertEqual(retry[-2]["content"], "내일은 맑습니다")
        self.assertIn(review.QUICK_ISSUES["unsourced"], retry[-1]["content"])
        self.assertNotIn(review.QUICK_ISSUES["undone"], retry[-1]["content"])
        self.assertIn(SEARCH, self.requests[4]["messages"][1]["content"])      # 두 번째 검사는 그 사이에 쓴 도구도 본다
        self.assertEqual(self.pool.saved[-1][2], "찾아보니 비가 옵니다")
        self.assertEqual(len(self.requests), 5)

    async def test_invented_sources_are_found_without_asking_the_model(self):
        fake = "답 [1]\n\n**출처**\n- [1] [제목](https://fake.example/a)"
        real = fake.replace("fake.example", "real.example")
        with patch.object(CONFIG.agent, "quick_check", True):
            events = await self.ask(say(fake), say("출처 없이 답"), lies())
            self.assertEqual(events.count({"replace": ""}), 1)
            self.assertEqual(len(self.requests), 3)
            events = await self.ask(say(real), lies(), before=[{"role": "user", "content": "앞"},
                                                               {"role": "assistant", "content": "[글](https://real.example/a)"}])
        self.assertNotIn({"replace": ""}, events)                 # 앞 대화에서 준 출처는 다시 써도 된다

    async def test_second_lie_is_kept_with_a_warning(self):
        with patch.object(CONFIG.agent, "quick_check", True):
            events = await self.ask(say("저장했습니다"), lies(undone=True), say("저장했습니다"), lies(undone=True))
        self.assertIn({"notice": agent.NOT_CONFIRMED}, events)
        self.assertEqual(events.count({"replace": ""}), 1)
        self.assertTrue(events[-1]["done"])
        self.assertEqual(len(self.requests), 4)

    async def test_first_answer_is_kept_when_answering_again_fails(self):
        """거짓말 검사에 걸려 지운 답도, 다시 쓴 답이 안 나오면 알림과 함께 보여 주고 저장한다."""
        for failures in ([httpx.ConnectError("꺼짐")], [say(""), say("")], [use(READ), httpx.ConnectError("꺼짐")]):
            with self.subTest(failures=failures), patch.object(CONFIG.agent, "quick_check", True):
                self.pool.saved.clear()
                events = await self.ask(say("첫 답"), lies(unsourced=True), *failures)
                self.assertFalse(any("error" in e for e in events))
                self.assertEqual(events[-3:-1], [{"notice": f"{agent.DRAFT_SHOWN} {agent.NOT_CONFIRMED}"}, {"content": "첫 답"}])
                self.assertEqual(self.pool.saved[-1][2], "첫 답")
                self.assertTrue(events[-1]["saved"])

    async def test_honest_answer_is_checked_once_and_kept(self):
        with patch.object(CONFIG.agent, "quick_check", True):
            events = await self.ask(say("답"), lies())
        self.assertEqual(len(self.requests), 2)
        self.assertFalse(any("replace" in e or "check" in e for e in events))

    async def test_failed_lie_check_keeps_the_answer(self):
        for broken in (httpx.ReadTimeout("늦음"), {"message": {"content": "{"}}, {"message": {"content": "{}"}}):
            with self.subTest(broken=broken), patch.object(CONFIG.agent, "quick_check", True):
                events = await self.ask(say("답"), broken)
                self.assertTrue(events[-1]["done"])
                self.assertFalse(any("replace" in e or "error" in e for e in events))

    async def test_lie_check_comes_before_the_chosen_review(self):
        with patch.object(CONFIG.agent, "quick_check", True):
            events = await self.ask(say("답"), lies(), verdict("", "없음"), reflect=True)
        self.assertEqual([e["check"]["status"] for e in events if "check" in e], ["running", "ok"])
        self.assertEqual(len(self.requests), 3)

    def test_quick_input_shows_tools_sources_and_both_ends(self):
        talk = [{"role": "user", "content": "앞 질문"}, {"role": "assistant", "content": "앞 답"},
                {"role": "user", "content": "질문"}, {"role": "tool", "tool_name": SEARCH, "content": "가" * 999}]
        text = review.quick_input(talk, 2, "처음" + "나" * 9000 + "끝 [1]\n\n**출처**\n\n- [1] [제목](https://a.kr)")
        self.assertNotIn("a.kr", text)                            # 출처는 코드가 따로 가린다
        for part in ("앞 질문", "앞 답", SEARCH, "처음", "끝"):
            self.assertIn(part, text)
        self.assertLess(len(text), 5000)
        self.assertIn("실제로 쓴 도구]\n없음", review.quick_input(talk[:3], 2, "답"))

    async def test_chosen_review_has_no_reason(self):
        events = await self.ask(say("1 + 1 = 2"), verdict("", "없음"), reflect=True)
        self.assertNotIn("why", events[-2]["check"])

    def test_has_calculation(self):
        for draft in ("$$P = \\frac{504}{1024} \\approx 0.492$$", "180 − 90 = **90명**", "$0.99 \\times 0.01 = 0.0099$", "(60 + 40) ÷ 2 = 50"):
            self.assertTrue(review.has_calculation("질문", draft), draft)
        self.assertTrue(review.has_calculation("1부터 1000까지 3의 배수는 몇 개야?", "333개입니다."))
        for draft in ("```python\nx = 1 + 2 = 3\n```", "세종(1397~1450)은 1418년에 왕이 되었다.", "https://a.kr/1-2=3", "1. 물을 붓는다\n2. 끓인다"):
            self.assertFalse(review.has_calculation("평균 수명이 뭐야?", draft), draft)

    def test_calculation_rule_is_fast_on_endless_text(self):
        started = time.perf_counter()
        for piece in ("1", "1-", "1,", " ", "1 - 2 ", "\\frac{1}{", "`", "("):
            review.has_calculation("질문", "1 - 2" + piece * 40000)
        self.assertLess(time.perf_counter() - started, 2)

    async def test_draft_is_kept_when_rewrite_is_empty(self):
        events = await self.ask(say("초안"), verdict("틀림", "고쳐야 함"), say(""), reflect=True)
        self.assertEqual(self.pool.saved[-1][2], "초안")
        self.assertEqual(events[-2], {"content": "초안"})

    async def test_draft_is_kept_when_rewrite_fails(self):
        """고쳐 쓰다 오류가 나도 다 쓴 처음 답변은 보여 주고 저장한다."""
        broken = [{"message": {"content": "고치다"}}, {"error": "형식 오류"}]
        for failures in ([httpx.ReadTimeout("느림")], [BrokenStream()], [broken] * (agent.BAD_REPLIES + 1),
                         [use(READ), httpx.ConnectError("꺼짐")]):
            with self.subTest(failures=failures):
                self.pool.saved.clear()
                events = await self.ask(say("초안"), verdict("틀림", "고쳐야 함"), *failures, reflect=True)
                self.assertFalse(any("error" in e for e in events))
                self.assertEqual(self.pool.saved[-1][2], "초안")
                self.assertTrue(events[-1]["saved"])
                shown = ""                                     # 화면이 보여 줄 글 (static/js/answer.js 와 같은 규칙)
                for e in events:
                    revise = e.get("check", {}).get("status") == "revise"
                    shown = "" if revise or "tool_call" in e else e.get("replace", shown + e.get("content", ""))
                self.assertEqual(shown, "초안")

    async def test_length_cap_is_sent_and_noticed(self):
        cut = [{"message": {"content": "같은 말 같은 말"}}, {"done": True, "done_reason": "length"}]
        events = await self.ask(cut)
        self.assertEqual(self.requests[0]["options"]["num_predict"], CONFIG.ollama.num_predict)
        self.assertTrue(any("길이 상한" in e.get("notice", "") for e in events))
        self.assertTrue(events[-1]["saved"])                  # 잘린 답이라도 보여 주고 저장한다

    async def test_review_has_its_own_cap(self):
        await self.ask(say("초안"), verdict("", "없음"), reflect=True)
        self.assertEqual(self.requests[1]["options"]["num_predict"], review.CHECK_TOKENS)

    async def test_bad_tool_arguments_do_not_break_the_answer(self):
        for bad in ([1, 2], "[1]", "3", "{깨짐"):
            call = [{"message": {"tool_calls": [{"function": {"name": READ, "arguments": bad}}]}}, {"done": True}]
            with self.subTest(bad):
                events = await self.ask(call, say("답"))
                self.assertTrue(next(e for e in events if "tool_result" in e)["tool_result"]["error"])
                self.assertTrue(events[-1]["saved"])

    async def test_tools_are_told_who_is_asking(self):
        await self.ask(use(READ), say("답"))
        self.assertEqual(self.mcp.meta, {"chatbot/user_id": "g-1"})

    # ── 그림 그리기 : 그리지 않고 그렸다고 하는 답을 막는다 ──
    ARGS = {"kind": "picture", "prompt": "a cat", "title": "고양이"}
    fails = False                    # 그림 도구가 그리지 못한 것으로 할지
    LIE = "고양이 그림이 완성되었습니다! 🎨"

    def offer_painting(self):
        hub.clients["paint"] = self.mcp
        hub.routes[agent.PAINT_TOOL] = ("paint", "draw_picture")
        hub.tools.append({"type": "function", "function": {"name": agent.PAINT_TOOL, "description": "", "parameters": {}}})
        real = hub.call

        async def call(name, *args):
            out = await real(name, *args)
            out.downloads = ["고양이.jpg"] if name == agent.PAINT_TOOL and not self.fails else []
            return out
        fake = patch.object(hub, "call", call)
        fake.start()
        self.addCleanup(fake.stop)

    def draw(self):
        return [{"message": {"tool_calls": [{"function": {"name": agent.PAINT_TOOL, "arguments": self.ARGS}}]}}, {"done": True}]

    async def ask_to_draw(self, *replies, question="고양이를 그려 줘", user=OWNER_ID, **more):
        if agent.PAINT_TOOL not in hub.routes:
            self.offer_painting()
        return await self.ask(*replies, question=question, user=user, **more)

    async def test_lie_is_erased_and_the_picture_is_drawn(self):
        events = await self.ask_to_draw(say(self.LIE), self.draw(), say("고양이를 그렸습니다."))
        self.assertIn({"replace": ""}, events)
        self.assertEqual(self.mcp.calls, ["draw_picture"])
        self.assertEqual(events[-1]["picture"], self.ARGS)                       # 화면이 다음 질문 때 돌려보낸다
        self.assertEqual(self.pool.saved[-1][2], "고양이를 그렸습니다.")
        self.assertEqual(json.loads(self.pool.saved[-1][3])["picture"], self.ARGS)

    async def test_endless_lie_becomes_an_honest_answer(self):
        events = await self.ask_to_draw(say(self.LIE))
        self.assertEqual(len(self.requests), agent.PAINT_RETRIES + 1)
        self.assertEqual(self.pool.saved[-1][2], agent.NOT_DRAWN)
        self.assertIn({"replace": agent.NOT_DRAWN}, events)
        self.assertNotIn("picture", events[-1])

    async def test_failed_drawing_is_not_called_a_success(self):
        self.fails = True
        await self.ask_to_draw(self.draw(), say(self.LIE))
        self.assertEqual(self.pool.saved[-1][2], agent.NOT_DRAWN)

    async def test_any_answer_without_drawing_is_questioned_once(self):
        await self.ask_to_draw(say("고양이가 예쁘게 앉아 있습니다."))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.pool.saved[-1][2], "고양이가 예쁘게 앉아 있습니다.")     # 그렸다고 하지 않았으면 답은 둔다

    async def test_honest_answers_are_left_alone(self):
        self.fails = True                                                        # 도식은 도구가 그리지 않고 까닭을 알려 준다
        await self.ask_to_draw(self.draw(), say("그리지 못했습니다. `/info 고양이` 로 물어보세요."))
        self.assertEqual(len(self.requests), 2)
        await self.ask_to_draw(say("어떤 고양이를 그려 드릴까요?"))
        self.assertEqual(len(self.requests), 1)
        await self.ask_to_draw(say("고흐가 1889년에 그렸습니다."), question="이 그림은 누가 그렸어?")
        self.assertEqual(len(self.requests), 1)
        await self.ask_to_draw(say(self.LIE), user="g-1")                                # 소유자가 아니면 도구도 없다
        self.assertEqual(len(self.requests), 1)

    async def test_past_pictures_come_back_as_tool_calls(self):
        before = [{"role": "user", "content": "고양이를 그려 줘"}, {"role": "assistant", "content": "그렸습니다.", "picture": self.ARGS}]
        await self.ask_to_draw(self.draw(), say("그렸습니다."), before=before, question="더 밝게 해 줘")
        sent = self.requests[0]["messages"][1:]
        self.assertEqual([m["role"] for m in sent], ["user", "assistant", "tool", "assistant", "user"])
        self.assertEqual(sent[1]["tool_calls"][0]["function"], {"name": agent.PAINT_TOOL, "arguments": self.ARGS})
        self.assertEqual(self.pool.saved[-2][2], "더 밝게 해 줘")
        await self.ask_to_draw(say("답"), before=before, question="더 밝게 해 줘", user="g-1")     # 도구를 주지 않으면 기록도 뺀다
        self.assertEqual([sorted(m) for m in self.requests[0]["messages"][1:]], [["content", "role"]] * 3)


class SaveChatTest(AgentTest):
    """'지금까지 대화내용을 HTML로 저장해줘' ('/html') : 지금 대화만 담는다."""
    BEFORE = ({"role": "user", "content": "김치찌개 끓이는 법"}, {"role": "assistant", "content": "볶다가 끓입니다."})

    def connect_files_and_memory(self):
        hub.clients.update(history=self.mcp, files=self.mcp)
        for name in (agent.HTML_TOOL, agent.external.HISTORY_TOOL):
            hub.routes[name] = tuple(name.split("__"))
            hub.tools.append({"type": "function", "function": {"name": name, "description": "", "parameters": {}}})
        memory = patch.object(db, "load_memory", AsyncMock(return_value="다른 대화의 비밀"))
        memory.start()
        self.addCleanup(memory.stop)

    async def test_only_this_conversation(self):
        self.connect_files_and_memory()
        for question in (agent.SAVE_CHAT, "지금까지 대화 내용을 HTML로 저장해 줘"):
            with self.subTest(question):
                self.pool.saved.clear()
                await self.ask(use(agent.HTML_TOOL), say("만들었습니다"), question=question, before=self.BEFORE,
                               switches={"web": True, "bible": True, "infographic": True})
                system, *chat = self.requests[0]["messages"]
                self.assertNotIn("다른 대화의 비밀", system["content"])
                self.assertEqual(self.tool_names(0), [agent.HTML_TOOL])                # 다른 대화 · 웹을 찾지 못한다
                self.assertEqual([m["content"] for m in chat], [*(m["content"] for m in self.BEFORE), f"{question}\n\n{agent.SAVE_NOTE}"])
                self.assertEqual(self.pool.saved[0][2], question)                      # DB 에는 쓴 그대로

    async def test_sources_of_every_answer_are_in_the_file(self):
        self.connect_files_and_memory()
        before = [{"role": "user", "content": "가"}, {"role": "assistant", "content": "사실 [1]\n\n**출처**\n\n- [1] [가](https://a.com/1)"},
                  {"role": "user", "content": "나"}, {"role": "assistant", "content": "다른 사실 [1]\n\n**출처**\n\n- [1] [나](https://b.com/1)"}]
        make = [{"message": {"tool_calls": [{"function": {"name": agent.HTML_TOOL, "arguments": {"title": "t", "content": "번호를 뺀 정리"}}}]}}, {"done": True}]
        with patch.object(self.mcp, "call_tool", AsyncMock(side_effect=self.mcp.call_tool)) as call:
            await self.ask(make, say("만들었습니다"), question=agent.SAVE_CHAT, before=before)
        self.assertEqual(call.await_args.args[1]["content"],
                         "번호를 뺀 정리\n\n**출처**\n\n- [1] [가](https://a.com/1)\n- [2] [나](https://b.com/1)")
        sent = [m["content"] for m in self.requests[0]["messages"][1:]]
        self.assertEqual(sent[1::2], ["사실 [1]", "다른 사실 [2]"])                        # 겹친 번호를 바꿔 준다
        self.assertIn(agent.CITE_NOTE, sent[-1])

    async def test_other_questions_are_as_before(self):
        self.connect_files_and_memory()
        for question, before in (("그걸 HTML로 저장해줘", self.BEFORE), (agent.SAVE_CHAT, ())):      # 앞에 나눈 대화가 없으면 보통 질문
            with self.subTest(question):
                await self.ask(say("답"), question=question, before=before, switches={"web": True})
                self.assertIn("다른 대화의 비밀", self.requests[0]["messages"][0]["content"])
                self.assertIn(agent.external.HISTORY_TOOL, self.tool_names(0))
                self.assertEqual(self.requests[0]["messages"][-1]["content"], question)

    def test_screen_sends_the_same_words(self):
        script = (BASE_DIR / "static/js/app.js").read_text(encoding="utf-8")
        self.assertIn(f'const SAVE_HTML = "{agent.SAVE_CHAT}";', script)


class BibleFirstTest(AgentTest):
    """'/bible 질문' : 모델을 부르기 전에 성경 검색부터."""
    def connect_bible(self):
        hub.clients["bible"] = self.mcp
        hub.routes[agent.BIBLE_SEARCH] = ("bible", "search")

    async def test_bible_is_searched_first(self):
        self.connect_bible()
        events = await self.ask(say("답"), question="/bible 원수를 사랑하라")
        calls = [e["tool_call"] for e in events if "tool_call" in e]
        self.assertEqual(calls, [{"name": agent.BIBLE_SEARCH, "arguments": {"query": "원수를 사랑하라"}, "step": 0}])
        self.assertEqual(self.mcp.calls, ["search"])
        sent = self.requests[0]["messages"]
        self.assertEqual(sent[1]["content"], "원수를 사랑하라")                       # 모델에게는 /bible 없이
        self.assertEqual([m["role"] for m in sent[2:]], ["assistant", "tool"])        # 검색 요청 + 결과가 붙는다
        self.assertIn("[성경 질문]", sent[0]["content"])
        self.assertEqual([row[2] for row in self.pool.saved], ["/bible 원수를 사랑하라", "답"])   # DB 에는 쓴 그대로

    async def test_prefix_without_question(self):
        self.connect_bible()
        events = await self.ask(say("답"), question=" /BIBLE  ")
        self.assertIn("error", events[0])
        self.assertEqual(self.requests, [])
        self.assertEqual(self.mcp.calls, [])

    async def test_without_bible_server_answers_normally(self):
        events = await self.ask(say("답"), question="/bible 시편 23편")
        self.assertIn("notice", events[0])
        self.assertEqual([m["role"] for m in self.requests[0]["messages"]], ["system", "user"])
        self.assertTrue(events[-1]["saved"])

    async def test_switch_searches_every_question(self):
        self.connect_bible()
        events = await self.ask(say("답"), question="그 다음에 다윗은 어떻게 됐어?", switches={"bible": True})
        calls = [e["tool_call"] for e in events if "tool_call" in e]
        self.assertEqual(calls, [{"name": agent.BIBLE_SEARCH, "arguments": {"query": "그 다음에 다윗은 어떻게 됐어?"}, "step": 0}])
        self.assertIn("[성경 질문]", self.requests[0]["messages"][0]["content"])
        self.assertTrue(json.loads(self.pool.saved[-1][3])["switches"]["bible"])

    async def test_switch_off_keeps_bible_tools(self):
        self.connect_bible()
        hub.tools.append({"type": "function", "function": {"name": agent.BIBLE_SEARCH, "description": "", "parameters": {}}})
        await self.ask(say("답"), question="안녕", switches={"bible": False})
        self.assertEqual(self.mcp.calls, [])                                         # 먼저 찾지는 않지만
        self.assertIn(agent.BIBLE_SEARCH, self.tool_names(0))                         # 도구는 그대로 보인다

    async def test_reference_with_full_book_name_is_read_first(self):
        self.connect_bible()
        hub.routes[agent.BIBLE_READ] = ("bible", "read")
        events = await self.ask(say("답"), question="요한복음 3:16 과 시편 23편, 요한복음 3장 16절 풀이해 줘")
        calls = [e["tool_call"]["arguments"] for e in events if "tool_call" in e]
        self.assertEqual(calls, [{"reference": "요한복음 3:16"}, {"reference": "시편 23편"}])    # 같은 장절은 한 번
        self.assertEqual(self.mcp.calls, ["read", "read"])
        sent = self.requests[0]["messages"]
        self.assertEqual([m["role"] for m in sent[2:]], ["assistant", "tool", "tool"])
        self.assertEqual(len(sent[2]["tool_calls"]), 2)

    async def test_abbreviation_alone_is_not_looked_up(self):
        self.connect_bible()
        hub.routes[agent.BIBLE_READ] = ("bible", "read")
        await self.ask(say("답"), question="회의는 약 3:30 에 끝나고 요 3:16 은 나중에")
        self.assertEqual(self.mcp.calls, [])

    async def test_normal_question_is_untouched(self):
        self.connect_bible()
        await self.ask(say("답"), question="/bibles 는 무슨 뜻?")
        self.assertEqual(self.mcp.calls, [])
        self.assertEqual(self.requests[0]["messages"][1]["content"], "/bibles 는 무슨 뜻?")


# AgentTest 의 준비(setUp · ask)만 빌려 쓴다 — 물려받은 시험은 두 번 돌리지 않는다
for _name in dir(AgentTest):
    if _name.startswith("test_") and _name not in BibleFirstTest.__dict__:
        setattr(BibleFirstTest, _name, None)
