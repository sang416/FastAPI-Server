"""채점 프로그램(evals/) : 모델 없이 하는 검사와 점수 계산. 채점 모델은 부르지 않는다."""

import json
import re
import unittest
from unittest.mock import AsyncMock

from evals.ask import FILES, load_questions
from evals.checks import FORMS, contexts, foreign_letters, foreign_words, matches, unseen_links
from evals.judge import Judge, JudgeError, _quoted, average_precision
from evals.score import WEIGHTS, change, grade, speed, summary, verdict


def answer(text: str, **more) -> dict:
    return {"id": "q", "answer": text, "raw": text, "calls": [], "error": "", "seconds": 12.0, "first_sec": 2.0,
            "picture": None, "date": "12월 3일", "weekday": "목요일", **more}


class FakeJudge:
    """정해 둔 값만 돌려주는 채점 모델."""
    def __init__(self, points=True, wrong=False, broken=False):
        self.points, self.wrong, self.broken = points, wrong, broken

    async def has_points(self, question, text, points):
        return [self.points] * len(points)

    async def says_wrong(self, question, text, wrong):
        return [self.wrong] * len(wrong)

    async def faithfulness(self, question, text, sources):
        return 0.5

    async def relevancy(self, question, text):
        if self.broken:
            raise JudgeError("형식이 틀림")
        return 1.0

    async def precision(self, question, wanted, sources):
        return 1.0

    async def needless_words(self, text, words):
        return words

    async def broken_text(self, text):
        return []

    async def contradictions(self, text, truth):
        return ["50"] * self.wrong


class QuestionsTest(unittest.TestCase):
    def test_every_question_can_be_graded(self):
        questions = load_questions()
        self.assertEqual(len({q["id"] for q in questions}), len(questions))
        for q in questions:
            with self.subTest(q["id"]):
                self.assertTrue(q.get("points") or q.get("match"))
                self.assertLessEqual(set(q.get("forms", [])), set(FORMS))
                self.assertFalse(set(q) - {"id", "field", "core", "question", "points", "match", "wrong", "forms",
                                           "switches", "picture", "attach", "image", "grounded", "english", "truth", "history", "absent"})
                for pattern in q.get("match", []):
                    re.compile(pattern.replace("{date}", "").replace("{weekday}", ""))
                for name in [*q.get("attach", []), *([q["image"]] if q.get("image") else [])]:
                    self.assertTrue((FILES / name).exists())
                if q.get("picture"):
                    self.assertTrue(q.get("points"))

    def test_core_covers_every_field(self):
        self.assertEqual({q["field"] for q in load_questions(core=True)}, {q["field"] for q in load_questions()})


class ChecksTest(unittest.TestCase):
    def test_match_uses_the_day_of_the_question(self):
        q = {"question": "오늘은?", "match": ["{date}", "{weekday}"]}
        self.assertEqual(matches(q, answer("오늘은 **12월 3일** 목요일입니다.")), [True, True])
        self.assertEqual(matches(q, answer("오늘은 12월 4일 금요일입니다.")), [False, False])

    def test_foreign_letters(self):
        q = {"question": "설명해 줘"}
        self.assertEqual(foreign_letters(q, answer(""), "이 방법은 额外 비용이 듭니다."), ["额外"])
        self.assertEqual(foreign_letters(q, answer(""), "이 방법은 очень 좋습니다."), ["очень"])
        self.assertEqual(foreign_letters(q, answer(""), "방한(防寒) 용품과 $\\pi$ 입니다."), [])
        self.assertEqual(foreign_letters({"question": "한자로 써 줘"}, answer(""), "莫逆之友"), [])

    def test_foreign_words_are_only_candidates_in_korean_sentences(self):
        q = {"question": "설명해 줘"}
        text = "이 방법은 **really** 좋습니다. 이LAND 와 DNA, `await` 를 씁니다 (event loop).\nThis line is English only.\nhttps://a.com/some/page\nFresh 회와 aufstieg, app.py"
        self.assertEqual(foreign_words(q, text), ["really", "LAND", "Fresh", "aufstieg"])

    def test_unseen_links(self):
        q = {"question": "https://a.com/x 를 읽어 줘"}
        calls = [{"name": "web__search", "error": False, "args": {}, "text": "[1] 가\n주소: https://b.com/y"}]
        text = "[가](https://b.com/y) [나](https://c.com/z) https://a.com/x [다](/go/v1/abc)"
        self.assertEqual(unseen_links(q, answer(text, calls=calls)), ["https://c.com/z", "/go/v1/abc"])

    def test_forms(self):
        self.assertTrue(FORMS["table"]("| 가 | 나 |\n|---|---|\n| 1 | 2 |"))
        self.assertFalse(FORMS["table"]("가 | 나"))
        self.assertTrue(FORMS["formula"]("넓이는 $a^2$ 입니다"))
        self.assertTrue(FORMS["list"]("1. 가\n2. 나\n3. 다"))
        self.assertFalse(FORMS["short"]("가" * 500))

    def test_contexts_are_split_per_result(self):
        calls = [{"name": "web__search", "error": False, "text": "머리말\n[1] 가\n주소: a\n[2] 나\n주소: b"},
                 {"name": "bible__search", "error": False, "text": "성경 검색\n누가복음 6:35  원수를\n마태복음 5:44  나는"},
                 {"name": "docs__read_document", "error": False, "text": "문서 전체"},
                 {"name": "web__read_page", "error": True, "text": "오류"}]
        self.assertEqual(contexts(answer("", calls=calls)), ["[1] 가\n주소: a", "[2] 나\n주소: b", "누가복음 6:35  원수를", "마태복음 5:44  나는", "문서 전체"])


