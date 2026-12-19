"""웹 페이지 읽기(내부망 차단) · HTML 파일 만들기와 내려받기."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from mcp import Client

from config import CONFIG, USER_META_KEY
from mcp_servers import files, webpage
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
