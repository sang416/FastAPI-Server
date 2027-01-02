"""접속 기록 : 누가 · 언제 · 어디서 무엇을 요청했는지 한 줄씩 터미널과 logs/access.log 에 남긴다.

  시각 | 구분 | IP | 위치 | Google 아이디 | 방식 경로 → 결과

- IP 와 위치는 Cloudflare 가 붙여 주는 헤더에서 읽는다 (IP 를 다른 곳에 보내 조회하지 않는다).
  국가는 기본으로 오고, 도시 · 지역은 Cloudflare 의 "Add visitor location headers" 를 켜야 온다.
- 주소의 ?뒤쪽은 남기지 않는다 (Google 로그인의 일회용 코드 같은 것이 들어 있다).
- 화면 파일(/static, 로고)과 몇 초마다 오는 온도 요청, 문장마다 오는 읽기 요청은 실패했을 때만 남긴다.
- 파일은 날마다 나뉘고 KEEP_DAYS 일이 지나면 지운다 (개인정보처리방침에 적은 기간과 같아야 한다).
"""

import logging
import sys
from datetime import date, timedelta
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from chatbot.log import LOG_TIME_FMT
from config import BASE_DIR

LOG_FILE = BASE_DIR / "logs" / "access.log"
KEEP_DAYS = 365
QUIET_PATHS = ("/static/", "/logo.png", "/api/thermal", "/api/room", "/api/voice/speak")   # 성공하면 남기지 않는 주소

logger = logging.getLogger("chatbot.access")
logger.setLevel(logging.INFO)
logger.propagate = False


class DailyFile(TimedRotatingFileHandler):
    """자정마다 access.log → access.log.2026-12-20 으로 넘긴다."""

    def getFilesToDelete(self) -> list[str]:  # noqa: N802  (표준 라이브러리가 부르는 이름이라 바꿀 수 없다)
        """지울 파일을 개수가 아니라 날짜로 고른다.

        접속이 없던 날이 있어도 KEEP_DAYS 일을 넘기지 않게 한다. 이름에 날짜가 붙은 접속 기록만 지운다 (logs/ 의 다른 파일은 둔다).

        Returns:
            지울 파일의 경로들.
        """
        path = Path(self.baseFilename)
        oldest = f"{path.name}.{date.today() - timedelta(days=KEEP_DAYS):%Y-%m-%d}"
        return [str(f) for f in path.parent.glob(f"{path.name}.????-??-??") if f.name < oldest]


def open_log() -> None:
    """접속 기록을 시작한다. 서버가 켜질 때 한 번 부른다.

    부르기 전에는 아무것도 남기지 않는다 (자동 시험이 기록을 만들지 않게).
    """
    close_log()
    LOG_FILE.parent.mkdir(mode=0o700, exist_ok=True)
    # backupCount 가 0 이면 지울 파일을 찾지도 않는다 → 1 로 켠다. 몇 개를 남길지는 getFilesToDelete 가 날짜로 정한다
    daily = DailyFile(LOG_FILE, when="midnight", backupCount=1, encoding="utf-8")
    formatter = logging.Formatter("%(asctime)s | %(message)s", LOG_TIME_FMT)
    for handler in (logging.StreamHandler(sys.stdout), daily):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logging.getLogger("uvicorn.access").disabled = True     # 같은 요청이 두 줄로 나오지 않게


def close_log() -> None:
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()


def clean(text: str, limit: int = 200) -> str:
    """밖에서 온 글을 기록에 남겨도 안전하게 다듬는다.

    줄바꿈 · 제어 문자로 가짜 기록을 만들지 못하게 지우고 길이를 줄인다.
    """
    return "".join(c if c.isprintable() and c != "|" else " " for c in text)[:limit] or "-"


def location(request: Request) -> str:
    if "cf-connecting-ip" not in request.headers:
        return "로컬"
    parts = (request.headers.get(f"cf-{name}", "") for name in ("ipcountry", "region", "ipcity"))
    # 헤더는 latin-1 로 읽히므로 한글 · 악센트가 있는 지명은 UTF-8 로 다시 읽는다
    return clean(" ".join(p.encode("latin-1").decode("utf-8", "replace") for p in parts if p), 80)


def line(request: Request, status: int) -> str:
    user = request.scope.get("state", {}).get("user")        # 로그인 검사(auth.py)가 넣어 둔 것
    ip = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")
    return " | ".join([
        "로그인" if request.scope.get("state", {}).get("logged_in") else "접속",
        clean(ip, 45),
        location(request),
        clean(user.email or user.name) if user else "-",
        f"{clean(request.method, 10)} {clean(request.scope['path'])} → {status}",
    ])


class AccessLog:
    """가장 바깥에 두는 미들웨어. 로그인 검사에서 막힌 요청도 남는다."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        scope.setdefault("state", {})

        async def send_and_log(message: Message) -> None:
            if message["type"] == "http.response.start":     # 답을 내보내기 시작할 때 (긴 답변도 바로 남는다)
                path, status = scope["path"], message["status"]
                if logger.handlers and (status >= 400 or not path.startswith(QUIET_PATHS)):
                    logger.info(line(Request(scope), status))
            await send(message)

        await self.app(scope, receive, send_and_log)
