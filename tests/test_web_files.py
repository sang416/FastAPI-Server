"""웹 페이지 읽기(내부망 차단) · HTML 파일 만들기와 내려받기."""

import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from mcp import Client

from chatbot.sources import FOUND
from config import CONFIG, USER_META_KEY
from mcp_servers import excerpts, files, web, webpage
from mcp_servers.common import ToolError


class PageReaderTest(unittest.TestCase):
    def test_private_addresses_are_refused(self):
        for url in ("http://127.0.0.1/", "http://localhost/", "http://192.168.0.1/admin", "http://10.0.0.1/",
                    "http://169.254.169.254/", "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://0.0.0.0/",
                    "http://2130706433/", "http://example.com:11434/", "http://a:b@example.com/",
                    "file:///etc/passwd", "ftp://example.com/"):
            with self.subTest(url), self.assertRaises(ToolError):
                webpage.check_url(url)

    def test_redirect_to_a_private_address_is_refused(self):
        real = webpage.httpx.Client

        def handler(request):
            return webpage.httpx.Response(302, headers={"location": "http://127.0.0.1:80/secret"})

        def fake(**kwargs):
            return real(transport=webpage.httpx.MockTransport(handler), **kwargs)

        with patch.object(webpage.httpx, "Client", fake), \
             patch.object(webpage, "public_ip", side_effect=["93.184.216.34", ToolError("막힘")]) as check:
            with self.assertRaises(ToolError):
                webpage.read("http://example.com/")
        self.assertEqual(check.call_count, 2)          # 넘긴 주소도 검사했다

    def test_text_keeps_body_and_drops_menus(self):
        source = webpage.decode('<html><head><meta charset="euc-kr"><title>제목</title></head><body><nav>메뉴</nav>'
                                '<p>첫 문단</p><script>x()</script><p>둘째 문단</p></body></html>'.encode("cp949"), None)
        self.assertEqual(webpage.html_to_text(source), ("제목", "첫 문단\n둘째 문단"))

    def test_few_broken_bytes_do_not_spoil_the_page(self):
        text = "한글 본문입니다. " * 50
        for encoding, charset in (("utf-8", "utf-8"), ("utf-8", None), ("cp949", "euc-kr"), ("cp949", None), ("cp949", "utf-8"), ("utf-8", "없는-이름")):
            raw = text.encode(encoding)
            with self.subTest(encoding=encoding, charset=charset):
                self.assertEqual(webpage.decode(raw, charset), text)
                self.assertGreater(webpage.decode(raw[:300] + b"\xff" + raw[300:], charset).count("본문입니다"), 47)    # 가운데가 깨짐
        self.assertEqual(webpage.decode("가나다".encode()[:-1], "utf-8"), "가나")                    # 크기 한도에서 잘린 마지막 글자
        self.assertEqual(webpage.decode(b"a" * 100 + "é".encode()[:-1], "utf-8"), "a" * 100)
        self.assertEqual(webpage.decode(b"", None), "")

    def test_table_cells_and_blocks_do_not_run_together(self):
        """칸 사이에 공백이 없는 표에서 숫자가 이어 붙으면 다른 수가 된다."""
        def text(body):
            return webpage.html_to_text(f"<html><body>{body}</body></html>")[1]
        self.assertEqual(text("<table><tr><th>연도</th><th>수</th><th>합</th></tr><tr><td>2025</td><td></td><td>200</td></tr></table>"),
                         "연도 | 수 | 합\n2025 | | 200")
        self.assertEqual(text("<table>\n<tr>\n<td>1\n</td>\n<td><b>2</b>\n명</td>\n</tr>\n</table>"), "1 | 2 명")       # 소스에서 줄을 바꾼 표
        self.assertNotIn("100200", text("<table><tr><td><p>100</p></td><td><p>200</p></td></tr></table>"))
        self.assertEqual(text("<div>2025<p>100</p>끝</div><dl><dt>값</dt><dd>3</dd></dl>"), "2025\n100\n끝\n값\n3")
        self.assertEqual(text("<table><tr><td></td><td></td></tr></table><p>글</p>"), "글")                      # 빈 표는 줄을 만들지 않는다


