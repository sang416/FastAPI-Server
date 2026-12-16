"""
로그인 (접속 비밀번호)

Cloudflare Quick Tunnel 로 밖에 열면 주소를 아는 누구나 들어올 수 있다 → 앱이 직접 비밀번호를 묻는다.
  비밀번호 : APP_PASSWORD 환경변수 → 없으면 .env 파일의 APP_PASSWORD=...
  로그인하면 쿠키(비밀번호로 만든 HMAC)를 30일 동안 준다. 비밀번호를 바꾸면 모두 다시 로그인해야 한다.
  로그인 실패는 접속 IP 별로 LOGIN_MAX_FAILS 번까지 (LOGIN_WINDOW 초 동안) → 비밀번호 무작위 대입을 늦춘다.

비밀번호가 없으면 그냥 열리지만, Cloudflare 터널을 거쳐 온 요청(Cf-Connecting-Ip 헤더)은 막는다.
"""

import hashlib
import hmac
import os
import time

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from chatbot.log import log
from config import BASE_DIR

router = APIRouter()          # /login · /logout

AUTH_COOKIE = "chat_auth"
AUTH_MAX_AGE = 30 * 24 * 3600
LOGIN_MAX_FAILS, LOGIN_WINDOW = 5, 600
AUTH_OPEN_PATHS = {"/login", "/logout"}
login_fails: dict[str, list[float]] = {}     # IP → 최근 실패 시각들


def read_app_password() -> str:
    if os.getenv("APP_PASSWORD"):
        return os.environ["APP_PASSWORD"]
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and key.strip() == "APP_PASSWORD":
                return value.strip().strip("\"'")
    return ""


APP_PASSWORD = read_app_password()
AUTH_TOKEN = hmac.new(APP_PASSWORD.encode(), b"chatbot-login-v1", hashlib.sha256).hexdigest() if APP_PASSWORD else ""
log("[로그인] " + ("접속 비밀번호 사용" if APP_PASSWORD else
                     "APP_PASSWORD 가 없어 비밀번호 없이 엽니다 (Cloudflare 터널로 온 요청은 막음)"), flush=True)


def client_ip(request: Request) -> str:
    """실제 접속 IP. 터널을 거치면 request.client 는 127.0.0.1 이라 Cloudflare 가 붙인 헤더를 쓴다."""
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


def is_logged_in(request: Request) -> bool:
    return hmac.compare_digest(request.cookies.get(AUTH_COOKIE, ""), AUTH_TOKEN)


async def require_login(request: Request, call_next):
    """로그인하지 않은 요청 : 화면(/)은 로그인 화면으로 보내고, 그 밖(API · 파일)은 401."""
    if not APP_PASSWORD:
        if "cf-connecting-ip" in request.headers:
            return JSONResponse({"detail": "서버에 APP_PASSWORD 를 설정해야 외부에서 접속할 수 있습니다."}, 403)
        return await call_next(request)
    if request.url.path in AUTH_OPEN_PATHS or is_logged_in(request):
        return await call_next(request)
    if request.method == "GET" and request.url.path == "/":
        return RedirectResponse("/login", 303)
    return JSONResponse({"detail": "로그인이 필요합니다."}, 401)


LOGIN_HTML = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>로그인</title><style>
body{font-family:system-ui,sans-serif;display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0;background:#f4f5f7}
form{background:#fff;padding:28px;border-radius:12px;box-shadow:0 2px 12px rgba(0,0,0,.08);width:min(320px,86vw)}
h1{font-size:1.2em;margin:0 0 16px}input,button{width:100%;box-sizing:border-box;padding:10px;font-size:1em;border-radius:8px}
input{border:1px solid #ccc;margin-bottom:12px}button{border:0;background:#2563eb;color:#fff;cursor:pointer}
p{color:#c0392b;font-size:.9em;margin:0 0 12px}
</style></head><body><form method="post" action="/login">
<h1>__TITLE__</h1>__ERROR__
<input type="password" name="password" placeholder="비밀번호" autofocus required autocomplete="current-password">
<button type="submit">로그인</button></form></body></html>"""


def login_page(error: str = "", status: int = 200) -> HTMLResponse:
    html = LOGIN_HTML.replace("__TITLE__", "챗봇 로그인").replace("__ERROR__", f"<p>{error}</p>" if error else "")
    return HTMLResponse(html, status, headers={"Cache-Control": "no-store"})


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request):
    if not APP_PASSWORD or is_logged_in(request):
        return RedirectResponse("/", 303)
    return login_page()


@router.post("/login")
async def login(request: Request, password: str = Form("")):
    if not APP_PASSWORD:
        return RedirectResponse("/", 303)
    ip, now = client_ip(request), time.monotonic()
    fails = [t for t in login_fails.get(ip, []) if now - t < LOGIN_WINDOW]
    if len(fails) >= LOGIN_MAX_FAILS:
        login_fails[ip] = fails
        return login_page(f"로그인 실패가 너무 많습니다. {LOGIN_WINDOW // 60}분 뒤에 다시 시도하세요.", 429)
    if not hmac.compare_digest(password.encode(), APP_PASSWORD.encode()):
        login_fails[ip] = fails + [now]
        log(f"[로그인] 실패: {ip}", flush=True)
        return login_page("비밀번호가 틀렸습니다.", 401)
    login_fails.pop(ip, None)
    resp = RedirectResponse("/", 303)
    https = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
    resp.set_cookie(AUTH_COOKIE, AUTH_TOKEN, max_age=AUTH_MAX_AGE, httponly=True, samesite="lax", secure=https)
    return resp


@router.get("/logout")
async def logout():
    resp = RedirectResponse("/login", 303)
    resp.delete_cookie(AUTH_COOKIE)
    return resp
