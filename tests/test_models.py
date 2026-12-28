import unittest
from unittest.mock import patch

import httpx

from chatbot import models
from config import CONFIG

DEFAULT = CONFIG.ollama.model
TAGS = {"models": [
    {"name": "z-chat", "capabilities": ["completion"]},
    {"name": "a-chat", "capabilities": ["completion", "tools", "thinking"]},
    {"name": "embed", "capabilities": ["embedding"]},
    {"name": "cloud", "capabilities": ["completion"], "remote_host": "https://ollama.com"},
    {"name": DEFAULT, "capabilities": ["completion", "tools"]},
]}


class ModelsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for name, value in (("known", {}), ("checked_at", float("-inf"))):
            patcher = patch.object(models, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def ollama(self, answer):
        real = httpx.AsyncClient
        return patch.object(models.httpx, "AsyncClient", lambda **_: real(transport=httpx.MockTransport(answer)))

    async def test_choices(self):
        with self.ollama(lambda _: httpx.Response(200, json=TAGS)):
            self.assertEqual(await models.choices("g-1"), [DEFAULT, "a-chat", "z-chat"])     # 임베딩 · 클라우드 모델은 뺀다
            self.assertTrue(await models.is_usable("z-chat", "g-1"))
            for name in ("cloud", "embed", "없는 모델", ""):
                self.assertFalse(await models.is_usable(name, "g-1"), name)
        self.assertFalse(models.can("z-chat", "tools"))
        self.assertTrue(models.can("a-chat", "thinking"))
        self.assertTrue(models.can("모름", "tools"))

    async def test_default_model_without_ollama(self):
        def down(request):
            raise httpx.ConnectError("꺼짐", request=request)
        with self.ollama(down), patch.object(models, "log"):
            self.assertEqual(await models.choices("g-1"), [DEFAULT])


class ContextTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch.object(models, "contexts", {})
        patcher.start()
        self.addCleanup(patcher.stop)

    async def ask(self, name, answer):
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await models.context(client, name)

    async def test_smaller_model_limit_wins(self):
        def show(_):
            return httpx.Response(200, json={"model_info": {"qwen35.context_length": 262144}})

        self.assertEqual(await self.ask("small", show), min(262144, CONFIG.ollama.num_ctx))

    async def test_bigger_model_limit_uses_config(self):
        def show(_):
            return httpx.Response(200, json={"model_info": {"x.context_length": 10**9}})

        self.assertEqual(await self.ask("big", show), CONFIG.ollama.num_ctx)

    async def test_unknown_or_failed(self):
        self.assertEqual(await self.ask("none", lambda _: httpx.Response(200, json={})), CONFIG.ollama.num_ctx)
        self.assertEqual(await self.ask("down", lambda _: httpx.Response(500)), CONFIG.ollama.num_ctx)
        self.assertNotIn("down", models.contexts)          # 실패는 기억하지 않는다
