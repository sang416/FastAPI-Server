"""chatbot/foreign.py : 한국어 답에 섞인 중국어를 찾아 고치는지."""

import json
import unittest

import httpx

from chatbot.foreign import remove_foreign, stray_lines

ASK = [{"role": "user", "content": "FastAPI 가 뭐야?"}]
ANSWER = "2018년 공개后被 널리 쓰입니다.\n| 문서 | 코드를额外 만들 필요 없음 |\n방한(防寒) 용품\n```\n# 中文\n```"


class ForeignTest(unittest.IsolatedAsyncioTestCase):
    def test_finds_only_the_mixed_lines(self):
        self.assertEqual(stray_lines(ANSWER, ASK), {0: ["后被"], 1: ["额外"]})

    def test_leaves_requested_and_quoted_text(self):
        self.assertEqual(stray_lines("你好", [{"role": "user", "content": "중국어로 인사해 줘"}]), {})
        self.assertEqual(stray_lines("你好", [{"role": "user", "content": "say hi"}]), {})
        quoted = [{"role": "user", "content": "이 문서 요약해"}, {"role": "tool", "content": "회사명 華為 입니다"}]
        self.assertEqual(stray_lines("회사는 華為 입니다.", quoted), {})

    async def run_fix(self, reply):
        def ollama(request):
            line = json.loads(request.content)["messages"][-1]["content"]
            return httpx.Response(200, json={"message": {"content": reply(line)}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(ollama)) as client:
            return await remove_foreign(client, "m", ANSWER, stray_lines(ANSWER, ASK))

    async def test_uses_the_rewritten_line(self):
        fixed = await self.run_fix(lambda line: line.replace("后被", " 뒤").replace("额外", " 따로"))
        self.assertEqual(fixed, ANSWER.replace("后被", " 뒤").replace("额外", " 따로"))

    async def test_erases_when_rewrite_is_unusable(self):
        fixed = await self.run_fix(lambda line: line)          # 고치지 않고 그대로 돌려줌
        self.assertEqual(fixed, ANSWER.replace("后被", "").replace("额外", ""))


if __name__ == "__main__":
    unittest.main()
