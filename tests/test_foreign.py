"""chatbot/foreign.py : 한국어 답에 섞인 중국어를 찾아 고치는지."""

import json
import unittest

import httpx

from chatbot.foreign import _put, fix_words, remove_foreign, stray_lines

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

    async def run_fix(self, reply, words=None):
        """가짜 모델로 답을 고친다.

        Args:
            reply: 줄을 다시 써 달라는 요청의 답.
            words: 낱말만 물었을 때의 답 {중국어: 한국어}.
        """
        def ollama(request):
            body = json.loads(request.content)
            if "format" in body:
                text = json.dumps({"fixes": [{"word": w, "korean": k} for w, k in (words or {}).items()]})
            else:
                text = reply(body["messages"][-1]["content"])
            return httpx.Response(200, json={"message": {"content": text}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(ollama)) as client:
            return await remove_foreign(client, "m", ANSWER, stray_lines(ANSWER, ASK))

    async def test_uses_the_rewritten_line(self):
        fixed = await self.run_fix(lambda line: line.replace("后被", " 뒤").replace("额外", " 따로"))
        self.assertEqual(fixed, ANSWER.replace("后被", " 뒤").replace("额外", " 따로"))

    async def test_replaces_words_when_rewrite_is_unusable(self):
        fixed = await self.run_fix(lambda line: line, {"后被": "뒤에", "额外": "따로"})      # 고치지 않고 그대로 돌려줌
        self.assertEqual(fixed, ANSWER.replace("后被", " 뒤에").replace("额外", " 따로"))

    async def test_erases_only_what_cannot_be_replaced(self):
        fixed = await self.run_fix(lambda line: line, {"后被": "뒤에", "额外": "这样"})
        self.assertEqual(fixed, ANSWER.replace("后被", " 뒤에").replace("额外", ""))

    async def test_words_in_a_picture_are_replaced_whole(self):
        fixes = {"fixes": [{"word": "form", "korean": "양식"}, {"word": "phục", "korean": "종속"}]}
        reply = httpx.Response(200, json={"message": {"content": json.dumps(fixes)}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: reply)) as client:
            fixed = await fix_words(client, "m", {
                "title": "신청 form 작성", "a": "3년 phục종속", "b": "platform 설명 https://a.com/x?form 와 a.com/form", "c": "form only", "type": "form 표"})
        self.assertEqual(fixed, {"title": "신청 양식 작성", "a": "3년 종속", "b": "platform 설명 https://a.com/x?form 와 a.com/form",
                                 "c": "form only", "type": "form 표"})

    def test_spacing_and_particles_follow_the_new_word(self):
        for line, run, korean, expected in (
                ("세상에正式发布했습니다", "正式发布", "정식으로 발표", "세상에 정식으로 발표했습니다"),
                ("检测结果이 양성", "检测结果", "검사 결과", "검사 결과가 양성"),
                ("백성의不便을 없애고", "不便", "불편", "백성의 불편을 없애고"),
                ("이것이著名的한 오류", "著名的", "유명한", "이것이 유명한 오류"),
                ("사徒 중 한 사람", "徒", "도", "사도 중 한 사람"),
                ("方式으로", "方式", "길", "길로"),
                ("原因이라서", "原因", "까닭", "까닭이라서"),
                ("郭再祐·權律 등", "郭再祐", "곽재우", "곽재우·權律 등"),
                ("分裂와 分裂를", "分裂", "분열", "분열과 분열을")):
            with self.subTest(line):
                self.assertEqual(_put(line, run, korean), expected)


if __name__ == "__main__":
    unittest.main()
