"""chatbot/external.py : 외부 모델은 소유자만, 한도 안에서만 쓰고, 쓰지 못하면 집 모델이 답한다."""

import json
import unittest
from contextlib import aclosing
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import anthropic
import httpx
import httpx2
from fastapi import HTTPException
from mcp_types import TextContent

import agent_main
from chatbot import agent, claude, external, models
from chatbot.auth import User
from chatbot.database import db
from chatbot.mcp_hub import hub
from chatbot.schema import ChatRequest
from config import CONFIG, OWNER_ID

HOME, (TERRA, SONNET) = CONFIG.ollama.model, [m.model for m in CONFIG.external.models]
TERRA_SPEC, SONNET_SPEC = CONFIG.external.models
READ, HISTORY = "docs__read_document", external.HISTORY_TOOL
ENV = {"OPENAI_BALANCE": "8 2026-01-31 19:00", "ANTHROPIC_BALANCE": "20 2026-01-31 19:00"}      # 잔액과 그것을 본 시각
SEEN = datetime(2026, 1, 31, 19).astimezone()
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

    async def reserve_spend(self, model, usd, limit):
        self.asked = (model, limit)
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
                (external, "read_env", lambda key: ENV.get(key, "test-key")), (db, "pool", pool), (db, "save_turn", AsyncMock(return_value=True)),
                (db, "reserve_spend", self.spend.reserve_spend), (db, "settle_spend", self.spend.settle_spend),
                (db, "spends", AsyncMock(return_value=(0.5, 1.5))), (db, "load_memory", AsyncMock(return_value="다른 대화의 비밀")),
                (models, "installed", AsyncMock(return_value={HOME: None})), (models, "context", AsyncMock(return_value=CONFIG.ollama.num_ctx)),
                (agent.ollama, "default_model_ready", AsyncMock(return_value=True)), (CONFIG.agent, "quick_check", False), (external, "log", lambda _: None), (agent, "log", lambda _: None)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class WhoCanUse(ExternalCase):
    async def test_only_owner_sees_it(self):
        mine, theirs = await agent_main.model_list(OWNER), await agent_main.model_list(GUEST)
        self.assertEqual(mine, {"models": [HOME, TERRA, SONNET], "external": {
            "models": [{"model": TERRA, "label": "Terra", "company": "OpenAI", "spent": 0.5, "left": 6.5},
                       {"model": SONNET, "label": "Claude Sonnet 5.6", "company": "Anthropic", "spent": 0.5, "left": 18.5}]}})
        self.assertEqual([c.args for c in db.spends.await_args_list], [(m, CONFIG.external.spent_since, SEEN) for m in (TERRA, SONNET)])
        self.assertEqual(theirs, {"models": [HOME], "external": None})

    async def test_spending_unknown_or_over(self):
        for spends, spent, left in ((None, None, None), ((0, 0), 0, 8), ((1, 11), 1, 0)):
            with patch.object(db, "spends", AsyncMock(return_value=spends)):
                info = await external.menu_info(OWNER_ID)
                self.assertEqual((info["models"][0]["spent"], info["models"][0]["left"]), (spent, left))

    async def test_balance_missing_or_wrong(self):
        for written in ("", "8", "팔 2026-01-31", "8 어제"):
            with self.subTest(written), patch.dict(ENV, OPENAI_BALANCE=written):
                info = await external.menu_info(OWNER_ID)
                self.assertEqual((info["models"][0]["spent"], info["models"][0]["left"]), (0.5, None))      # 쓴 금액은 그대로 보인다
                self.assertEqual(info["models"][1]["left"], 18.5)

    async def test_guest_request_is_refused(self):
        for model in (TERRA, SONNET):
            with patch.object(agent_main.jobs, "start") as start, self.assertRaises(HTTPException) as e:
                await agent_main.chat(ChatRequest(messages=[{"role": "user", "content": "질문"}], model=model), GUEST)
            self.assertEqual(e.exception.status_code, 400)
            start.assert_not_called()

    async def test_only_companies_with_a_key(self):
        for key, model in (("OPENAI_API_KEY", TERRA), ("ANTHROPIC_API_KEY", SONNET)):
            with patch.object(external, "read_env", lambda name, key=key: "k" if name == key else ""):
                self.assertEqual(await models.choices(OWNER_ID), [HOME, model])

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
        self.assertAlmostEqual(external.real_cost(TERRA_SPEC, 1_000_000, 200_000, 0, 100_000), 0.8 + 0.01 + 0.5)
        self.assertAlmostEqual(external.real_cost(SONNET_SPEC, 1_000_000, 200_000, 100_000, 100_000), 1.4 + 0.02 + 0.25 + 1)
        picture = [{"role": "user", "content": "", "images": ["x" * 5_000_000]}]
        self.assertLess(external.worst_cost(TERRA_SPEC, picture, []), 0.2)                # 이미지는 글자 수로 세지 않는다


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

    async def ask(self, *replies, user=OWNER_ID, home="집 답", messages=None, model=TERRA, **request):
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
            req = ChatRequest(messages=messages or [{"role": "user", "content": "질문"}], model=model, session_id="s", **request)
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
        self.assertEqual((body["store"], body["reasoning"]["effort"]), (False, TERRA_SPEC.effort))
        self.assertIn(TERRA_SPEC.prompt[0], body["instructions"])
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
        self.assertEqual(self.spend.asked[1], 10)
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
            async with aclosing(external.chat_stream(client, TERRA, [{"role": "user", "content": "질문"}], [], False)) as chunks:
                await anext(chunks)
        self.assertGreater(self.spend.rows[0], 0.08)


