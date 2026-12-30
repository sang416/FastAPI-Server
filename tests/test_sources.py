"""chatbot/sources.py : 웹 출처 번호를 이어 매기고 출처 목록을 붙이는지."""

import time
import unittest

from chatbot.sources import READ_PAGE, SEARCH, Sources, add_list, gather
from mcp_servers.web import _format_results


def found(*pages):
    return _format_results("질문", [{"title": t, "href": u, "body": "요약 [1] 글"} for t, u in pages])


class SourcesTest(unittest.TestCase):
    def setUp(self):
        self.sources = Sources()
        self.sources.renumber(SEARCH, found(("가", "https://a.com/1"), ("나", "https://b.com/x_(y)")))

    def test_numbers_continue_and_same_page_keeps_its_number(self):
        text = self.sources.renumber(SEARCH, found(("다", "https://c.com"), ("가 다시", "https://a.com/1/")))
        self.assertIn("[3] 다\n주소: https://c.com", text)
        self.assertIn("[1] 가 다시\n주소: https://a.com/1/", text)
        page = self.sources.renumber(READ_PAGE, "[웹 페이지] 라\n주소: https://d.com\n전체 3자 중 0~3자\n\n본문")
        self.assertIn("주소: https://d.com\n출처 번호: [4]\n전체", page)
        self.assertIn("[4] 처럼", page)
        self.assertEqual(self.sources.renumber("docs__read_document", found(("마", "https://e.com"))), found(("마", "https://e.com")))
        self.assertEqual(len(self.sources.pages), 4)

    def test_links_are_sent_once(self):
        self.assertEqual(self.sources.new_links(), {1: "https://a.com/1", 2: "https://b.com/x_(y)"})
        self.assertEqual(self.sources.new_links(), {})
        self.sources.renumber(SEARCH, found(("가", "https://a.com/1"), ("다", "https://c.com")))
        self.assertEqual(self.sources.new_links(), {3: "https://c.com"})

    def test_list_of_cited_pages_is_added(self):
        self.assertEqual(self.sources.missing_list("둘 [2, 1] · 없는 것 [9]"),
                         "\n\n**출처**\n\n- [1] [가](https://a.com/1)\n- [2] [나](https://b.com/x_(y))")
        for answer in ("번호 없음", "코드 `a[1]`\n```\nb[2]\n```", "[1](https://z.com)", "없는 번호 [7] [0]"):
            self.assertEqual(self.sources.missing_list(answer), "", answer)

    def test_visited_pages_when_nothing_is_cited(self):
        self.assertIn("- [2] [나]", self.sources.visited_list("답"))
        self.sources.renumber(READ_PAGE, "[웹 페이지] 가\n주소: https://a.com/1\n본문")
        self.assertEqual(self.sources.visited_list("답"), "\n\n**찾아본 페이지**\n\n- [1] [가](https://a.com/1)")
        self.assertEqual(self.sources.visited_list("답 https://a.com/1"), "")
        self.assertEqual(Sources().visited_list("답"), "")

    def test_list_written_by_the_model(self):
        self.assertEqual(self.sources.missing_list("글 [1]\n\n- [1] [가](https://a.com/1)"), "")
        self.assertEqual(self.sources.missing_list("글 [1][2]\n\n- [1] [가](https://a.com/1)"), "\n\n**출처**\n\n- [2] [나](https://b.com/x_(y))")
        self.assertEqual(self.sources.missing_list("새로 매김 [1][2]\n\n[1] 나 (https://b.com/x_(y))"), "")
        self.assertIn("[1] [가]", self.sources.missing_list("글 [1]\n\n출처\n[1] 가"))         # 주소 없이 제목만 쓴 목록

    def test_titles_do_not_break_the_link(self):
        self.sources.number("[단독] 값 $5 *최저*", "https://e.com")
        self.sources.number("짝이 [안 맞음", "https://f.com/a(b")
        self.sources.number("[속보] " + "가" * 200, "https://g.com")
        self.assertIn("가…](https://g.com)", self.sources.missing_list("[5]"))
        self.assertEqual(self.sources.missing_list("[3][4]").split("\n")[4:],
                         ["- [3] [[단독] 값 &#36;5 &#42;최저&#42;](https://e.com)", "- [4] [짝이 (안 맞음](https://f.com/a%28b)"])

    SOLDER = ("땜질 접합은 열사이클에서 피로 균열이 생긴다. [1]\n보이드는 전류 없이도 핵생성되어 자란다. [2]\n\n**출처**\n\n"
              "- [1] [열 피로](https://solder.org/1)\n- [2] [보이드](https://solder.org/2_(x))")
    COFFEE = "커피는 에티오피아에서 처음 마셨다고 전해진다. [1]\n\n**출처**\n\n- [1] [커피](https://coffee.org)"

    def test_file_made_from_an_earlier_answer(self):
        """앞 답변을 파일로 옮기면 번호만 온다 → 그 답변의 목록에서 주소를 찾는다."""
        copied = "# 보고서\n\n- 땜질 접합은 열사이클에서 피로 균열이 생긴다. [1]\n- **보이드**는 전류 없이도 핵생성되어 자란다. [2]"
        for answers in ([self.SOLDER], [self.SOLDER, self.COFFEE], [self.COFFEE, self.SOLDER]):       # 같은 번호가 있는 다른 답변과 섞지 않는다
            self.assertEqual(Sources().file_list(copied, answers),
                             "\n\n**출처**\n\n- [1] [열 피로](https://solder.org/1)\n- [2] [보이드](https://solder.org/2_(x))")
        self.assertEqual(Sources().file_list(copied, []), "")
        self.assertEqual(Sources().file_list(self.SOLDER, [self.SOLDER]), "")                       # 목록까지 옮겨 왔다

    def test_file_with_rewritten_or_mixed_answers(self):
        self.assertIn("coffee.org", Sources().file_list("원산지: 아프리카 [1]", [self.COFFEE]))           # 고쳐 썼지만 [1] 은 하나뿐
        self.assertEqual(Sources().file_list("짧은 요약 [1]", [self.SOLDER, self.COFFEE]), "")            # 어느 답변의 [1] 인지 모른다
        both = "땜질 접합은 열사이클에서 피로 균열이 생긴다. [1]\n\n커피는 에티오피아에서 처음 마셨다고 전해진다. [1]"
        self.assertEqual(Sources().file_list(both, [self.SOLDER, self.COFFEE]), "")                  # 한 번호가 두 페이지를 가리킨다

    def test_file_with_new_and_earlier_pages(self):
        new = "새로 찾은 사실이 여기 있다. [1]"
        old = "보이드는 전류 없이도 핵생성되어 자란다. [2]"
        self.assertEqual(self.sources.file_list(new, [self.SOLDER]), "\n\n**출처**\n\n- [1] [가](https://a.com/1)")
        text = self.sources.file_list(new + "\n" + old, [self.SOLDER])
        self.assertIn("- [1] [가](https://a.com/1)", text)
        self.assertIn("- [2] [보이드](https://solder.org/2_(x))", text)                              # 이번 [2] 가 아니라 옮겨 온 문장의 것
        self.assertNotIn("[2]", self.sources.file_list(new + "\n" + old + "\n전혀 다른 새 문장이다. [2]", [self.SOLDER]))

    def test_file_without_numbers(self):
        """모델이 번호를 모두 빼고 옮겨도 그 답변의 출처를 붙인다."""
        copied = "땜질 접합은 열사이클에서 피로 균열이 생긴다."
        self.assertIn("- [1] [열 피로](https://solder.org/1)", Sources().file_list(copied, [self.SOLDER, self.COFFEE]))
        self.assertNotIn("coffee", Sources().file_list(copied, [self.SOLDER, self.COFFEE]))
        self.assertEqual(Sources().file_list("전혀 상관없는 다른 이야기", [self.SOLDER]), "")
        self.assertIn("solder.org/2", Sources().file_list(copied + " [논문](https://solder.org/1)", [self.SOLDER]))      # 본문에 링크만 남긴 글
        self.assertEqual(Sources().file_list(copied + "\n\n## 출처\n\n- [논문](https://solder.org/1)", [self.SOLDER]), "")
        both = Sources().file_list(copied + " 커피는 에티오피아에서 처음 마셨다고 전해진다.", [self.SOLDER, self.COFFEE])
        self.assertIn("- [3] [커피](https://coffee.org)", both)                                          # 두 답변을 합친 글
        self.assertIn("찾아본 페이지", self.sources.file_list("이번에 새로 쓴 글", [self.SOLDER]))          # 이번에 찾아서 쓴 글

    def test_gather_whole_conversation(self):
        third = "코드 `a[1]` 과 모르는 번호 [1, 9] 다.\n\n**찾아본 페이지**\n\n- [1] [열 피로](https://solder.org/1)"
        texts, pages = gather([self.SOLDER, "출처 없는 답", self.COFFEE, third])
        self.assertEqual({n: url for n, (_, url) in pages.items()},
                         {1: "https://solder.org/1", 2: "https://solder.org/2_(x)", 3: "https://coffee.org"})      # 겹친 커피의 [1] → [3]
        self.assertEqual(texts[3], "코드 `a[1]` 과 모르는 번호 [1](9) 다.")
        self.assertIn("[3]", texts[2])
        self.assertFalse(any("https://" in t for t in texts))
        self.assertEqual(gather(["배열 [1]"]), (["배열 [1]"], {}))

    def test_add_list_always_adds_every_page(self):
        _, pages = gather([self.SOLDER, self.COFFEE])
        full = ["- [1] [열 피로](https://solder.org/1)", "- [2] [보이드](https://solder.org/2_(x))"]
        for content in ("번호를 뺀 글", "글 [2]\n\n## 출처\n\n- [2] [보이드](https://solder.org/2_(x))"):      # 모델이 쓴 목록은 바꾼다
            text = add_list(content, pages)
            self.assertEqual(text.count("출처"), 1)
            self.assertEqual([line for line in text.splitlines() if "solder.org" in line], full)
            self.assertIn("coffee.org", text)
        text = add_list("커피 [1]\n\n**출처**\n- [1] https://coffee.org\n\n끝", pages)                    # 모델이 번호를 새로 매겼다
        self.assertIn("\n- [열 피로](https://solder.org/1)", text)
        self.assertEqual(add_list("글", {}), "글")

    def test_long_strange_answer_is_quick(self):
        started = time.monotonic()
        for text in ("[1" + ",1" * 50000, "[1]" * 50000, " " * 100000, "- [1] " * 30000, "`" * 50000, "[1] http" * 20000):
            self.sources.missing_list(text)
            self.sources.file_list(text, [text + "\n- [1] [가](https://a.com/1)"])
            add_list(text, gather([text + "\n- [1] [가](https://a.com/1)"])[1])
        self.assertLess(time.monotonic() - started, 1)


if __name__ == "__main__":
    unittest.main()
