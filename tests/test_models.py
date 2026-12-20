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
            self.assertEqual(await models.choices(), [DEFAULT, "a-chat", "z-chat"])     # 임베딩 · 클라우드 모델은 뺀다
            self.assertTrue(await models.is_usable("z-chat"))
            for name in ("cloud", "embed", "없는 모델", ""):
                self.assertFalse(await models.is_usable(name), name)
        self.assertFalse(models.can("z-chat", "tools"))
        self.assertTrue(models.can("a-chat", "thinking"))
        self.assertTrue(models.can("모름", "tools"))

    async def test_default_model_without_ollama(self):
        def down(request):
            raise httpx.ConnectError("꺼짐", request=request)
        with self.ollama(down), patch.object(models, "log"):
            self.assertEqual(await models.choices(), [DEFAULT])
