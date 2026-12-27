"""로그인 없이 보는 화면 : 소개(/) · 개인정보처리방침(/privacy) · 서비스 약관(/terms) · 로고(/logo.png) · 검색 로봇 안내(/robots.txt).

Google 의 브랜딩 인증이 이 화면들을 확인한다 → 로그인 없이 열려야 하고(auth.py 의 OPEN_PATHS),
앱 이름 · 로고 · 하는 일이 Google Cloud 에 등록한 것과 같아야 한다.
글은 static/public/ 에 있다 (고치면 새로고침만으로 반영된다. 방침 · 약관은 시행일도 함께 고칠 것).
처리하는 정보가 바뀌는 기능(새 외부 서비스, 새로 저장하는 값 등)을 넣으면 privacy.html 의 한글 · 영문을 모두 고쳐야 한다.
문의 이메일은 .env 의 CONTACT_EMAIL. 없으면 Google 로그인 화면의 지원 이메일을 안내한다.
"""

import html

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse

from config import BASE_DIR, read_env

router = APIRouter()
APP_NAME = "홈 챗봇"
STATIC_DIR = BASE_DIR / "static"
PAGES_DIR = STATIC_DIR / "public"
LOGO_FILE = BASE_DIR / "logo.png"
CONTACT_EMAIL = html.escape(read_env("CONTACT_EMAIL"))

# Google 공식 'G' 아이콘 (Google 의 로그인 버튼 지침 : 색 · 모양을 바꾸지 않고 흰 바탕에 쓴다)
GOOGLE_ICON = """<svg width="20" height="20" viewBox="0 0 48 48" aria-hidden="true">
<path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/>
<path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/>
<path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/>
<path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/></svg>"""


def read_page(file: str) -> str:
    return (PAGES_DIR / file).read_text(encoding="utf-8")


def static_version() -> str:
    """static/ 파일 중 가장 최근 수정 시각을 돌려준다.

    파일을 고치면 주소의 ?v= 가 바뀌어 브라우저가 옛 캐시를 쓰지 않는다.
    """
    return str(int(max(f.stat().st_mtime for f in STATIC_DIR.rglob("*") if f.is_file())))


def logo_url() -> str:
    """로고 주소를 만든다.

    Cloudflare 가 로고를 4시간 저장하게 한다 → 파일을 바꾸면 ?v= 가 달라져 새 로고가 바로 보인다.
    """
    return f"/logo.png?v={int(LOGO_FILE.stat().st_mtime)}"


def fill(page: str, title: str, **values: str) -> HTMLResponse:
    """page 의 __이름__ 자리표시자를 채운다. 모든 화면에 공통인 값은 여기서 넣는다."""
    values = {
        "HEAD": read_page("head.html"),              # 안에 다른 자리표시자가 있어 먼저 채운다
        "THEME": read_page("theme.css"),
        "TITLE": title,
        "PAGE_TITLE": title if title == APP_NAME else f"{title} - {APP_NAME}",
        "LOGO_URL": logo_url(),
        "CONTACT": (f'<a href="mailto:{CONTACT_EMAIL}">{CONTACT_EMAIL}</a>' if CONTACT_EMAIL
                    else "Google 로그인 화면에서 앱 이름을 누르면 나오는 지원 이메일"),
        **values,
    }
    for name, value in values.items():
        page = page.replace(f"__{name}__", value)
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


def home_page(login_url: str) -> HTMLResponse:
    """로그인하지 않은 사람에게 보여 줄 첫 화면을 만든다 (agent_main.py 의 / 가 부른다)."""
    return fill(read_page("home.html"), APP_NAME, LOGIN_URL=login_url, GOOGLE_ICON=GOOGLE_ICON)


def legal_page(title: str, file: str) -> HTMLResponse:
    return fill(read_page("layout.html").replace("__BODY__", read_page(file)), title)


@router.get("/privacy", response_class=HTMLResponse)
async def privacy() -> HTMLResponse:
    return legal_page("개인정보처리방침", "privacy.html")


@router.get("/terms", response_class=HTMLResponse)
async def terms() -> HTMLResponse:
    return legal_page("서비스 약관", "terms.html")


@router.get("/logo.png")
async def logo() -> FileResponse:
    return FileResponse(LOGO_FILE, headers={"Cache-Control": "no-cache"})


@router.get("/robots.txt")
async def robots() -> FileResponse:
    """검색 로봇이 읽는 안내. /share/ 는 막지 않는다 : 로봇이 그 화면을 읽어야 noindex 를 보고 검색에서 뺀다."""
    return FileResponse(PAGES_DIR / "robots.txt", headers={"Cache-Control": "no-cache"})