# ── Claude ───────────────────────────────────────────────────
def message(*blocks, stop="end_turn", usage=None):
    """Claude 가 스트리밍으로 보내는 답 하나. stop=None 이면 끝을 알리지 않고 끊긴다."""
    used = {"input_tokens": 100_000, "cache_read_input_tokens": 200_000, "cache_creation_input_tokens": 100_000, "output_tokens": 1}
    events = [{"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": SONNET, "content": [],
                                                    "stop_reason": None, "stop_sequence": None, "usage": used}}]
    for n, block in enumerate(blocks):
        empty, deltas = {
            "text": lambda b: ({"text": ""}, [{"type": "text_delta", "text": b["text"]}]),
            "thinking": lambda b: ({"thinking": "", "signature": ""}, [{"type": "thinking_delta", "thinking": b["thinking"]},
                                                                       {"type": "signature_delta", "signature": "서명"}]),
            "tool_use": lambda b: ({"id": b["id"], "name": b["name"], "input": {}},
                                   [{"type": "input_json_delta", "partial_json": json.dumps(b["input"])}])}[block["type"]](block)
        events.append({"type": "content_block_start", "index": n, "content_block": {"type": block["type"], **empty}})
        events += [{"type": "content_block_delta", "index": n, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": n})
    if stop:
        events += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 100_000}},
                   {"type": "message_stop"}]
    return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                           text="".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events))


def says(words):
    return {"type": "text", "text": words}


def uses(tool, call_id="toolu_1", **args):
    return {"type": "tool_use", "id": call_id, "name": tool, "input": args}


