"""chatbot/external.py : 외부 모델은 소유자만, 한도 안에서만 쓰고, 쓰지 못하면 집 모델이 답한다."""

import json
import unittest
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException
from mcp_types import TextContent

import agent_main
from chatbot import agent, external, models
from chatbot.auth import User
from chatbot.database import db
from chatbot.mcp_hub import hub
from chatbot.schema import ChatRequest
from config import CONFIG, OWNER_ID

HOME, TERRA = CONFIG.ollama.model, CONFIG.external.model
READ, HISTORY = "docs__read_document", external.HISTORY_TOOL
OWNER, GUEST = User(OWNER_ID, "", "주인"), User("g-1", "", "손님")
USAGE = {"input_tokens": 1_000_000, "input_tokens_details": {"cached_tokens": 200_000}, "output_tokens": 100_000}


def sse(*events):
    return httpx.Response(200, text="".join(f"event: x\ndata: {json.dumps(e)}\n\n" for e in events))


def text(words):
    return {"type": "response.output_text.delta", "delta": words}


def call(tool, **args):
    return {"type": "response.output_item.done",
            "item": {"type": "function_call", "call_id": "c1", "name": tool, "arguments": json.dumps(args)}}


THOUGHT = {"type": "response.output_item.done", "item": {"type": "reasoning", "id": "r1", "summary": [], "encrypted_content": "암호", "status": "x"}}
END = {"type": "response.completed", "response": {"usage": USAGE}}


class FakeSpend:
    """DB 대신 쓴 금액을 적는다."""
    def __init__(self, spent=0.0):
        self.spent, self.rows = spent, []

    async def reserve_spend(self, _model, usd, limit):
        if self.spent + sum(self.rows) + usd > limit:
            return None
        self.rows.append(usd)
        return len(self.rows) - 1

    async def settle_spend(self, spend_id, usd, *_):
        self.rows[spend_id] = usd


class ExternalCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.spend = FakeSpend()
        pool = SimpleNamespace(fetch=AsyncMock(return_value=[]))
        for target, name, value in (
                (external, "read_env", lambda key: "test-key"), (db, "pool", pool), (db, "save_turn", AsyncMock(return_value=True)),
                (db, "reserve_spend", self.spend.reserve_spend), (db, "settle_spend", self.spend.settle_spend),
                (db, "month_spend", AsyncMock(return_value=1.5)), (db, "load_memory", AsyncMock(return_value="다른 대화의 비밀")),
                (models, "installed", AsyncMock(return_value={HOME: None})), (models, "context", AsyncMock(return_value=CONFIG.ollama.num_ctx)),
                (agent.ollama, "default_model_ready", AsyncMock(return_value=True)), (CONFIG.agent, "quick_check", False), (external, "log", lambda _: None), (agent, "log", lambda _: None)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class WhoCanUse(ExternalCase):
    async def test_only_owner_sees_it(self):
        mine, theirs = await agent_main.model_list(OWNER), await agent_main.model_list(GUEST)
        self.assertEqual(mine, {"models": [HOME, TERRA], "external": {"model": TERRA, "label": "Terra", "spent": 1.5, "limit": 10}})
        self.assertEqual(theirs, {"models": [HOME], "external": None})

    async def test_guest_request_is_refused(self):
        with patch.object(agent_main.jobs, "start") as start, self.assertRaises(HTTPException) as e:
            await agent_main.chat(ChatRequest(messages=[], model=TERRA), GUEST)
        self.assertEqual(e.exception.status_code, 400)
        start.assert_not_called()

    async def test_hidden_when_not_ready(self):
        for target, name, value in ((external, "read_env", lambda key: ""), (db, "pool", None), (external.EXTERNAL, "enabled", False)):
            with self.subTest(name), patch.object(target, name, value):
                self.assertEqual(await models.choices(OWNER_ID), [HOME])


class Convert(unittest.TestCase):
    def test_tool_results_are_paired_in_order(self):
        used = [{"id": "c1", "_reasoning": [{"type": "reasoning"}], "function": {"name": "a", "arguments": {"글": 1}}},
                {"function": {"name": "b", "arguments": {}}}]
        system, items = external.to_input([
            {"role": "system", "content": "안내"}, {"role": "user", "content": "질문", "images": ["/9j/4AAQSkZJRgAB"]},
            {"role": "assistant", "content": "", "tool_calls": used},
            {"role": "tool", "content": "가"}, {"role": "tool", "content": "나", "images": ["iVBORw0KGgoAAAAN"]}])
        self.assertEqual(system, "안내")
        self.assertTrue(items[0]["content"][1]["image_url"].startswith("data:image/jpeg;"))
        self.assertEqual([i["type"] for i in items[1:]], ["reasoning", "function_call", "function_call", *["function_call_output"] * 2])
        self.assertEqual([i["call_id"] for i in items[2:4]], [i["call_id"] for i in items[4:]])
        self.assertEqual(items[2]["arguments"], '{"글": 1}')
        self.assertTrue(items[5]["output"][1]["image_url"].startswith("data:image/png;"))

    def test_cost(self):
        self.assertAlmostEqual(external.real_cost(USAGE)[0], 0.8 + 0.01 + 0.5)
        picture = [{"role": "user", "content": "", "images": ["x" * 5_000_000]}]
        self.assertLess(external.worst_cost(picture, []), 0.2)                # 이미지는 글자 수로 세지 않는다


class AgentWithExternal(ExternalCase):
    def setUp(self):
        super().setUp()
        result = SimpleNamespace(is_error=False, content=[TextContent(type="text", text="결과")], structured_content=None)
        for name in (READ, HISTORY):
            server = name.split("__")[0]
            hub.clients[server] = SimpleNamespace(call_tool=AsyncMock(return_value=result))
            hub.routes[name] = tuple(name.split("__"))
            hub.tools.append({"type": "function", "function": {"name": name, "description": "", "parameters": {}}})
        self.addCleanup(hub.clear)

    async def ask(self, *replies, user=OWNER_ID, home="집 답", messages=None, **request):
        """질문 하나를 끝까지 돌린다. replies 는 OpenAI 가 차례로 낼 응답이고, Ollama 는 늘 home 이라고 답한다."""
        self.sent, self.home = [], []

        def server(request):
            body = json.loads(request.content)
            if request.url.host == "api.openai.com":
                self.sent.append(body)
                reply = replies[len(self.sent) - 1]
                if isinstance(reply, Exception):
                    raise reply
                return reply
            self.home.append(body)
            return httpx.Response(200, text="".join(json.dumps(c) + "\n" for c in ({"message": {"content": home}}, {"done": True})))

        real = httpx.AsyncClient
        with patch.object(agent.httpx, "AsyncClient", lambda **_: real(transport=httpx.MockTransport(server))):
            req = ChatRequest(messages=messages or [{"role": "user", "content": "질문"}], model=TERRA, session_id="s", **request)
            return [json.loads(line) async for line in agent.stream_agent(req, user)]

    @staticmethod
    def shown(events):
        """화면에 마지막으로 남는 답변."""
        words = ""
        for e in events:
            words = e["replace"] if "replace" in e else words + e.get("content", "")
        return words

    async def test_answer_and_cost(self):
        events = await self.ask(sse(text("외부 "), text("답"), END), think=False)
        self.assertEqual(self.shown(events), "외부 답")
        self.assertFalse(self.home)
        self.assertAlmostEqual(self.spend.rows[0], 1.31)                      # 최대 요금이 실제 요금으로 바뀐다
        body = self.sent[0]
        self.assertEqual((body["store"], body["reasoning"]["effort"]), (False, CONFIG.external.effort))
        self.assertIn(CONFIG.external.prompt[0], body["instructions"])
        self.assertNotIn("다른 대화의 비밀", json.dumps(body, ensure_ascii=False))
        self.assertEqual(db.save_turn.await_args.args[3]["timing"]["model"], TERRA)

    async def test_attachment_is_read_by_external(self):
        question = {"role": "user", "content": f"요약\n\n{CONFIG.upload.attach_mark}\n- a.pdf", "images": ["iVBORw0KGgoAAAAN"]}
        events = await self.ask(sse(THOUGHT, call(READ, name="a.pdf"), END), sse(text("외부 답"), END), messages=[question])
        self.assertEqual(self.shown(events), "외부 답")
        self.assertFalse(self.home)
        self.assertEqual([i.get("type") for i in self.sent[1]["input"]], [None, "reasoning", "function_call", "function_call_output"])
        self.assertEqual(self.sent[1]["input"][0]["content"][1]["type"], "input_image")

    async def test_other_conversations_stay_home(self):
        events = await self.ask(sse(THOUGHT, call(HISTORY, query="예전"), END))
        self.assertEqual(self.shown(events), "집 답")
        self.assertEqual(len(self.sent), 1)                                   # 찾은 결과는 나가지 않는다
        self.assertEqual(self.home[0]["model"], HOME)
        self.assertNotIn("_reasoning", json.dumps(self.home))
        self.assertTrue(any("집 모델" in e.get("notice", "") for e in events))

    async def test_home_answers_when_external_fails(self):
        cut = sse(text("앞부분"))
        for reply, cost in ((httpx.Response(429, json={"error": {"code": "x"}}), 0), (httpx.ConnectError("끊김"), None),
                            (cut, None), (sse(text("앞"), {"type": "response.failed", "response": {}}), None)):
            with self.subTest(str(reply)):
                self.spend.rows.clear()
                events = await self.ask(reply)
                self.assertEqual(self.shown(events), "집 답")
                self.assertEqual(sum("notice" in e for e in events), 1)
                self.assertTrue(events[-1]["done"])
                (self.assertEqual if cost == 0 else self.assertGreater)(self.spend.rows[0], 0)     # 모르면 최대 요금을 남긴다

    async def test_monthly_limit(self):
        self.spend.spent = 9.99
        events = await self.ask()
        self.assertEqual((self.shown(events), self.sent), ("집 답", []))
        self.assertTrue(any("한도 $10" in e.get("notice", "") for e in events))
        with patch.object(db, "reserve_spend", AsyncMock(side_effect=OSError("DB 끊김"))):
            self.assertEqual(self.shown(await self.ask()), "집 답")            # 쓴 금액을 모르면 부르지 않는다
        self.assertFalse(self.sent)

    async def test_quick_check_waits_for_no_one(self):
        for ready, asked in ((True, 1), (False, 0)):
            with patch.object(CONFIG.agent, "quick_check", True), patch.object(agent, "quick_check", AsyncMock(return_value=[])) as check, \
                 patch.object(agent.ollama, "default_model_ready", AsyncMock(return_value=ready)):
                self.assertEqual(self.shown(await self.ask(sse(text("외부 답"), END))), "외부 답")
            self.assertEqual(check.await_count, asked)
            if asked:
                self.assertEqual(check.await_args.args[1], HOME)

    async def test_guest_never_reaches_external(self):
        self.assertEqual(self.shown(await self.ask(user="g-1")), "집 답")
        self.assertFalse(self.sent)

    async def test_stopping_keeps_worst_cost(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse(text("가"), text("나"), END))) as client:
            async with aclosing(external.chat_stream(client, [{"role": "user", "content": "질문"}], [], False)) as chunks:
                await anext(chunks)
        self.assertGreater(self.spend.rows[0], 0.08)
