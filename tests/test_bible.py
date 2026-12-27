"""mcp_servers/bible_text.py · bible.py : 장절 읽기 · 검색 낱말 · 순위 합치기 (DB · Ollama 없이)."""

import unittest

from chatbot.agent import prefixed_question
from mcp_servers.bible import fuse, keywords
from mcp_servers.common import like
from mcp_servers.bible_text import BOOKS, find_refs, parse_ref


class RefTest(unittest.TestCase):
    def test_reference_forms(self):
        cases = {
            "요 3:16": "요한복음 3:16",
            "요한복음 3장 16절": "요한복음 3:16",
            "롬 8:28~30": "로마서 8:28-30",
            "창 1:1-2:3": "창세기 1:1-2:3",
            "시편 23편": "시편 23편",
            "창세기 1-3장": "창세기 1-3장",
            "요일 4:8": "요한일서 4:8",
            "요한1서 4장": "요한일서 4장",
            "애가 3:22": "예레미야애가 3:22",
            "계 22:21": "요한계시록 22:21",
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(str(parse_ref(text)), want)

    def test_reference_inside_sentence(self):
        self.assertEqual([str(r) for r, _ in find_refs("삼상 17장에서 다윗이 이긴 이야기")], ["사무엘상 17장"])
        self.assertIsNone(parse_ref("삼상 17장에서 다윗"))                 # 글 전체가 장절은 아님

    def test_not_a_reference(self):
        for text in ("필요 3개", "요 3", "사랑에 대한 구절", "아 1개만"):
            with self.subTest(text=text):
                self.assertEqual(find_refs(text), [])

    def test_full_names_only(self):
        def refs(text):
            return [str(r) for r, _ in find_refs(text, full_names_only=True)]
        self.assertEqual(refs("요한복음 3:16 풀이"), ["요한복음 3:16"])
        self.assertEqual(refs("요한1서 4장 8절"), ["요한일서 4:8"])
        for text in ("요 3:16", "약 3:30 에 끝남", "전 3장 요약", "평가 대상 3장", "시편 23"):
            with self.subTest(text=text):
                self.assertEqual(refs(text), [])

    def test_all_books_have_numbers(self):
        self.assertEqual(len(BOOKS), 66)
        self.assertEqual(str(parse_ref("요한계시록 1:1")), "요한계시록 1:1")


class SearchHelpersTest(unittest.TestCase):
    def test_keywords_drop_particles_and_filler(self):
        self.assertEqual(keywords("다윗이 골리앗을 이긴 성경 구절 알려줘"), ["다윗", "골리앗", "이긴"])

    def test_like_escapes_wildcards(self):
        self.assertEqual(like("50%_a"), "%50\\%\\_a%")

    def test_fuse_puts_verses_found_both_ways_first(self):
        a, b, c = ({"book": 1, "chapter": 1, "verse": v} for v in (1, 2, 3))
        self.assertEqual(fuse([a, b], [b, c]), [b, a, c])

    def test_prefix(self):
        self.assertEqual(prefixed_question("/bible 원수를 사랑하라", "/bible"), "원수를 사랑하라")
        self.assertEqual(prefixed_question("  /Bible\n시편 23편\n\n[첨부 문서]\n- a.pdf", "/bible"), "시편 23편")
        self.assertEqual(prefixed_question("/bible", "/bible"), "")
        self.assertIsNone(prefixed_question("/bibles", "/bible"))
        self.assertIsNone(prefixed_question("성경 /bible", "/bible"))
