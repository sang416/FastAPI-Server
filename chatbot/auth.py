"""로그인 검사 : 누가 보낸 요청인지 알아내고, 로그인하지 않은 요청을 막는다.

로그인 방법
  Google 계정   .env 에 GOOGLE_CLIENT_ID · GOOGLE_CLIENT_SECRET 이 있으면 켜진다 (흐름은 google_login.py)
  비밀번호      APP_PASSWORD. 소유자로 로그인한다.
                Google 로그인이 켜져 있으면 이 컴퓨터에서 직접 연 경우(localhost)에만 쓸 수 있다 (비상용)
  둘 다 없으면  로그인 없이 소유자로 열리지만, Cloudflare 터널을 거쳐 온 요청은 막는다

.env 의 선택 항목
  OWNER_EMAIL      이 Google 계정을 '소유자'로 본다 → 로그인 기능이 생기기 전의 대화 · 노트가 이 계정에 보인다
  ALLOWED_EMAILS   쉼표로 나눈 이메일 목록. 있으면 그 사람들(과 소유자)만, 없으면 Google 계정이 있는 누구나 쓸 수 있다

로그인하면 누구인지 적고 서명한 쿠키를 30일 동안 준다. 서명이 있어 브라우저에서 고쳐 쓸 수 없다.
사용자 id 는 항상 이 쿠키에서만 꺼낸다 (요청 본문이나 모델이 주는 값은 믿지 않는다).
GOOGLE_CLIENT_SECRET 이나 APP_PASSWORD 를 바꾸면 서명이 달라져 모두 다시 로그인해야 한다.
"""

import base64
import hashlib
import hmac
import html
import json
import time
from dataclasses import dataclass

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.middleware.base import RequestResponseEndpoint

from chatbot.log import log
from chatbot.public_pages import GOOGLE_ICON, fill, read_page
from config import OWNER_ID, read_env

router = APIRouter()          # /login · /logout

APP_PASSWORD = read_env("APP_PASSWORD")
GOOGLE_CLIENT_ID = read_env("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = read_env("GOOGLE_CLIENT_SECRET")
GOOGLE_ON = bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)
OWNER_EMAIL = read_env("OWNER_EMAIL").lower()
ALLOWED_EMAILS = {e.strip().lower() for e in read_env("ALLOWED_EMAILS").split(",") if e.strip()}

SIGN_KEY = hashlib.sha256(f"chatbot-session-v2\n{GOOGLE_CLIENT_SECRET}\n{APP_PASSWORD}".encode()).digest()
AUTH_COOKIE = "chat_session"
AUTH_MAX_AGE = 30 * 24 * 3600
OPEN_PATHS = {"/login", "/logout", "/auth/google/login", "/auth/google/callback",
              "/", "/privacy", "/terms", "/logo.png", "/robots.txt",   # 로그인 없이 열리는 주소 (/ 는 소개 화면이 나온다)
              "/static/style.css", "/static/public/theme.css", "/static/js/markdown.js", "/static/js/share.js"}   # 공유 화면이 쓰는 파일
OPEN_PREFIXES = ("/share/",                  # 공유한 대화 (chatbot/history.py)
                 "/static/vendor/")          # 공유 화면도 쓰는 공개 라이브러리 (chatbot/vendor.py)
OWNER_PATHS = {"/api/health", "/api/tools", "/api/thermal", "/api/room",       # 소유자만 열 수 있는 주소 : 서버 상태 · 방 온도 · API 문서
               "/api/docs", "/api/redoc", "/api/openapi.json"}

LOGIN_MAX_FAILS, LOGIN_WINDOW = 5, 600       # 비밀번호 : 접속 IP 별로 LOGIN_WINDOW 초 동안 이만큼만 틀릴 수 있다
login_fails: dict[str, list[float]] = {}     # IP → 최근 실패 시각들

log("[로그인] " + (" · ".join(filter(None, [
    GOOGLE_ON and f"Google ({f'{len(ALLOWED_EMAILS)}명만' if ALLOWED_EMAILS else '누구나'})",
    APP_PASSWORD and ("비밀번호 (localhost 만)" if GOOGLE_ON else "비밀번호")]))
    or "설정이 없어 로그인 없이 엽니다 (Cloudflare 터널로 온 요청은 막음)"), flush=True)


