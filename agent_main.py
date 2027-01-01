"""로컬 VLM 챗봇 + MCP 도구 = 미니 에이전트 (FastAPI + Ollama + MCP + PostgreSQL).

[파일 구성]
  agent_main.py       : 앱 조립 · 웹 주소(API)   ← 이 파일
  chatbot/            : 챗봇의 부품들 (무엇을 고칠 때 어느 파일을 볼지는 chatbot/__init__.py)
  config.py           : 설정 파일을 읽고 검사한다 (CONFIG · load_mcp_servers)
  config.json         : 앱 설정 (Ollama · 컨텍스트 크기 · 업로드 · DB · 도구 · 기본 프롬프트)
  mcp_servers.json    : MCP 서버 목록 · 화면 스위치 · 서버별 프롬프트
  mcp_servers/*.py    : 이 앱의 MCP 도구 서버 (notes · calc · lunar · docs · web · files · history · bible · infographic · paint)
  static/             : 화면 (index.html · style.css · js/)
  tests/              : 자동 시험  →  python -m unittest

[흐름]
  브라우저 ──▶ FastAPI ──▶ Ollama (켜진 도구 목록과 함께 질문)
                   │            │
                   │   ◀── tool_calls (모델: "이 도구를 이 인자로 불러 줘")
                   │
                   ├──▶ MCP 서버(mcp_servers.json 의 각 서버, stdio) ── 도구 실행 ── 결과
                   │
                   ├──▶ Ollama (도구 결과를 붙여 다시 질문) … 도구 요청이 없을 때까지 반복
                   │
                   └──▶ PostgreSQL (질문 · 최종 답변 저장 / 이전 대화 불러오기)
  브라우저 ◀── NDJSON 스트림 (한 줄에 JSON 하나)

[MCP 서버 추가하기]
  mcp_servers.json 의 servers 에 항목 하나를 넣고 서버를 재시작하면 끝이다.
  "switch" 를 넣으면 화면에 켜기/끄기 스위치가 저절로 생긴다 (코드 수정 없음).

[API]
  GET  /               화면 (static/index.html). 로그인하지 않았으면 소개 화면 (static/public/home.html)
  GET  /static/...     style.css · js/
  GET  /api/config     화면이 쓸 설정 (스위치 목록 · 첨부 규칙 등)
  GET  /api/models     고를 수 있는 모델 목록 (Ollama 에 설치된 대화 모델, 맨 앞이 기본. 소유자에게는 외부 모델도)
  POST /api/chat       대화 → NDJSON 스트림 (연결이 끊겨도 답변은 계속 만든다)
  GET  /api/chat/{id}  끊긴 답변 이어 받기 (?after=받은 이벤트 수)
  POST /api/chat/{id}/cancel  답변 그만 만들기
  POST /api/upload     문서 첨부 → {name, original, size}
  GET  /api/files/{name}  챗봇이 만든 파일(HTML · PNG · JPG) 내려받기
  /api/voice/...       음성으로 묻고 듣기 (chatbot/voice.py)
  /api/local/...       '/file' · '/remote' (chatbot/remote.py). Google 로그인한 소유자만
  /api/history...      대화이력 : 목록 · 검색 · 열기 · 고정 · 삭제 · 전체 삭제 · 공유 (chatbot/history.py)
  GET  /api/room       방의 온도 · 습도 · 조도 (화면이 config.json 의 room.screen_sec 마다 부른다)
  GET  /share/{token}  공유한 대화 (로그인 없이 열림)
  GET  /login          로그인 화면  /  POST /login 비밀번호 로그인  /  GET /logout 로그아웃
  GET  /auth/google/login · /auth/google/callback   Google 로그인
  GET  /privacy · /terms   개인정보처리방침 · 서비스 약관 (로그인 없이 열림)
  ── 소유자만 (다른 사용자는 403, 목록은 chatbot/auth.py 의 OWNER_PATHS) ──
  GET  /api/thermal    컴퓨터의 CPU · GPU 최고 온도 · 팬 속도 · 소비전력 · 메모리 (화면이 1초마다 부른다)
  GET  /api/room/alert   방에서 마지막으로 움직임을 감지한 때 (화면이 2초마다 부른다)
  GET  /api/tools      연결된 MCP 도구 목록
  GET  /api/health     Ollama · MCP · DB · 컨텍스트 상태
  GET  /api/docs · /api/redoc   API 문서 (둘 다 /api/openapi.json 을 읽는다)

[접속 기록]  (chatbot/access_log.py)
  요청마다 시각 · IP · 위치 · Google 아이디 · 경로를 터미널과 logs/access.log 에 남긴다.

[로그인 · 사용자 구분]  (chatbot/auth.py · chatbot/google_login.py)
  .env 에 GOOGLE_CLIENT_ID · GOOGLE_CLIENT_SECRET 을 넣으면 Google 계정으로 로그인한다 (다른 항목은 auth.py 맨 위).
  대화 기록 · 노트 · 첨부 문서는 사용자마다 나뉜다. 사용자 id 는 로그인 쿠키 → current_user → stream_agent
  → DB 조건(user_id) · MCP 호출의 meta 순서로 전달된다.

[/api/chat 가 보내는 NDJSON 이벤트]
  {"past_seconds", "past_chars", "check"}
                                          예상 시간을 어림할, 비슷한 지난 답변들의 걸린 시간 · 글자 수 분포.
                                          맨 처음에 한 번, 참고할 지난 기록이 있을 때만 (chatbot/timing.py → static/js/eta.js)
  {"thinking": "..."}                     추론 조각 (think=true 일 때)
  {"content": "..."}                      답변 조각
  {"tool_call": {name, arguments, step}}  모델이 도구를 요청함 (step = 몇 번째 모델 호출인지. 같은 단계끼리 묶는 데 씀)
  {"tool_result": {name, error, preview, images, files, downloads}}
                                          도구 실행 결과 (글은 앞부분만, images = data URL 목록,
                                          files = uploads/ 에 저장한 파일 {name, original, size}, downloads = 내려받을 파일 이름)
  {"sources": {번호: 주소}}               웹에서 찾은 페이지 → 화면이 본문의 [번호] 를 바로 링크로 만든다 (chatbot/sources.py)
  {"check": {status, issues, why}}        답변 점검 : running → ok(통과) · revise(고쳐 씀) · skipped(점검 실패)
                                          why = 점검을 켜지 않았는데 자동으로 점검한 까닭 (그때만)
                                          revise 뒤에 오는 content 는 고쳐 쓴 답변이다 (화면은 초안을 지우고 새로 그린다)
  {"drawing": true}                       답변은 끝났고 인포그래픽만 그리는 중 (뒤에 tool_call 없이 tool_result 가 온다)
  {"replace": "..."}                      답변 전체를 이 글로 바꾼다 (섞인 중국어 · 일본어를 고쳤을 때 chatbot/foreign.py,
                                          그리지 않고 그렸다고 한 답 · 거짓말 검사에 걸린 답을 지울 때 chatbot/agent.py)
  {"notice": "..."}                       안내 (예: 지금 모델이 이미지를 볼 수 없어 이미지를 빼고 보냄)
  {"error": "..."}                        오류 (답변은 기록 · 저장하지 않는다)
  {"done": true, steps, saved, dropped, picture, check_status, prompt_tokens, tokens_per_sec}   끝
                                          saved = DB 에 정말 저장됐는지
                                          dropped = 토큰 예산 때문에 빼고 보낸 옛 메시지 수
                                          picture = 그린 그림의 도구 인자 (그렸을 때만). 화면이 다음 질문 때 그 답변에 붙여 돌려보낸다

[실행 방법]
  pip install -r requirements.txt
  brew install postgresql@17 && brew services start postgresql@17 && createdb chatbot
  ollama pull <config.json 의 ollama.model>      # tools 를 지원하는 모델이어야 한다 (기본 모델을 받는 법은 README.md)
  python agent_main.py          # 개발용 : 코드를 고치면 저절로 다시 뜬다 (--reload)
  → 브라우저에서 http://127.0.0.1:8000 접속
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from chatbot import auth, external, google_login, models, remote
from chatbot.access_log import AccessLog, close_log, open_log
from chatbot.agent import stream_agent
from chatbot.auth import User, current_user
from chatbot.database import db
from chatbot.history import CDN, router as history_router
from chatbot.jobs import Job, jobs
from chatbot.latex import macros as math_macros
from chatbot.log import add_time_to_uvicorn_logs
from chatbot.mcp_hub import hub
from chatbot.ollama import ensure_ollama_context, loaded_context
from chatbot.public_pages import home_page, logo_url, router as public_router, static_version
from chatbot.room import room
from chatbot.schema import ChatRequest
from chatbot.stream import with_heartbeat
from chatbot.thermal import thermal
from chatbot.uploads import save_upload
from chatbot.voice import router as voice_router, screen_options, voice
from config import BASE_DIR, CONFIG, TOOL_SEP, user_folder

OLLAMA = CONFIG.ollama
UPLOAD = CONFIG.upload
STATIC_DIR = BASE_DIR / "static"
RELOAD_WAIT_SEC = 10   # 서버가 다시 뜰 때, 답변 중인 요청 · 작업을 기다리는 최대 시간

add_time_to_uvicorn_logs()


# ──────────────────────────────────────────────────────────────
# 앱 조립
# ──────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """서버가 켜질 때 준비하고, 꺼질 때 모두 닫고 비운다.

    켜질 때: ① DB 연결 ② Ollama 컨텍스트 확인 ③ MCP 서버 연결 ④ 방 센서 읽기 시작.

    Args:
        _app: FastAPI 가 넘겨주는 앱 (쓰지 않는다).

    Yields:
        None. 이 동안 서버가 요청을 받는다.
    """
    open_log()
    await db.connect()
    await ensure_ollama_context()
    async with AsyncExitStack() as stack:
        await hub.connect(stack)
        room.start()                                 # 접근 경보는 보는 사람이 없어도 기록한다
        yield                                        # ← 이 동안 서버가 요청을 받는다
        await jobs.shutdown(RELOAD_WAIT_SEC)         # 도구를 닫기 전에 답변 작업부터 정리
    await thermal.stop()
    await room.stop()
    await voice.stop()
    hub.clear()
    await db.close()
    close_log()


app = FastAPI(title=OLLAMA.model, lifespan=lifespan, docs_url="/api/docs", redoc_url="/api/redoc",
              openapi_url="/api/openapi.json", swagger_ui_oauth2_redirect_url=None)   # 문서는 소유자만 (auth.py 의 OWNER_PATHS)
app.middleware("http")(auth.require_login)           # 모든 요청이 로그인 검사를 거친다
app.add_middleware(AccessLog)                        # 접속 기록 (나중에 더한 것이 바깥 → 막힌 요청도 남는다)
app.include_router(auth.router)                      # /login · /logout
app.include_router(google_login.router)              # /auth/google/...
app.include_router(history_router)                   # /api/history · /share/...
app.include_router(voice_router)                     # /api/voice/...
app.include_router(remote.router)                    # /api/local/... (소유자의 파일)
app.include_router(public_router)                    # /privacy · /terms · /logo.png · /robots.txt
app.mount("/static/vendor", StaticFiles(directory=STATIC_DIR / "vendor"), name="vendor")   # 로그인 없이 열린다 → 따로 붙여 이 폴더 밖은 못 보게 한다
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")   # style.css · js/


# ──────────────────────────────────────────────────────────────
# 화면
# ──────────────────────────────────────────────────────────────
# 채팅 화면이 쓸 수 있는 것 (브라우저가 지킨다). 스크립트와 요청은 이 서버만 → 답변이나 외부 파일에 섞인 코드가 소유자 권한으로 실행되지 않는다.
# 화면에서 다른 사이트의 스크립트를 부르려면 받아서 static/vendor/ 에 둔다 (chatbot/vendor.py)
CHAT_POLICY = "; ".join([
    "default-src 'none'", "script-src 'self'", "connect-src 'self'",
    f"style-src 'self' 'unsafe-inline' {CDN}",        # KaTeX 는 수식마다 style 속성을 쓴다
    f"font-src 'self' {CDN}",                         # 본문 글꼴은 jsDelivr
    "img-src 'self' data: blob: https:",              # 첨부 · 그래프 · 답변 속의 웹 그림
    "base-uri 'none'", "form-action 'self'", "frame-ancestors 'none'",
])


def render_index() -> str:
    """static/index.html 의 자리표시자를 채운다.

    요청마다 파일을 읽으므로 화면 파일을 고치면 서버 재시작 없이 새로고침만으로 반영된다.

        __MODEL__    → 모델 이름
        __LOGO_URL__ → 로고 주소
        __VERSION__  → static/ 파일 중 가장 최근 수정 시각 (public_pages.py 의 static_version)

    Returns:
        자리표시자를 채운 HTML.
    """
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for name, value in {"MODEL": OLLAMA.model, "LOGO_URL": logo_url(), "VERSION": static_version()}.items():
        html = html.replace(f"__{name}__", value)
    return html


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, user: User | None = Depends(current_user)) -> HTMLResponse:
    if user is None:                                 # 비밀번호도 쓸 수 있는 곳(localhost)이면 로그인 화면으로 보낸다
        return home_page("/login" if auth.password_allowed(request) else "/auth/google/login")
    # index.html 자체는 캐시하지 않게 해야 ?v= 가 바뀐 새 주소를 브라우저가 받아 간다
    return HTMLResponse(render_index(), headers={"Cache-Control": "no-cache", "Content-Security-Policy": CHAT_POLICY})


@app.get("/api/config")
async def ui_config(user: User = Depends(current_user)) -> dict:
    """화면이 시작할 때 받아 가는 설정. 스위치 목록은 mcp_servers.json 에서 만들어진다."""
    return {"model": OLLAMA.model, "attach_mark": UPLOAD.attach_mark, "doc_ext": UPLOAD.doc_ext,
            "reflect": CONFIG.agent.reflect,
            "user": {"email": user.email, "name": user.name, "is_owner": user.is_owner},
            "switches": hub.screen_switches(),
            "voice": screen_options(user),              # 음성을 쓸 수 없으면 None (chatbot/voice.py)
            "local": remote.allowed(user),              # /file · /remote 를 쓸 수 있는지 (chatbot/remote.py)
            "room_sec": CONFIG.room.screen_sec if CONFIG.room.show else None,   # 방 온도 · 습도 · 조도를 갱신하는 주기. 보여 주지 않으면 None
            "math_macros": math_macros()}            # 수식 오타 → 바른 명령 (chatbot/latex.py)


@app.get("/api/models")
async def model_list(user: User = Depends(current_user)) -> dict:
    """고를 수 있는 모델 목록. 외부 모델은 쓸 수 있는 사람(소유자)에게만 알린다."""
    return {"models": await models.choices(user.id),
            "external": await external.menu_info(user.id)}


# ──────────────────────────────────────────────────────────────
# 대화 · 첨부 · 상태
# ──────────────────────────────────────────────────────────────
def follow_response(job: Job, after: int = 0) -> StreamingResponse:
    return StreamingResponse(with_heartbeat(job.follow(after)), media_type="application/x-ndjson")


@app.post("/api/chat")
async def chat(req: ChatRequest, user: User = Depends(current_user)) -> StreamingResponse:
    """답변 작업을 시작하고 따라 읽는다.

    연결이 끊겨도 작업은 계속된다 (chatbot/jobs.py).

    Args:
        req: 화면이 보낸 질문과 대화.
        user: 로그인한 사용자.

    Returns:
        이벤트를 한 줄씩 보내는 NDJSON 스트림.

    Raises:
        HTTPException: 쓸 수 없는 모델이면 400, 이미 만드는 중인 답변이 많으면 429.
    """
    if not await models.is_usable(req.model, user.id):
        raise HTTPException(400, "지금 쓸 수 없는 모델입니다. 페이지를 새로고침한 뒤 다시 골라 주세요.")
    job = jobs.start(user.id, req.request_id or uuid4().hex, lambda: stream_agent(req, user.id), req.session_id)
    if job is None:
        raise HTTPException(429, "이전 답변을 아직 만드는 중입니다. 잠시 뒤에 다시 보내 주세요.")
    return follow_response(job)


@app.get("/api/chat/{request_id}")
async def resume_chat(request_id: str, after: int = 0, user: User = Depends(current_user)) -> StreamingResponse:
    """끊긴 답변을 이어 받는다.

    Args:
        request_id: 이어 받을 질문의 요청 id.
        after: 이미 받은 이벤트 수.
        user: 로그인한 사용자.

    Returns:
        그 뒤의 이벤트를 보내는 NDJSON 스트림.

    Raises:
        HTTPException: 그런 작업이 없으면 404.
    """
    job = jobs.get(user.id, request_id)
    if job is None:
        raise HTTPException(404, "이어 받을 답변이 없습니다.")
    return follow_response(job, after)


@app.post("/api/chat/{request_id}/cancel")
async def cancel_chat(request_id: str, user: User = Depends(current_user)) -> dict:
    jobs.cancel(user.id, request_id)
    return {"ok": True}


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), user: User = Depends(current_user)) -> dict:
    """첨부 문서를 사용자의 첨부 폴더에 저장한다.

    Args:
        file: 화면에서 고른 파일.
        user: 로그인한 사용자.

    Returns:
        저장한 파일의 정보. name 이 모델이 read_document 에 넘길 파일 이름이다.

    Raises:
        HTTPException: 지원하지 않는 형식이면 400, 너무 크면 413.
    """
    original = Path(file.filename or "file").name
    ext = Path(original).suffix.lower()
    if ext not in UPLOAD.doc_ext:
        raise HTTPException(400, f"지원하지 않는 형식입니다. 가능: {sorted(UPLOAD.doc_ext)}")

    data = await file.read(UPLOAD.max_bytes + 1)     # 한도보다 1바이트 더 읽어 초과 여부를 안다
    if len(data) > UPLOAD.max_bytes:
        raise HTTPException(413, f"파일이 {UPLOAD.max_mb}MB 를 넘습니다.")

    return save_upload(user.id, data, original, ext)


@app.get("/api/files/{name}")
async def download_file(name: str, user: User = Depends(current_user)) -> FileResponse:
    """챗봇이 만든 파일 내려받기. 자기 폴더의 .html · .png · .jpg 만 준다."""
    folder = user_folder(CONFIG.tools.files.path, user.id).resolve()
    path = (folder / name).resolve()
    if path.parent != folder or path.suffix not in (".html", ".png", ".jpg") or not path.is_file():
        raise HTTPException(404, "파일이 없습니다.")
    # attachment : 이 사이트의 화면으로 열지 않고 내려받게 한다 (파일 안의 무엇도 로그인 쿠키에 닿지 않게)
    return FileResponse(path, filename=name, content_disposition_type="attachment",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@app.get("/api/thermal")
async def thermal_status() -> JSONResponse:
    return JSONResponse(thermal.read(), headers={"Cache-Control": "no-store"})


@app.get("/api/room")
async def room_status() -> JSONResponse:
    return JSONResponse(await room.read(), headers={"Cache-Control": "no-store"})


@app.get("/api/room/alert")
async def room_alert() -> JSONResponse:
    return JSONResponse(room.read_alert(), headers={"Cache-Control": "no-store"})


@app.get("/api/tools")
async def tools() -> dict:
    """연결된 MCP 서버와 도구 전체 목록을 Ollama 에 넘기는 모양 그대로 돌려준다."""
    return {"servers": list(hub.clients), "separator": TOOL_SEP, "tools": hub.tools}


@app.get("/api/health", response_model=None)          # 답이 두 종류라 FastAPI 가 모양을 만들지 않게 한다
async def health() -> dict | JSONResponse:
    """서버의 상태를 알려 준다.

    Returns:
        Ollama 연결 · 모델 설치 여부 · 컨텍스트 크기 · MCP 도구 수 · DB 연결 상태. Ollama 에 연결할 수 없으면 503 응답.
    """
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.get(f"{OLLAMA.url}/api/tags")
            names = [m["name"] for m in r.json().get("models", [])]
        loaded = await loaded_context()
    except httpx.HTTPError as e:
        return JSONResponse({"ollama": "unreachable", "error": str(e)}, status_code=503)
    return {"ollama": "ok", "model": OLLAMA.model, "model_installed": OLLAMA.model in names,
            "num_ctx": OLLAMA.num_ctx, "loaded_context": loaded,
            "max_history_tokens": OLLAMA.max_history_tokens,
            "mcp_servers": list(hub.clients), "tool_count": len(hub.tools),
            "database": "ok" if db.available else "unavailable"}


# ──────────────────────────────────────────────────────────────
# python agent_main.py 로 실행
# ──────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn

    # 이 시간 제한이 없으면 답변이 흘러나오는 동안에는 다시 뜨지 못하고, 그사이 새 요청도 모두 멈춘다.
    # 제한을 넘긴 답변은 끊긴다 (화면에 오류가 보이고, 그 대화는 저장되지 않는다).
    uvicorn.run("agent_main:app", host="127.0.0.1", port=8000, reload=True,
                reload_dirs=[str(BASE_DIR)], timeout_graceful_shutdown=RELOAD_WAIT_SEC)
