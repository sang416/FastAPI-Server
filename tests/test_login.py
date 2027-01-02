"""로그인 : 비밀번호 · Google (가짜 Google 서버로 끝까지)."""

import base64
import json
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from chatbot import auth, google_login, public_pages

TUNNEL = {"cf-connecting-ip": "1.2.3.4", "x-forwarded-proto": "https"}


class LoginTest(unittest.TestCase):
    settings = {"APP_PASSWORD": "pw", "GOOGLE_ON": False}

    def setUp(self):
        for name, value in {"GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "secret", "OWNER_EMAIL": "me@x.com",
                            "ALLOWED_EMAILS": set(), "login_fails": {}, **self.settings}.items():
            p = patch.object(auth, name, value)
            p.start()
            self.addCleanup(p.stop)
        app = FastAPI()
        app.middleware("http")(auth.require_login)
        app.include_router(auth.router)
        app.include_router(google_login.router)
        app.include_router(public_pages.router)

        @app.get("/api/me")
        async def me(user: auth.User = Depends(auth.current_user)):
            return user.id
        self.app = app
        self.client = self.new_client()

    def new_client(self):
        return TestClient(self.app, base_url="https://chat.test", follow_redirects=False)


class Password(LoginTest):
    def test_password_logs_in_as_owner(self):
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        self.assertEqual(self.client.post("/login", data={"password": "pw"}).status_code, 303)
        self.assertEqual(self.client.get("/api/me").json(), "owner")
        self.client.get("/logout")
        self.assertEqual(self.client.get("/api/me").status_code, 401)

    def test_image_cannot_log_out(self):
        self.client.post("/login", data={"password": "pw"})
        self.assertEqual(self.client.get("/logout", headers={"sec-fetch-mode": "no-cors"}).status_code, 403)     # 그림
        self.assertEqual(self.client.get("/api/me").json(), "owner")
        self.assertEqual(self.client.get("/logout", headers={"sec-fetch-mode": "navigate"}).status_code, 303)    # 링크
        self.assertEqual(self.client.get("/api/me").status_code, 401)

    def test_too_many_failures_are_blocked(self):
        for _ in range(auth.LOGIN_MAX_FAILS):
            self.assertEqual(self.client.post("/login", data={"password": "x"}).status_code, 401)
        self.assertEqual(self.client.post("/login", data={"password": "pw"}).status_code, 429)

    def test_forged_cookies_are_refused(self):
        data = {"by": "google", "sub": "1", "email": "a@x.com", "name": ""}
        good = auth.sign({**data, "purpose": "login"}, 60)
        forged = base64.urlsafe_b64encode(json.dumps({**data, "sub": "2", "exp": 9e12}).encode()).decode()
        for bad in ("", "x", "한글.한글", forged + "." + good.split(".")[1],
                    auth.sign({**data, "purpose": "login"}, -1), auth.sign({**data, "purpose": "google"}, 60)):
            with self.subTest(bad[:20]):
                r = self.client.get("/api/me", headers={"cookie": f"{auth.AUTH_COOKIE}={bad}".encode()})
                self.assertEqual(r.status_code, 401)

    def test_legal_pages_open_without_login(self):
        for path, title in (("/privacy", "개인정보처리방침"), ("/terms", "서비스 약관")):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200)
            self.assertIn(f"<h1>{title}</h1>", r.text)
            self.assertNotIn("__", r.text)                    # 채우지 않은 자리표시자가 없다
            self.assertIn(f'href="{path}"', self.client.get("/login").text)
        login = self.client.get("/login").text
        self.assertIn('href="/">홈페이지로 가기', login)
        self.assertNotIn("__", login)

    def test_home_explains_the_app_without_login(self):
        import agent_main
        home = TestClient(agent_main.app, base_url="https://chat.test", follow_redirects=False)   # lifespan 은 돌리지 않는다
        r = home.get("/")
        self.assertEqual(r.status_code, 200)
        for text in ("<title>홈 챗봇</title>", "/logo.png", 'href="/privacy"', 'href="/terms"', "홈 챗봇은 무엇을 하나요?", "google-site-verification", 'href="/login"'):
            self.assertIn(text, r.text)
        self.assertNotIn("__", r.text)
        self.assertEqual(home.get("/logo.png").headers["content-type"], "image/png")
        robots = home.get("/robots.txt")
        self.assertEqual((robots.status_code, robots.text), (200, "User-agent: *\nDisallow: /api/\nDisallow: /auth/\n"))
        self.assertEqual(home.get("/static/index.html").status_code, 401)
        home.post("/login", data={"password": "pw"})
        chat = home.get("/").text                              # 로그인하면 채팅 화면
        for text in ('id="form"', "<title>홈 챗봇</title>", 'alt="">홈 챗봇</h1>', "/static/public/theme.css"):
            self.assertIn(text, chat)
        self.assertNotIn("__", chat)
        self.assertEqual(home.get("/static/public/theme.css").status_code, 200)


