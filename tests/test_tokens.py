"""chatbot/tokens.py : 긴 대화 · 긴 도구 결과를 컨텍스트 안에 맞추는지."""

import copy
import unittest

from chatbot.tokens import fit_messages, message_tokens
from config import CONFIG


def user(text):
    return {"role": "user", "content": text}


def tool_step(text):
    """도구 요청 하나와 그 결과."""
    return [{"role": "assistant", "content": "", "thinking": "생각", "tool_calls": [{"function": {"name": "t"}}]},
            {"role": "tool", "tool_name": "t", "content": text}]


def total(messages):
    return sum(message_tokens(m) for m in messages)


class FitMessages(unittest.TestCase):
    def test_short_conversation_is_unchanged(self):
        talk = [user("안녕"), {"role": "assistant", "content": "네"}, user("질문")]
        self.assertEqual(fit_messages(talk, 2, 10_000), (talk, 0))

    def test_old_messages_are_dropped_from_the_front(self):
        big = "가" * (CONFIG.ollama.max_history_tokens // 2)
        talk = [user(big), {"role": "assistant", "content": big}, user("중간"), {"role": "assistant", "content": "답"}, user("질문")]
        messages, dropped = fit_messages(talk, 4, 100_000)
        self.assertEqual(dropped, 2)                     # assistant 로 시작하지 않는다
        self.assertEqual(messages[0], user("중간"))

    def test_old_tool_results_shrink_first(self):
        turn = [user("질문"), *tool_step("가" * 6000), *tool_step("나" * 6000), *tool_step("다" * 6000)]
        before = copy.deepcopy(turn)
        messages, _ = fit_messages(turn, 0, 13_500)
        self.assertLessEqual(total(messages), 13_500)
        self.assertLess(len(messages[2]["content"]), 700)      # 가장 오래된 결과만 줄고
        self.assertEqual(messages[4]["content"], "나" * 6000)  # 나머지는 그대로
        self.assertEqual(messages[6]["content"], "다" * 6000)
        self.assertEqual(turn, before)                         # 원본은 고치지 않는다

    def test_results_of_one_step_also_fit(self):
        request, result = tool_step("가" * 8000)
        messages, _ = fit_messages([user("질문"), request, result, result, result], 0, 10_000)
        self.assertLessEqual(total(messages), 10_000)

    def test_huge_question_does_not_loop_forever(self):
        messages, _ = fit_messages([user("가" * 9000), *tool_step("나" * 3000)], 0, 1000)
        self.assertEqual(len(messages), 3)