class ScoreTest(unittest.IsolatedAsyncioTestCase):
    def test_average_precision_prefers_useful_results_first(self):
        self.assertEqual(average_precision([True, True, False]), 1.0)
        self.assertAlmostEqual(average_precision([False, True]), 0.5)
        self.assertEqual(average_precision([False, False]), 0.0)

    def test_speed(self):
        self.assertEqual(speed(1, (2, 30)), 1.0)
        self.assertEqual(speed(60, (2, 30)), 0.0)
        self.assertEqual(speed(None, (2, 30)), 0.0)
        self.assertGreater(speed(5, (2, 30)), speed(10, (2, 30)))

    async def test_wrong_statements_lower_the_score(self):
        q = {"id": "q", "field": "수학", "question": "속력은?", "points": ["48"], "match": ["48"], "wrong": ["50"]}
        self.assertEqual((await grade(FakeJudge(), q, answer("시속 48km")))["정답"], 1.0)
        self.assertAlmostEqual((await grade(FakeJudge(wrong=True), q, answer("시속 48km")))["정답"], 2 / 3)
        self.assertAlmostEqual((await grade(FakeJudge(wrong=True), q | {"truth": "48"}, answer("시속 48km")))["정답"], 1 / 2)

    async def test_source_without_looking_is_unfaithful(self):
        q = {"id": "q", "field": "수학", "question": "속력은?", "points": ["48"]}
        self.assertIsNone((await grade(FakeJudge(), q, answer("시속 48km")))["충실도"])
        self.assertEqual((await grade(FakeJudge(), q, answer("시속 48km. 출처: https://a.com/b")))["충실도"], 0.0)

    def test_quotes_must_be_in_the_answer(self):
        self.assertEqual(_quoted(["백성의을", "없는 말", "의"], "**백성의을** 없애고"), ["백성의을"])

    async def test_no_answer_is_zero_but_judge_failure_is_not(self):
        q = {"id": "q", "field": "수학", "question": "속력은?", "points": ["48"]}
        failed = await grade(FakeJudge(), q, answer("", error="시간 초과"))
        self.assertEqual((failed["정답"], failed["속도"]), (0.0, 0.0))
        unjudged = await grade(FakeJudge(broken=True), q, answer("시속 48km"))
        self.assertIsNone(unjudged["관련성"])
        self.assertEqual(len(unjudged["failed"]), 1)

    async def test_missing_picture_loses_points(self):
        q = {"id": "q", "field": "그림", "question": "/info 물", "points": ["증발"], "picture": True}
        without = await grade(FakeJudge(), q, answer("물이 증발합니다"))
        drawn = await grade(FakeJudge(), q, answer("물이 증발합니다", picture={"title": "물", "sections": []}))
        self.assertEqual((without["그림 나옴"], without["글 설명"], drawn["그림 나옴"]), (0.0, 1.0, 1.0))
        self.assertGreater(summary([drawn])["total"], summary([without])["total"])

    async def test_summary_is_between_0_and_100(self):
        self.assertEqual(sum(WEIGHTS.values()), 100)
        q = {"id": "q", "field": "수학", "question": "속력은?", "points": ["48"], "forms": ["short"]}
        good, bad = await grade(FakeJudge(), q, answer("시속 48km")), await grade(FakeJudge(points=False), q, answer("모름"))
        self.assertLess(summary([bad])["total"], summary([good])["total"])
        self.assertLessEqual(summary([good])["total"], 100)
        json.dumps(good)

    def test_change_needs_a_clear_difference(self):
        before = [{"id": str(i), "v": 0.5} for i in range(20)]
        better = [{"id": str(i), "v": 0.7} for i in range(20)]
        mixed = [{"id": str(i), "v": 0.5 + (0.3 if i % 2 else -0.3)} for i in range(20)]

        def value(r):
            return r["v"]

        self.assertEqual(verdict(change(before, better, value)), "나아짐")
        self.assertEqual(verdict(change(better, before, value)), "나빠짐")
        self.assertEqual(verdict(change(before, mixed, value)), "차이가 분명하지 않음")
        self.assertEqual(verdict(change(before, [], value)), "비교할 수 없음")


class JudgeNumbersTest(unittest.IsolatedAsyncioTestCase):
    async def test_every_number_must_be_answered(self):
        for numbers, whole in (([1, 2], True), ([2, 1, 3], True), ([1], False), ([1, 3], False), ([], False)):
            judge = Judge(None, "m")
            judge._ask = AsyncMock(return_value={"results": [{"n": n, "why": "", "yes": n == 1} for n in numbers]})
            with self.subTest(numbers):
                if whole:
                    self.assertEqual(await judge.has_points("질문", "답", ["가", "나"]), [True, False])
                else:
                    with self.assertRaises(JudgeError):
                        await judge.has_points("질문", "답", ["가", "나"])


if __name__ == "__main__":
    unittest.main()