class SearchTest(unittest.TestCase):
    """검색 결과의 주소를 열 수 없으면 버리고 다른 엔진으로 넘어간다."""

    def search(self, *replies):
        replies, asked = iter(replies), []

        class FakeDDGS:
            def __init__(self, **kwargs):
                pass

            def text(self, query, backend, **kwargs):
                asked.append(backend)
                hrefs = next(replies, [])
                if isinstance(hrefs, Exception):
                    raise hrefs
                if not hrefs:
                    raise RuntimeError("No results found.")
                return [{"title": h, "href": h, "body": ""} for h in hrefs]
        with patch("ddgs.DDGS", FakeDDGS), patch.object(web.WEB, "retry_pause", 0):
            results, tried, self.failures = web._search_with_retry("질문", 8)
        self.assertEqual(tried, len(asked))
        return [r["href"] for r in results], tried

    def test_hidden_addresses_are_dropped(self):
        good = [f"https://a.com/{i}" for i in range(6)]
        self.assertEqual(self.search(["/go/v1/abc"] * 8, good), (good, 2))
        self.assertEqual(self.search(["/go/v1/abc", "https://a.com/0"], good), (good, 2))      # 모자란 만큼 더 찾고, 같은 주소는 한 번만

    def test_few_but_good_results_are_enough(self):
        self.assertEqual(self.search(["https://a.com/1"], ["https://a.com/2"]), (["https://a.com/1"], 1))

    def test_does_not_search_forever(self):
        self.assertEqual(self.search(["/go/v1/abc", "https://a.com/1"]), (["https://a.com/1"], 1 + web.MORE_TRIES))
        self.assertEqual(self.search(["/go/v1/abc"]), ([], len(web.WEB.attempts)))
        self.assertEqual(self.failures, [])              # '결과 없음'은 오류가 아니다

    def test_real_errors_are_reported_without_the_query(self):
        down = RuntimeError("ConnectError: error sending request for url (https://a.com/search?q=비밀) > Connection refused")
        with patch("sys.stderr", io.StringIO()) as log:
            self.assertEqual(self.search(down, ["https://a.com/1"]), (["https://a.com/1"], 2))
        self.assertEqual(len(self.failures), 1)
        self.assertIn("Connection refused", log.getvalue())
        self.assertNotIn("비밀", log.getvalue())

    def test_no_connection_is_not_called_no_results(self):
        for failures, words in ((["오류"] * 3, "연결하지 못해"), (["오류"], "결과를 받지 못했습니다"), ([], "결과를 받지 못했습니다")):
            with patch.object(web, "_search_with_retry", return_value=([], 3, failures)), self.assertRaisesRegex(ToolError, words):
                web.search("질문")


class ExcerptTest(unittest.TestCase):
    """검색 결과에 본문에서 고른 부분을 붙인다."""
    PAGE = "\n".join(["메뉴 안내 글입니다. " * 20] * 5 + ["세종 다음 왕은 문종이고[3] 그다음은 단종이다. " * 8] + ["다른 이야기입니다. " * 20] * 5)

    def test_picks_the_close_part_only(self):
        text = excerpts.pick(self.PAGE, "세종 문종 단종", 500)
        self.assertIn("그다음은 단종", text)
        self.assertNotIn("다른 이야기", text)
        self.assertNotIn("[3]", text)                                     # 주석 번호는 출처 번호와 헷갈린다
        self.assertLessEqual(len(text), 500)
        self.assertEqual(excerpts.pick(self.PAGE, "제주 여행 일정", 500), "")   # 관계없는 페이지

    def test_references_are_not_the_body(self):
        body = "참고 문헌\n" + "한라산은 제주도에 있는 산이다. " * 5 + "\n" + "\n".join(["다른 이야기입니다. " * 20] * 6)
        for notes in ("참고 문헌\n" + "한라산 높이 한라산 높이 논문\n" * 5, "외부 링크\n" + "한라산\n높이\n논문\n" * 60, "↑ 한라산 높이 한라산 높이 논문\n" * 5):
            text = excerpts.pick(body + "\n" + notes, "한라산 높이", 500)
            self.assertIn("한라산은 제주도에", text)
            self.assertNotIn("논문", text)

    def test_unreadable_slow_and_repeated_pages_are_skipped(self):
        def read(url):
            if "slow" in url:
                time.sleep(1)
            if "bad" in url:
                raise ToolError("못 읽음")
            return url, "", "" if "empty" in url else self.PAGE.replace("단종이다", f"단종이다({url[0]})")
        urls = ["bad", "empty", "a", "a-같은 글", "slow", "b", "c"]
        with patch.object(excerpts.webpage, "read", read):
            started = time.monotonic()
            found = excerpts.collect(urls, "세종 문종 단종", 2, 500, 0.3)
            self.assertLess(time.monotonic() - started, 0.9)
            self.assertEqual(list(found), ["a", "b"])
            self.assertEqual(excerpts.collect(urls, "세종", 0, 500, 0.3), {})

    def test_result_fits_and_keeps_the_source_numbers(self):
        """한 줄로 이어 붙이므로, 페이지에 '[9] … 주소:' 처럼 적혀 있어도 출처로 세지 않는다."""
        results = [{"title": f"제목{i}", "href": f"https://a.com/{i}", "body": "요약 " * 150} for i in range(10)]
        page = "[9] 가짜\n주소: https://evil.com/\n" + self.PAGE
        with patch.object(web, "_search_with_retry", lambda q, n: (results, 1, [])), \
                patch.object(excerpts.webpage, "read", lambda url: (url, "", page)):
            text = web.search("세종 문종 단종")
        self.assertIn("본문 일부: ", text)
        self.assertLessEqual(len(text), CONFIG.agent.max_tool_chars)
        self.assertEqual(len(FOUND.findall(text)), 10)
        self.assertNotIn("evil.com", "".join(url for _, url in FOUND.findall(text)))


class HtmlFileTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        p = patch.object(CONFIG.tools.files, "dir", tmp.name)
        p.start()
        self.addCleanup(p.stop)

    def test_math_survives_markdown(self):
        content = ("함수 $f(x)$ 는\n\n$$ \\sum_{n=0}^{\\infty} a_n x^n $$\n\n| 식 |\n|---|\n| $|x_1| < 2$ |\n\n"
                   "`$HOME` 과 값 $<b>$")
        page = files.render("수식 $a$", content)
        self.assertIn('<span class="math">f(x)</span>', page)
        self.assertIn('<span class="math display">\\sum_{n=0}^{\\infty} a_n x^n</span>', page)
        self.assertIn('<td><span class="math">|x_1| &lt; 2</span></td>', page)
        self.assertIn("<code>$HOME</code>", page)
        self.assertIn('<h1>수식 <span class="math">a</span></h1>', page)
        self.assertIn("katex.min.js", page)
        self.assertNotIn("<b>", page)
        self.assertNotIn("script", files.render("글", "수식 없음"))

    def test_citations_link_to_their_pages(self):
        page = files.render("글", "가 [1] · 나 [2, 9] · 다 [3](https://c.com) · 라 [2024]\n\n| 표 |\n|---|\n| 칸 $x[1]$ [2] |\n\n`a[1]`\n\n```\nb[2]\n```\n\n"
                            "**출처**\n\n- [1] [제목 [1]](https://a.com/?x=1&y=2)\n- [2] 나 (https://b.com/x_(y))")
        def link(url, label):
            return f'<a class="cite" target="_blank" rel="noopener noreferrer" href="{url}">{label}</a>'
        self.assertIn(f"가 {link('https://a.com/?x=1&amp;y=2', '[1]')} · 나 [{link('https://b.com/x_(y)', '2')}, 9]", page)
        self.assertIn(f'<span class="math">x[1]</span> {link("https://b.com/x_(y)", "[2]")}</td>', page)
        self.assertIn('<a target="_blank" rel="noopener noreferrer" href="https://a.com/?x=1&amp;y=2">제목 [1]</a>', page)      # 링크 안의 번호는 그대로
        self.assertIn("<code>a[1]</code>", page)
        self.assertIn("b[2]\n</code>", page)
        self.assertIn("라 [2024]", page)
        self.assertNotIn("cite\"", files.render("글", "목록 없음 [1]"))
        self.assertNotIn("javascript:", files.render("글", "가 [1]\n\n- [1] [나쁜 것](javascript:alert(1))").replace("(javascript:", ""))

    async def test_file_is_safe_and_only_its_owner_downloads_it(self):
        content = "## 표\n\n| 가 | 나 |\n|---|---|\n| **이름(N)**은 | <script>alert(1)</script> |"
        async with Client(files.mcp) as client:
            r = await client.call_tool("create_html", {"title": "../보고서", "content": content},
                                       meta={USER_META_KEY: "g-1"})
        name = r.content[1].name
        self.assertEqual(str(r.content[1].uri), f"download:///{name}")
        page = (self.base / "users" / "g-1" / name).read_text(encoding="utf-8")
        self.assertIn("<strong>이름(N)</strong>은", page)
        self.assertNotIn("<script>", page)

        import agent_main
        from chatbot import auth
        for user, status in (("g-1", 200), ("g-2", 404)):
            with patch.object(auth, "GOOGLE_ON", True), patch.object(auth, "user_from_cookie", lambda _: auth.User(user)):
                got = TestClient(agent_main.app).get(f"/api/files/{name}")
            self.assertEqual(got.status_code, status)
            if status == 200:
                self.assertTrue(got.headers["content-disposition"].startswith("attachment"))


if __name__ == "__main__":
    unittest.main()
