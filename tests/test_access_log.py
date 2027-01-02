import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import agent_main
from chatbot import access_log, auth


class AccessLogTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "logs" / "access.log"
        patcher = patch.object(access_log, "LOG_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch("sys.stdout"):
            access_log.open_log()
        access_log.logger.removeHandler(access_log.logger.handlers[0])     # 터미널 출력은 끈다
        self.addCleanup(access_log.close_log)
        self.client = TestClient(agent_main.app, follow_redirects=False)

    def lines(self):
        return self.file.read_text(encoding="utf-8").splitlines()

    def test_tunnel_request(self):
        city = "São Paulo".encode()                      # Cloudflare 는 UTF-8 바이트를 그대로 보낸다
        with patch.object(auth, "GOOGLE_ON", True):
            self.client.get("/privacy?code=secret", headers={
                "cf-connecting-ip": "203.0.113.7", "cf-ipcountry": "BR", "cf-ipcity": city,
                "cf-region": "A|B", "user-agent": "my-browser"})
        (line,) = self.lines()
        self.assertIn("| 접속 | 203.0.113.7 | BR A B São Paulo | - | GET /privacy → 200", line)
        self.assertNotIn("secret", line)
        self.assertNotIn("my-browser", line)
        self.assertEqual(line.count("|"), 5)

    def test_login_and_blocked_request(self):
        with patch.object(auth, "APP_PASSWORD", "pw"), patch.object(auth, "GOOGLE_ON", False):
            self.client.get("/api/config")
            self.client.post("/login", data={"password": "pw"})
        blocked, login = self.lines()
        self.assertIn("| 접속 |", blocked)
        self.assertIn("GET /api/config → 401", blocked)
        self.assertIn("| 로그인 |", login)
        self.assertIn("| 소유자 | POST /login → 303", login)

    def test_static_files_only_when_failed_and_no_newlines(self):
        with patch.object(auth, "APP_PASSWORD", ""), patch.object(auth, "GOOGLE_ON", False):
            self.client.get("/static/style.css")
            self.client.get("/x%0Afake")
        (line,) = self.lines()
        self.assertIn("/x fake", line)

    def test_old_files_are_deleted_at_midnight(self):
        def dated(days):
            return f"access.log.{date.today() - timedelta(days=days)}"
        for name in (dated(366), dated(364), "access.log.1", f"{dated(500)}.gz", "room.csv", "alert.log"):
            self.file.with_name(name).touch()
        access_log.logger.handlers[0].rolloverAt = int(time.time())        # 자정이 된 것처럼
        self.client.get("/privacy")
        self.assertEqual({f.name for f in self.file.parent.iterdir()},     # 1년이 지난 접속 기록만 없어진다
                         {"access.log", dated(1), dated(364), "access.log.1", f"{dated(500)}.gz", "room.csv", "alert.log"})
