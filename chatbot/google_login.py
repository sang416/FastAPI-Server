"""Google 로그인 (OAuth 2.0 / OpenID Connect).

  ① /auth/google/login     Google 로그인 화면으로 보낸다. 돌아왔을 때 확인할 값(state 등)은 서명한 쿠키에 10분 동안 둔다
  ② Google                 사용자가 계정을 고르면 ③ 으로 돌려보낸다 (code 를 붙여서)
  ③ /auth/google/callback  서버가 code 를 Google 에 직접 보내 '누구인지'(id_token)를 받고, 로그인 쿠키를 준다

Google Cloud 콘솔의 '승인된 리디렉션 URI' 에는 접속하는 주소마다 <주소>/auth/google/callback 을 등록해야 한다.
받는 정보는 계정 번호 · 이메일 · 이름뿐이다. Google 의 다른 자료를 볼 권한은 요청하지 않으며, 받은 토큰도 저장하지 않는다.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from chatbot import auth
from chatbot.database import db
from chatbot.log import log

router = APIRouter(prefix="/auth/google")

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = {"https://accounts.google.com", "accounts.google.com"}
FLOW_COOKIE, FLOW_MAX_AGE = "google_login", 600


class LoginError(Exception):
    """로그인 실패. 글은 로그인 화면에 그대로 보여 준다."""


def callback_url(request: Request) -> str:
    scheme = "https" if auth.is_https(request) else "http"
    return f"{scheme}://{request.url.netloc}/auth/google/callback"


@router.get("/login")
async def start(request: Request) -> RedirectResponse:
    if not auth.GOOGLE_ON:
        return RedirectResponse("/login", 303)
    if request.url.hostname == "127.0.0.1":           # Google 에는 localhost 로 등록했다 → 같은 주소로 맞춘다
        return RedirectResponse(str(request.url.replace(hostname="localhost")), 303)
    flow = {"state": secrets.token_urlsafe(24),       # 내가 시작한 로그인인지 확인
            "nonce": secrets.token_urlsafe(24),       # 이번 로그인에 대한 답인지 확인
            "verifier": secrets.token_urlsafe(48)}    # 중간에 code 를 가로채도 쓸 수 없게 한다 (PKCE)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(flow["verifier"].encode()).digest()).rstrip(b"=").decode()
    resp = RedirectResponse(AUTHORIZE_URL + "?" + urlencode({
        "client_id": auth.GOOGLE_CLIENT_ID, "redirect_uri": callback_url(request), "response_type": "code",
        "scope": "openid email profile", "state": flow["state"], "nonce": flow["nonce"],
        "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"}), 303)
    resp.set_cookie(FLOW_COOKIE, auth.sign({**flow, "purpose": "google"}, FLOW_MAX_AGE), max_age=FLOW_MAX_AGE,
                    path="/auth/google", httponly=True, samesite="lax", secure=auth.is_https(request))
    return resp


@router.get("/callback")
async def callback(request: Request) -> Response:
    try:
        claims = await verified_claims(request)
        user = auth.google_user(claims["sub"], claims["email"], claims.get("name", ""))
        if user is None:
            raise LoginError(f"{claims['email']} 계정은 이 챗봇을 쓸 수 없습니다.")
    except LoginError as e:
        resp = auth.login_page(request, str(e), 403)
    else:
        await db.save_user(user.id, user.email, user.name)
        log(f"[로그인] Google: {user.id}", flush=True)
        resp = auth.login_response(request, {"by": "google", "sub": claims["sub"],
                                             "email": user.email, "name": user.name})
    resp.delete_cookie(FLOW_COOKIE, path="/auth/google")
    return resp


async def verified_claims(request: Request) -> dict:
    """돌아온 요청을 검사하고 Google 이 알려 준 사용자 정보를 꺼낸다.

    Args:
        request: Google 이 돌려보낸 요청.

    Returns:
        사용자 정보 (sub · email · name).

    Raises:
        LoginError: 내가 시작한 로그인이 아니거나 정보를 믿을 수 없을 때.
    """
    params = request.query_params
    flow = auth.unsign(request.cookies.get(FLOW_COOKIE, ""), "google") if auth.GOOGLE_ON else None
    if flow is None or not hmac.compare_digest(params.get("state", "").encode(), flow["state"].encode()):
        raise LoginError("로그인 시간이 지났거나 올바르지 않은 요청입니다. 다시 시도해 주세요.")
    if "code" not in params:                          # 사용자가 취소한 경우 등
        raise LoginError("Google 로그인이 취소되었습니다.")

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(TOKEN_URL, data={
                "code": params["code"], "client_id": auth.GOOGLE_CLIENT_ID, "client_secret": auth.GOOGLE_CLIENT_SECRET,
                "redirect_uri": callback_url(request), "grant_type": "authorization_code",
                "code_verifier": flow["verifier"]})
        answer = r.json()
        if r.status_code != 200:
            log(f"[로그인] Google 토큰 교환 실패: {r.status_code} {answer.get('error')}", flush=True)
            raise LoginError("Google 로그인에 실패했습니다. 다시 시도해 주세요.")
        # id_token = 머리.내용.서명.  Google 서버에서 HTTPS 로 직접 받았으므로 서명 검사는 생략할 수 있다 (OIDC Core 3.1.3.7)
        payload = answer["id_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (httpx.HTTPError, ValueError, KeyError, IndexError) as e:
        log(f"[로그인] Google 응답 오류: {type(e).__name__}", flush=True)
        raise LoginError("Google 에 연결하지 못했습니다. 잠시 뒤 다시 시도해 주세요.") from e

    if (claims.get("iss") not in ISSUERS or claims.get("aud") != auth.GOOGLE_CLIENT_ID
            or claims.get("exp", 0) < time.time() or claims.get("nonce") != flow["nonce"] or not claims.get("sub")):
        raise LoginError("Google 로그인 정보가 올바르지 않습니다. 다시 시도해 주세요.")
    if not claims.get("email") or claims.get("email_verified") is not True:
        raise LoginError("이메일이 확인된 Google 계정만 쓸 수 있습니다.")
    return claims