# ── 사용자 ───────────────────────────────────────────────────
@dataclass(frozen=True)
class User:
    id: str             # DB · 폴더를 나누는 값 : OWNER_ID 또는 'g-<Google 계정 번호>'
    email: str = ""
    name: str = ""

    @property
    def is_owner(self) -> bool:
        return self.id == OWNER_ID


OWNER = User(OWNER_ID, name="소유자")


def google_user(sub: str, email: str, name: str) -> User | None:
    """Google 계정으로 사용자를 만든다.

    이메일은 바뀔 수 있어서, 바뀌지 않는 계정 번호(sub)로 사용자를 구분한다.

    Args:
        sub: Google 계정 번호.
        email: 이메일 주소.
        name: 이름.

    Returns:
        사용자. 허용하지 않는 계정이면 None.
    """
    is_owner = bool(OWNER_EMAIL) and email.lower() == OWNER_EMAIL
    if ALLOWED_EMAILS and not is_owner and email.lower() not in ALLOWED_EMAILS:
        return None
    return User(OWNER_ID if is_owner else f"g-{sub}", email, name)


def current_user(request: Request) -> User | None:
    """이 요청을 보낸 사용자를 돌려준다. 주소 함수에서 Depends(current_user) 로 받는다.

    Args:
        request: 받은 요청.

    Returns:
        require_login 이 넣어 둔 사용자. OPEN_PATHS 에서는 None 일 수 있다.
    """
    return request.state.user


# ── 서명한 쿠키 ───────────────────────────────────────────────
def sign(data: dict, max_age: int) -> str:
    """쿠키에 담을 내용에 서명을 붙인다.

    Args:
        data: 담을 내용. purpose 를 넣어 두면 다른 용도의 쿠키를 바꿔 끼울 수 없다.
        max_age: 유효 기간(초).

    Returns:
        '내용.서명' 모양의 글.
    """
    body = base64.urlsafe_b64encode(json.dumps({**data, "exp": int(time.time()) + max_age}).encode()).decode()
    return f"{body}.{hmac.new(SIGN_KEY, body.encode(), hashlib.sha256).hexdigest()}"


