import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from chatbot import ollama
from config import CONFIG


class VisionTest(unittest.IsolatedAsyncioTestCase):
    async def test_passing_error_is_not_remembered_as_blind(self):
        """Ollama 가 한 번 오류를 냈다고 서버가 다시 뜰 때까지 이미지를 빼면 안 된다."""
        self.addCleanup(ollama.vision_cache.pop, "m", None)
        shows = iter([httpx.Response(500, json={"error": "busy"}), httpx.Response(200, json={"capabilities": ["completion"]})])
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: next(shows))) as client:
            self.assertTrue(await ollama.model_sees_images(client, "m"))       # 확인하지 못함 → 막지 않고, 기억하지 않는다
            self.assertNotIn("m", ollama.vision_cache)
            self.assertFalse(await ollama.model_sees_images(client, "m"))      # 다시 물어 정말 못 보는 것을 안다
            self.assertFalse(await ollama.model_sees_images(client, "m"))      # 기억한 값 (더 묻지 않는다)


class KeepAliveTest(unittest.IsolatedAsyncioTestCase):
    async def test_every_call_keeps_the_model_loaded(self):
        """한 번이라도 빠지면 Ollama 가 그 모델을 기본값(5분) 뒤에 내린다."""
        sent = []

        def answer(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"message": {"content": "네"}, "done": True})

        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            async for _ in ollama.chat_stream(client, "m", [], [], False):
                pass
            await ollama.ask(client, "m", [])
        self.assertEqual([body["keep_alive"] for body in sent], [CONFIG.ollama.keep_alive_min * 60] * 2)


class DefaultModelReady(unittest.IsolatedAsyncioTestCase):
    async def test_loads_in_background_only_once(self):
        started, finish = [], asyncio.Event()

        async def load():
            started.append(1)
            await finish.wait()

        with patch.object(ollama, "loaded_context", AsyncMock(side_effect=[None, None, 1000, httpx.ConnectError("꺼짐")])), \
             patch.object(ollama, "load_default_model", load), patch.object(ollama, "log"):
            self.assertFalse(await ollama.default_model_ready())
            await asyncio.sleep(0)
            self.assertFalse(await ollama.default_model_ready())               # 올리는 중이면 또 올리지 않는다
            self.assertTrue(await ollama.default_model_ready())
            finish.set()
            await asyncio.gather(*ollama.loading)
            self.assertFalse(await ollama.default_model_ready())               # Ollama 가 꺼져 있어도 답변을 막지 않는다
        self.assertEqual(started, [1])
