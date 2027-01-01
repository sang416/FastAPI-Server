"""화면의 외부 라이브러리(static/vendor/)와 보안 정책. 다른 사이트의 스크립트가 다시 들어오면 실패한다."""

import re
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import agent_main
from chatbot import auth, vendor
from chatbot.history import SHARE_POLICY

STATIC = agent_main.STATIC_DIR


def rule(policy: str, name: str) -> str:
    return next(part for part in policy.split("; ") if part.startswith(name + " "))


class ScriptSourceTest(unittest.TestCase):
    def test_pages_run_only_our_scripts(self):
        for page in STATIC.rglob("*.html"):
            if vendor.VENDOR_DIR in page.parents:
                continue
            text = page.read_text(encoding="utf-8")
            for tag in re.findall(r"<script\b[^>]*>", text):
                self.assertRegex(tag, r'src="/static/|type="application/json"', page.name)
            self.assertNotRegex(text, r'<[^>]+\son\w+="', page.name)           # 속성에 쓴 스크립트는 정책이 막아 동작하지 않는다

    def test_scripts_call_no_other_site(self):
        for file in (STATIC / "js").glob("*.js"):
            self.assertNotIn("cdn.", file.read_text(encoding="utf-8"), file.name)

    def test_policies_allow_only_our_scripts(self):
        for policy in (agent_main.CHAT_POLICY, SHARE_POLICY):
            self.assertEqual(rule(policy, "script-src"), "script-src 'self'")
            self.assertEqual(rule(policy, "default-src"), "default-src 'none'")
            self.assertEqual(rule(policy, "frame-ancestors"), "frame-ancestors 'none'")

    def test_chat_page_sends_policy(self):
        with patch.multiple(auth, GOOGLE_ON=False, APP_PASSWORD=""):
            r = TestClient(agent_main.app).get("/")
        self.assertIn('id="form"', r.text)
        self.assertEqual(r.headers["content-security-policy"], agent_main.CHAT_POLICY)


class VendorFilesTest(unittest.TestCase):
    def test_folder_matches_package_list(self):
        rows = [line.split("  ") for line in (vendor.VENDOR_DIR / "packages.txt").read_text(encoding="utf-8").splitlines()[1:]]
        self.assertEqual({spec: integrity for spec, _, integrity in rows}, vendor.PACKAGES)
        for spec in vendor.PACKAGES:
            self.assertTrue([f for f in (vendor.VENDOR_DIR / spec).iterdir() if f.name.lower().startswith("licen")], spec)

    def test_every_used_file_exists(self):
        """화면이 부르는 파일과, 그 파일이 또 부르는 파일이 모두 있어야 한다."""
        used = []
        for page in ("index.html", "public/share.html"):
            used += re.findall(r'"/static/vendor/([^"?]+)', (STATIC / page).read_text(encoding="utf-8"))
        script = (STATIC / "js/local.js").read_text(encoding="utf-8")
        langs = re.findall(r'\w+: "(\w+)"', re.search(r"CODE_LANGS = \{(.+?)\}", script)[1])
        for path in re.findall(r"import\(`\$\{SHIKI\}/([^`]+)`\)", script):
            used += ["@shikijs/" + path.replace("${name}", lang) for lang in langs] if "${name}" in path else ["@shikijs/" + path]
        self.assertEqual(len(used), 8 + 3 + len(langs))
        for path in used:
            self.assertTrue((vendor.VENDOR_DIR / path).is_file(), path)
        for file in vendor.VENDOR_DIR.rglob("*"):
            if file.suffix in (".js", ".mjs") and not file.name.endswith(".min.js"):
                for _, _, target in vendor.IMPORT.findall(file.read_text(encoding="utf-8")):
                    self.assertTrue(target.startswith("."), f"{file}: {target}")
                    self.assertTrue((file.parent / target).is_file(), f"{file}: {target}")

    def test_open_without_login_but_nothing_else(self):
        with patch.multiple(auth, GOOGLE_ON=True, APP_PASSWORD="pw"):
            client = TestClient(agent_main.app)
            r = client.get("/static/vendor/@shikijs/core@4.8.3/dist/index.mjs")
            self.assertEqual(r.status_code, 200)
            self.assertIn("javascript", r.headers["content-type"])              # 아니면 브라우저가 모듈로 실행하지 않는다
            for outside in ("../js/app.js", "../index.html", "../../config.json"):
                self.assertEqual(client.get("/static/vendor/" + outside.replace("..", "%2e%2e")).status_code, 404, outside)
            self.assertEqual(client.get("/static/js/app.js").status_code, 401)


if __name__ == "__main__":
    unittest.main()