class AgentWithClaude(AgentWithExternal):
    """같은 시험을 Claude 로도 한다 (OpenAI 의 모양을 보는 시험은 아래에서 바꾼다)."""

    async def ask(self, *replies, **request):
        asked = []

        def server(request):
            asked.append(json.loads(request.content))
            self.headers = request.headers
            reply = replies[len(asked) - 1]
            if isinstance(reply, Exception):
                raise reply
            return reply

        def client():
            return anthropic.AsyncAnthropic(api_key="test-key", max_retries=0,
                                            http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(server)))

        with patch.object(claude, "make_client", client):
            events = await super().ask(model=SONNET, **request)
        self.assertFalse(self.sent)                                           # OpenAI 로는 아무것도 가지 않는다
        self.sent = asked
        return events

    async def test_answer_and_cost(self):
        events = await self.ask(message({"type": "thinking", "thinking": "속생각"}, says("클로드 답")), think=False)
        self.assertEqual(self.shown(events), "클로드 답")
        self.assertFalse(any("thinking" in e for e in events))
        self.assertAlmostEqual(self.spend.rows[0], 0.2 + 0.02 + 0.25 + 1)
        body = self.sent[0]
        self.assertEqual((body["model"], body["output_config"]["effort"]), (SONNET, SONNET_SPEC.effort))
        self.assertIn(SONNET_SPEC.prompt[0], body["system"])
        self.assertNotIn("다른 대화의 비밀", json.dumps(body, ensure_ascii=False))
        self.assertIn(claude.BETAS[0], self.headers["anthropic-beta"])
        self.assertEqual(db.save_turn.await_args.args[3]["timing"]["model"], SONNET)

    async def test_thinking_is_shown_when_asked(self):
        events = await self.ask(message({"type": "thinking", "thinking": "속생각"}, says("답")), think=True)
        self.assertEqual("".join(e.get("thinking", "") for e in events), "속생각")
        self.assertEqual((self.sent[0]["thinking"]["display"], self.sent[0]["output_config"]["effort"]), ("summarized", SONNET_SPEC.think_effort))

    async def test_attachment_is_read_by_external(self):
        question = {"role": "user", "content": f"요약\n\n{CONFIG.upload.attach_mark}\n- a.pdf", "images": ["iVBORw0KGgoAAAAN"]}
        first = message({"type": "thinking", "thinking": "속생각"}, says("볼게요"), uses(READ, "t1", name="a.pdf"), uses(READ, "t2", name="b.pdf"),
                        stop="tool_use")
        events = await self.ask(first, message(says("클로드 답")), messages=[question])
        self.assertTrue(self.shown(events).endswith("클로드 답"))
        self.assertFalse(self.home)
        asked, answer, results = self.sent[1]["messages"]
        self.assertEqual([b["type"] for b in asked["content"]], ["image", "text"])
        self.assertEqual([b["type"] for b in answer["content"]], ["thinking", "text", "tool_use", "tool_use"])
        self.assertEqual(answer["content"][0], {"type": "thinking", "thinking": "속생각", "signature": "서명"})    # 받은 그대로 돌려준다
        self.assertEqual([b["tool_use_id"] for b in results["content"]], ["t1", "t2"])                          # 결과는 메시지 하나에 모은다

    async def test_other_conversations_stay_home(self):
        events = await self.ask(message({"type": "thinking", "thinking": "속생각"}, uses(HISTORY, query="예전"), stop="tool_use"))
        self.assertEqual((self.shown(events), len(self.sent)), ("집 답", 1))
        self.assertNotIn("_blocks", json.dumps(self.home))
        self.assertTrue(any("집 모델" in e.get("notice", "") for e in events))

    async def test_home_answers_when_external_fails(self):
        refused = httpx2.Response(429, json={"type": "error", "error": {"type": "rate_limit_error", "message": "x"}})
        broken = httpx2.Response(200, headers={"content-type": "text/event-stream"},
                                 text='event: error\ndata: {"type":"error","error":{"type":"overloaded_error","message":"x"}}\n\n')
        for name, reply, cost in (("거절", refused, 0), ("연결 실패", httpx2.ConnectError("끊김"), None), ("시간 초과", httpx2.ReadTimeout("늦음"), None),
                                  ("도중에 끊김", message(says("앞부분"), stop=None), None), ("도중에 오류", broken, None),
                                  ("안전 정책", message(says("앞"), stop="refusal"), 1.47)):
            with self.subTest(name):
                self.spend.rows.clear()
                events = await self.ask(reply)
                self.assertEqual(self.shown(events), "집 답")
                self.assertEqual(sum("notice" in e for e in events), 1)
                if cost is None:
                    self.assertGreater(self.spend.rows[0], 0.3)               # 모르면 최대 요금을 남긴다
                else:
                    self.assertAlmostEqual(self.spend.rows[0], cost)

    async def test_cut_tool_call_is_not_run(self):
        events = await self.ask(message(says("앞부분"), uses(READ, name="a.pd"), stop="max_tokens"))
        self.assertFalse(any("tool_call" in e for e in events))
        self.assertTrue(any("길이 상한(32,000" in e.get("notice", "") for e in events))

    async def test_quick_check_waits_for_no_one(self):
        with patch.object(CONFIG.agent, "quick_check", True), patch.object(agent, "quick_check", AsyncMock(return_value=[])) as check:
            self.assertEqual(self.shown(await self.ask(message(says("답")))), "답")
        self.assertEqual(check.await_args.args[1], HOME)

    test_stopping_keeps_worst_cost = None


class ConvertForClaude(unittest.TestCase):
    def test_calls_made_by_the_app_are_paired(self):
        """앱이 대신 부른 도구에는 id 가 없고, 그림만 다시 시킬 때는 요청 중 하나만 남긴다."""
        blocks = [uses("a", "t1"), uses("b", "t2")]
        for calls in ([{"function": {"name": "a", "arguments": {"글": 1}}}, {"function": {"name": "b", "arguments": "{}"}}],
                      [{"id": "t1", "_blocks": blocks, "function": {"name": "a", "arguments": {"글": 1}}}]):
            system, items = claude.to_messages([
                {"role": "system", "content": "안내"}, {"role": "user", "content": "질문"}, {"role": "assistant", "content": "", "tool_calls": calls},
                *[{"role": "tool", "content": "결과"} for _ in calls], {"role": "user", "content": "이어서"}])
            self.assertEqual((system, [m["role"] for m in items]), ("안내", ["user", "assistant", "user"]))
            self.assertEqual([b["id"] for b in items[1]["content"]], [b["tool_use_id"] for b in items[2]["content"][:-1]])
            self.assertEqual((items[1]["content"][0]["input"], items[2]["content"][-1]["text"]), ({"글": 1}, "이어서"))
