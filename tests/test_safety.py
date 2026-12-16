"""경로 안전장치 · 로그인."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from chatbot import auth
from mcp_servers.common import ToolError, safe_path


class SafePath(unittest.TestCase):
    def test_only_files_directly_in_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            self.assertEqual(safe_path("a.md", folder, [".md"]), folder / "a.md")
            for bad in ("../a.md", "sub/a.md", "/etc/a.md", "a.sh"):
                with self.subTest(bad), self.assertRaises(ToolError):
                    safe_path(bad, folder, [".md"])


class Login(unittest.TestCase):
    def setUp(self):
        for name, value in {"APP_PASSWORD": "pw", "AUTH_TOKEN": "token", "login_fails": {}}.items():
            p = patch.object(auth, name, value)
            p.start()
            self.addCleanup(p.stop)
        app = FastAPI()
        app.middleware("http")(auth.require_login)
        app.include_router(auth.router)
        app.get("/api/x")(lambda: "ok")
        self.client = TestClient(app, follow_redirects=False)

    def test_password_opens_the_api(self):
        self.assertEqual(self.client.get("/api/x").status_code, 401)
        self.assertEqual(self.client.post("/login", data={"password": "pw"}).status_code, 303)
        self.assertEqual(self.client.get("/api/x").status_code, 200)

    def test_too_many_failures_are_blocked(self):
        for _ in range(auth.LOGIN_MAX_FAILS):
            self.assertEqual(self.client.post("/login", data={"password": "x"}).status_code, 401)
        self.assertEqual(self.client.post("/login", data={"password": "pw"}).status_code, 429)