def unsign(token: str, purpose: str) -> dict | None:
    """서명한 쿠키를 검사하고 내용을 꺼낸다.

    Args:
        token: sign 이 만든 글.
        purpose: 이 쿠키의 용도.

    Returns:
        서명 · 유효 기간 · 용도가 맞으면 내용, 아니면 None.
    """
    body, _, mac = token.partition(".")
    expected = hmac.new(SIGN_KEY, body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(mac.encode(), expected.encode()):
        return None
    data = json.loads(base64.urlsafe_b64decode(body))
    return data if data.get("purpose") == purpose and data.get("exp", 0) > time.time() else None


def user_from_cookie(request: Request) -> User | None:
    data = unsign(request.cookies.get(AUTH_COOKIE, ""), "login")
    if data is None:
        return None
    if data["by"] == "password":
        return OWNER
    return google_user(data["sub"], data["email"], data["name"])    # 허용 목록이 바뀌면 바로 반영된다


def is_https(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"


def login_response(request: Request, data: dict) -> Response:
    """로그인 쿠키를 주고 첫 화면으로 보낸다."""
    request.state.user = OWNER if data["by"] == "password" else google_user(data["sub"], data["email"], data["name"])
    request.state.logged_in = True                  # 접속 기록에 "로그인"으로 남는다 (access_log.py)
    resp = RedirectResponse("/", 303)
    resp.set_cookie(AUTH_COOKIE, sign({**data, "purpose": "login"}, AUTH_MAX_AGE), max_age=AUTH_MAX_AGE,
                    httponly=True, samesite="lax", secure=is_https(request))
    return resp


# ── 모든 요청의 로그인 검사 ────────────────────────────────────
def from_tunnel(request: Request) -> bool:
    """Cloudflare 터널로 들어온(= 밖에서 온) 요청인지 알아낸다."""
    return "cf-connecting-ip" in request.headers


def password_allowed(request: Request) -> bool:
    return bool(APP_PASSWORD) and not (GOOGLE_ON and from_tunnel(request))


async def require_login(request: Request, call_next: RequestResponseEndpoint) -> Response:
    """로그인하지 않은 요청을 막는 미들웨어.

    로그인하지 않았으면 OPEN_PATHS · OPEN_PREFIXES 만 통과시킨다.

    Args:
        request: 받은 요청.
        call_next: 요청을 다음 단계로 넘기는 함수.

    Returns:
        다음 단계의 응답. 로그인하지 않은 그 밖의 요청(API · 파일)은 401, 소유자가 아닌 사용자의 OWNER_PATHS 는 403.
    """
    if not GOOGLE_ON and not APP_PASSWORD:
        if from_tunnel(request):
            return JSONResponse({"detail": "서버에 로그인을 설정해야 외부에서 접속할 수 있습니다."}, 403)
        request.state.user = OWNER
        return await call_next(request)
    request.state.user = user_from_cookie(request)
    path = request.url.path
    if path in OWNER_PATHS and request.state.user and not request.state.user.is_owner:
        return JSONResponse({"detail": "소유자만 볼 수 있습니다."}, 403)
    if request.state.user or path in OPEN_PATHS or path.startswith(OPEN_PREFIXES):
        return await call_next(request)
    return JSONResponse({"detail": "로그인이 필요합니다."}, 401)


# ── 로그인 화면 ───────────────────────────────────────────────
GOOGLE_HTML = f"""<a class="gbtn lg" href="/auth/google/login">{GOOGLE_ICON}Google 계정으로 로그인</a>
<p class="note">카카오톡 같은 앱 안에서 열면 Google 이 로그인을 막습니다. Safari 나 Chrome 으로 열어 주세요.</p>"""

PASSWORD_HTML = """<form method="post" action="/login">
<input type="password" name="password" placeholder="비밀번호" aria-label="비밀번호" required autocomplete="current-password">
<button class="btn main" type="submit">비밀번호로 로그인</button></form>"""


def login_page(request: Request, error: str = "", status: int = 200) -> HTMLResponse:
    """로그인 화면을 만든다 (모양은 static/public/login.html).

    쓸 수 있는 로그인 방법만 보여 준다.

    Args:
        request: 받은 요청.
        error: 화면에 보여 줄 오류 글.
        status: HTTP 상태 코드.

    Returns:
        로그인 화면.
    """
    body = (f'<p class="error" role="alert">{html.escape(error)}</p>' if error else "") \
        + (GOOGLE_HTML if GOOGLE_ON else "") + (PASSWORD_HTML if password_allowed(request) else "")
    page = fill(read_page("login.html"), "로그인", BODY=body)
    page.status_code = status
    page.headers["Cache-Control"] = "no-store"
    return page


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request) -> Response:
    return RedirectResponse("/", 303) if request.state.user else login_page(request)


# ── 비밀번호 로그인 ────────────────────────────────────────────
def client_ip(request: Request) -> str:
    """실제 접속 IP 를 돌려준다.

    터널을 거치면 request.client 는 127.0.0.1 이라 Cloudflare 가 붙인 헤더를 쓴다.
    """
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


@router.post("/login")
async def login(request: Request, password: str = Form("")) -> Response:
    if not password_allowed(request):
        return login_page(request, "비밀번호 로그인은 쓸 수 없습니다.", 403)
    ip, now = client_ip(request), time.monotonic()
    fails = [t for t in login_fails.get(ip, []) if now - t < LOGIN_WINDOW]
    if len(fails) >= LOGIN_MAX_FAILS:
        login_fails[ip] = fails
        return login_page(request, f"로그인 실패가 너무 많습니다. {LOGIN_WINDOW // 60}분 뒤에 다시 시도하세요.", 429)
    if not hmac.compare_digest(password.encode(), APP_PASSWORD.encode()):
        login_fails[ip] = fails + [now]
        log(f"[로그인] 비밀번호 실패: {ip}", flush=True)
        return login_page(request, "비밀번호가 틀렸습니다.", 401)
    login_fails.pop(ip, None)
    return login_response(request, {"by": "password"})


@router.get("/logout")
async def logout(request: Request) -> Response:
    # 답변이나 공유된 대화에 넣은 그림(![](/logout))이 로그아웃시키지 못하게, 화면을 옮기는 요청만 받는다
    if request.headers.get("sec-fetch-mode", "navigate") != "navigate":      # 이 헤더가 없는 옛 브라우저는 그대로 받는다
        return Response(status_code=403)
    resp = RedirectResponse("/login", 303)
    resp.delete_cookie(AUTH_COOKIE)
    return resp