class Google(LoginTest):
    settings = {"APP_PASSWORD": "pw", "GOOGLE_ON": True}

    def google_login(self, client, tamper_state=False, status=200, **claims):
        """로그인을 시작하고, 가짜 Google 이 돌려준 것처럼 callback 을 부른다."""
        r = client.get("/auth/google/login", headers=TUNNEL)
        sent = {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}
        self.assertEqual(sent["redirect_uri"], "https://chat.test/auth/google/callback")
        body = {"iss": "https://accounts.google.com", "aud": "cid", "exp": time.time() + 60, "nonce": sent["nonce"],
                "sub": "1", "email": "a@x.com", "email_verified": True, "name": "가", **claims}
        token = "h." + base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=") + ".s"
        answer = {"id_token": token} if status == 200 else {"error": "invalid_grant"}
        real = httpx.AsyncClient
        transport = httpx.MockTransport(lambda _: httpx.Response(status, json=answer))
        with patch.object(google_login.httpx, "AsyncClient", lambda **_: real(transport=transport)):
            state = "x" if tamper_state else sent["state"]
            return client.get("/auth/google/callback", params={"code": "c", "state": state}, headers=TUNNEL)

    def test_each_account_is_a_different_user(self):
        a, b, owner = self.new_client(), self.new_client(), self.new_client()
        r = self.google_login(a)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/"))
        self.assertIn("HttpOnly", r.headers["set-cookie"])
        self.assertIn("Secure", r.headers["set-cookie"])
        self.google_login(b, sub="2", email="b@x.com")
        self.google_login(owner, sub="3", email="ME@x.com")
        self.assertEqual([c.get("/api/me").json() for c in (a, b, owner)], ["g-1", "g-2", "owner"])

    def test_owner_paths_are_only_for_the_owner(self):
        import agent_main
        self.app = agent_main.app                             # 실제 앱 (lifespan 은 돌리지 않는다)
        guest, owner, nobody = self.new_client(), self.new_client(), self.new_client()
        self.google_login(guest)
        self.google_login(owner, sub="3", email="me@x.com")
        with (patch.object(agent_main.thermal, "read", lambda: {"available": False}),
              patch("chatbot.room.read_env", lambda _: "")):
            for path in auth.OWNER_PATHS:
                with self.subTest(path):
                    self.assertEqual(nobody.get(path).status_code, 401)
                    self.assertEqual(guest.get(path).status_code, 403)
                    self.assertNotEqual(guest.get(path + "/").status_code, 200)
                    self.assertIn(owner.get(path).status_code, (200, 503))      # 503 : Ollama 가 꺼진 컴퓨터의 health
        for path in ("/docs", "/redoc", "/openapi.json"):     # FastAPI 의 원래 문서 주소는 없다
            self.assertEqual(owner.get(path).status_code, 404)
        self.assertEqual([c.get("/api/config").json()["user"]["is_owner"] for c in (guest, owner)], [False, True])

    def test_bad_answers_are_refused(self):
        for bad in ({"tamper_state": True}, {"status": 400}, {"nonce": "x"}, {"aud": "other"}, {"iss": "https://evil"},
                    {"exp": 1}, {"email_verified": False, "email": "me@x.com"}, {"email": ""}, {"sub": ""}):
            with self.subTest(bad):
                client = self.new_client()
                self.assertEqual(self.google_login(client, **bad).status_code, 403)
                self.assertEqual(client.get("/api/me").status_code, 401)

    def test_callback_without_start_is_refused(self):
        self.assertEqual(self.client.get("/auth/google/callback?code=c&state=").status_code, 403)

    def test_allow_list(self):
        self.assertEqual(self.google_login(self.client).status_code, 303)
        with patch.object(auth, "ALLOWED_EMAILS", {"b@x.com"}):
            self.assertEqual(self.client.get("/api/me").status_code, 401)        # 이미 로그인한 사람도 바로 막힌다
            self.assertEqual(self.google_login(self.new_client()).status_code, 403)
            self.assertEqual(self.google_login(self.new_client(), email="me@x.com").status_code, 303)

    def test_password_only_works_on_this_computer(self):
        self.assertNotIn("password", self.client.get("/login", headers=TUNNEL).text)
        self.assertEqual(self.client.post("/login", data={"password": "pw"}, headers=TUNNEL).status_code, 403)
        self.assertEqual(self.client.post("/login", data={"password": "pw"}).status_code, 303)
