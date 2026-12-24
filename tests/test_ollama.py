import json
import unittest

import httpx

from chatbot import ollama
from config import CONFIG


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
