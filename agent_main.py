"""
로컬 VLM 챗봇 + MCP 도구 = 미니 에이전트  (FastAPI + Ollama + MCP + PostgreSQL)
==============================================================================

[파일 구성]
  agent_main.py       : 웹 서버 · 에이전트 루프 · 대화 저장   ← 이 파일
  config.py           : 설정 파일을 읽고 검사한다 (CONFIG · load_mcp_servers)
  config.json         : 앱 설정 (Ollama · 컨텍스트 크기 · 업로드 · DB · 도구 · 기본 프롬프트)
  mcp_servers.json    : MCP 서버 목록 · 화면 스위치 · 서버별 프롬프트
  mcp_servers/*.py    : 이 앱의 MCP 도구 서버 (notes · lunar · docs · web · history)
  static/             : 화면 (index.html · style.css · app.js)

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

[ReAct (생각 → 행동 → 관찰 → … → 점검)]
  - 생각 : 도구를 부르는 단계에서 모델이 쓴 글과 추론(think). 최종 답변에는 넣지 않는다.
  - 행동 · 관찰 : MCP 도구 실행과 그 결과 (role="tool" 메시지로 모델에게 돌려준다).
  - 점검 : 답변 초안을 같은 모델이 JSON 으로 판정한다. 문제가 있으면 그 내용을 붙여 한 번 더 고쳐 쓰게 한다.
  - 생각을 억지로 글로 쓰게 하는 프롬프트는 넣지 않았다. gemma4 는 그러면 생각만 쓰고 도구를 안 부르는 일이 잦았다 (실측).

[컨텍스트 관리]
  - Ollama 에 num_ctx(config.json) 를 넘겨 컨텍스트를 늘린다.
  - 대화 기록은 최근 것부터 max_history_tokens 안에 드는 만큼만 보낸다 (지금 질문은 항상 포함).
  - 서버가 켜질 때 모델이 다른 컨텍스트 크기로 이미 올라가 있으면 내려서 다시 올라오게 한다.

[API]
  GET  /               화면 (static/index.html)
  GET  /static/...     style.css · app.js
  GET  /api/config     화면이 쓸 설정 (스위치 목록 · 첨부 규칙 등)
  POST /api/chat       대화 → NDJSON 스트림
  POST /api/upload     문서 첨부 → {name, original, size}
  GET  /api/db/status  첫 화면에 보여 줄 DB 상태
  GET  /api/tools      연결된 MCP 도구 목록
  GET  /api/health     Ollama · MCP · DB · 컨텍스트 상태
  GET  /login          비밀번호 입력 화면  /  POST /login 로그인  /  GET /logout 로그아웃

[접속 비밀번호]  (11-0. 로그인)
  APP_PASSWORD 환경변수나 .env 파일의 APP_PASSWORD=... 가 있으면 모든 주소에 로그인이 필요하다.
  없으면 비밀번호 없이 열리지만, Cloudflare 터널을 거쳐 온 요청(Cf-Connecting-Ip 헤더)은 막는다.

[/api/chat 가 보내는 NDJSON 이벤트]
  {"thinking": "..."}                     추론 조각 (think=true 일 때)
  {"content": "..."}                      답변 조각
  {"tool_call": {name, arguments, step}}  모델이 도구를 요청함 (step = 몇 번째 모델 호출인지. 같은 단계끼리 묶는 데 씀)
  {"tool_result": {name, error, preview, images, files}}
                                          도구 실행 결과 (글은 앞부분만, images = data URL 목록,
                                          files = uploads/ 에 저장한 파일 {name, original, size})
  {"check": {status, issues}}             답변 점검 : running → ok(통과) · revise(고쳐 씀) · skipped(점검 실패)
                                          revise 뒤에 오는 content 는 고쳐 쓴 답변이다 (화면은 초안을 지우고 새로 그린다)
  {"notice": "..."}                       안내 (예: 지금 모델이 이미지를 볼 수 없어 이미지를 빼고 보냄)
  {"error": "..."}                        오류
  {"done": true, steps, saved, dropped, check_status, prompt_tokens, tokens_per_sec}   끝
                                          dropped = 토큰 예산 때문에 빼고 보낸 옛 메시지 수

[이 파일의 섹션]
  0 import · 1 설정 · 2 데이터 모델 · 3 전역 상태 · 4 대화 기록 DB · 5 MCP 서버 · 6 시스템 프롬프트
  7 토큰 예산 · 8 Ollama 컨텍스트 · 9 서버 시작/종료 · 10 에이전트 루프 (10-1 답변 점검) · 11 API 라우트

[실행 방법]
  pip install -r requirements.txt
  brew install postgresql@17 && brew services start postgresql@17 && createdb chatbot
  ollama pull gemma4:latest          # tools 를 지원하는 모델이어야 한다
  uvicorn agent_main:app --host 127.0.0.1 --port 8000 --reload
  → 브라우저에서 http://127.0.0.1:8000 접속
"""

# ──────────────────────────────────────────────────────────────
# 0. 모듈 import
# ──────────────────────────────────────────────────────────────
import asyncio
import base64
import binascii
import hashlib
import hmac
import io
import json
import logging
import os
import re
import struct
import sys
import time
import zlib
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import asyncpg                                  # PostgreSQL 비동기 드라이버
import httpx                                    # Ollama 호출 (스트리밍)
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from mcp import Client, StdioServerParameters   # MCP 클라이언트 (mcp 2.x)
from mcp_types import (                          # 도구 결과 조각(content block)의 타입들
    AudioContent, BlobResourceContents, EmbeddedResource, ImageContent,
    ResourceLink, TextContent, TextResourceContents,
)

try:                                            # 선택: Ollama 가 못 읽는 이미지 형식(BMP 등)을 PNG 로 바꿀 때만 쓴다
    from PIL import Image as PILImage
except ImportError:
    PILImage = None

from config import BASE_DIR, CONFIG, TOOL_SEP, McpServerConfig, load_mcp_servers, tool_full_name


# 로그 앞에 시각을 붙인다 :  "2026-12-12 14:03:05 INFO:     112.158.x.x:0 - "POST /api/chat ..." 200 OK"
LOG_TIME_FMT = "%Y-%m-%d %H:%M:%S"


def log(*args, **kwargs) -> None:
    """print 와 같지만 앞에 시각을 붙인다 (uvicorn 로그와 같은 모양)."""
    print(time.strftime(LOG_TIME_FMT), *args, **kwargs)


def add_time_to_uvicorn_logs() -> None:
    """uvicorn 이 이미 달아 둔 로그 형식(INFO: ... · 접속 로그) 앞에 %(asctime)s 를 붙인다.
    uvicorn 은 이 파일을 불러오기 전에 로그 설정을 마치므로, 여기서 바꿔도 그대로 적용된다 (--reload 포함)."""
    for name in ("uvicorn", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            old = handler.formatter
            if old is None or "%(asctime)s" in old._fmt:
                continue
            handler.setFormatter(type(old)(fmt="%(asctime)s " + old._fmt, datefmt=LOG_TIME_FMT,
                                           use_colors=getattr(old, "use_colors", None)))


add_time_to_uvicorn_logs()


# ──────────────────────────────────────────────────────────────
# 1. 설정  (값은 config.json · mcp_servers.json 에 있다. 여기서는 짧은 이름만 붙인다)
# ──────────────────────────────────────────────────────────────
OLLAMA = CONFIG.ollama          # url · model · num_ctx · max_history_tokens · 토큰 어림 계수
AGENT = CONFIG.agent            # max_steps · max_tool_chars · tool_preview_chars · blocked_tools
UPLOAD = CONFIG.upload          # dir · doc_ext · max_mb · attach_mark
DB = CONFIG.database            # url · memory_messages · memory_msg_chars

STATIC_DIR = BASE_DIR / "static"
UPLOAD.path.mkdir(exist_ok=True)

SERVERS: dict[str, McpServerConfig] = load_mcp_servers()   # enabled 인 MCP 서버 (파일 순서대로)

# config.json 값을 덮어쓰는 환경변수. 이 앱의 MCP 서버({python} 으로 띄우는 것)에도 넘겨 같은 값을 쓰게 한다
CONFIG_ENV_VARS = ("OLLAMA_URL", "MODEL", "DATABASE_URL")


# ──────────────────────────────────────────────────────────────
# 2. 데이터 모델  (브라우저 → /api/chat 요청 본문)
# ──────────────────────────────────────────────────────────────
class Message(BaseModel):
    role: str                          # "user" | "assistant"
    content: str
    images: list[str] | None = None    # base64 이미지 (접두어 없음, Ollama 형식 그대로)


class ChatRequest(BaseModel):
    messages: list[Message]                               # 지금 대화의 전체 기록
    think: bool = True                                    # 추론 과정 받기
    reflect: bool | None = None                           # 답변 점검 (None → config.json 의 agent.reflect)
    session_id: str | None = Field(None, max_length=64)  # 대화 id (DB 저장용). 없으면 저장 안 함
    switches: dict[str, bool] = {}                        # 서버 이름 → 화면 스위치 켜짐 여부
    sliders: dict[str, int] = {}                          # 서버 이름 → 화면 슬라이더 값


# ──────────────────────────────────────────────────────────────
# 3. 전역 상태  (서버가 켜져 있는 동안 유지. 9. lifespan 에서 채우고 비운다)
# ──────────────────────────────────────────────────────────────
mcp_clients: dict[str, Client] = {}            # 서버 이름 → 연결된 MCP 클라이언트
tool_route: dict[str, tuple[str, str]] = {}    # 모델에게 보인 도구 이름 → (서버 이름, 원래 도구 이름)
ollama_tools: list[dict] = []                  # Ollama "tools" 형식의 전체 도구 목록
db_pool: asyncpg.Pool | None = None            # PostgreSQL 연결 풀 (None 이면 저장 · 참조 기능만 꺼짐)


# ──────────────────────────────────────────────────────────────
# 4. 대화 기록 DB (PostgreSQL)
# ──────────────────────────────────────────────────────────────
DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    id         TEXT PRIMARY KEY,                       -- 브라우저가 대화마다 만든 id
    title      TEXT NOT NULL,                          -- 첫 질문 앞부분
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id         BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    role       TEXT NOT NULL,                          -- 'user' | 'assistant'
    content    TEXT NOT NULL,
    meta       JSONB NOT NULL DEFAULT '{}'::jsonb,     -- 이미지 수, 사용한 도구, 스위치 상태 등
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chat_messages_session_idx ON chat_messages (session_id, id);
CREATE INDEX IF NOT EXISTS chat_messages_created_idx ON chat_messages (created_at DESC);
"""


async def connect_db() -> asyncpg.Pool | None:
    """연결 풀을 만들고 테이블을 준비한다. 실패하면 None (DB 없이도 챗봇은 동작)."""
    try:
        pool = await asyncpg.create_pool(DB.url, min_size=1, max_size=5, timeout=5)
        async with pool.acquire() as conn:
            await conn.execute(DB_SCHEMA)
    except Exception as e:
        log(f"[DB] 연결 실패 → 대화 저장 · 이전 대화 참조 꺼짐: {e!r}")
        return None
    log(f"[DB] PostgreSQL 연결됨: {DB.url}")
    return pool


async def load_memory(exclude_session: str | None) -> str:
    """지금 대화를 뺀 이전 대화 중 최근 memory_messages 개를 '오래된 것 → 최근' 순 글로 만든다."""
    if not db_pool or DB.memory_messages == 0:
        return ""
    # 질문과 답변은 같은 트랜잭션이라 created_at 이 같다 → id 로 순서를 확정한다
    rows = await db_pool.fetch(
        """SELECT m.role, m.content, m.created_at, s.title
             FROM chat_messages m
             JOIN chat_sessions s ON s.id = m.session_id
            WHERE m.session_id IS DISTINCT FROM $1
            ORDER BY m.created_at DESC, m.id DESC
            LIMIT $2""",
        exclude_session, DB.memory_messages,
    )
    if not rows:
        return "(저장된 이전 대화가 없습니다)"

    lines = []
    for r in reversed(rows):
        text = r["content"]
        if len(text) > DB.memory_msg_chars:
            text = text[:DB.memory_msg_chars] + "…"
        who = "사용자" if r["role"] == "user" else "어시스턴트"
        when = r["created_at"].astimezone()                     # 서버 시간대(KST)로
        lines.append(f"[{when:%Y-%m-%d %H:%M} · '{r['title']}' · {who}] {text}")
    return "\n".join(lines)


async def save_turn(req: ChatRequest, answer: str, meta: dict) -> None:
    """마지막 사용자 질문과 최종 답변을 한 트랜잭션으로 저장한다. 실패해도 대화는 계속된다."""
    if not db_pool or not req.session_id or not req.messages:
        return
    user = req.messages[-1]
    # 대화 제목 = 첫 질문 앞 40자 (첨부 목록은 빼고). 이미 있는 대화면 updated_at 만 갱신
    title = (user.content.split(UPLOAD.attach_mark)[0].strip() or "첨부 파일")[:40]
    user_meta = {"images": len(user.images or [])}   # 이미지 자체(base64)는 너무 커서 개수만
    try:
        async with db_pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """INSERT INTO chat_sessions (id, title) VALUES ($1, $2)
                   ON CONFLICT (id) DO UPDATE SET updated_at = now()""",
                req.session_id, title,
            )
            await conn.executemany(
                """INSERT INTO chat_messages (session_id, role, content, meta)
                   VALUES ($1, $2, $3, $4::jsonb)""",
                [(req.session_id, "user", user.content, json.dumps(user_meta)),
                 (req.session_id, "assistant", answer, json.dumps(meta, ensure_ascii=False))],
            )
    except Exception as e:
        log(f"[DB] 저장 실패: {e!r}")


# ──────────────────────────────────────────────────────────────
# 5. MCP 서버  (연결 · 스위치 · 도구 실행)
# ──────────────────────────────────────────────────────────────
def server_params(cfg: McpServerConfig) -> StdioServerParameters:
    """mcp_servers.json 의 항목 → 실행 방법.  {python} · {base} 를 실제 값으로 바꾼다."""
    def fill(s: str) -> str:
        return s.replace("{python}", sys.executable).replace("{base}", str(BASE_DIR))

    env = dict(cfg.env or {})
    if cfg.command == "{python}":           # 이 앱의 서버 : 설정 덮어쓰기 환경변수도 같이 넘긴다
        env |= {k: os.environ[k] for k in CONFIG_ENV_VARS if k in os.environ}
    return StdioServerParameters(command=fill(cfg.command), args=[fill(a) for a in cfg.args],
                                 env=env or None, cwd=str(BASE_DIR))


async def connect_mcp_servers(stack: AsyncExitStack) -> None:
    """SERVERS 에 연결하고, 각 도구를 Ollama 의 tools 형식으로 바꿔 ollama_tools 에 담는다.

    MCP 도구 정의(name, description, input_schema)는 JSON Schema 라서
    Ollama 형식 {"type":"function","function":{name, description, parameters}} 로
    거의 그대로 옮겨 담을 수 있다.  이것이 'MCP 를 붙인다'의 핵심이다.
    연결은 stack 에 등록되어 서버가 꺼질 때 함께 닫힌다.
    """
    for sname, cfg in SERVERS.items():
        try:
            client = await stack.enter_async_context(Client(server_params(cfg)))
            listed = await client.list_tools()
        except Exception as e:                       # 서버 하나가 실패해도 나머지는 계속
            log(f"[MCP] '{sname}' 연결 실패: {e!r}")
            continue

        mcp_clients[sname] = client
        for t in listed.tools:
            fname = tool_full_name(sname, t.name)
            tool_route[fname] = (sname, t.name)
            ollama_tools.append({
                "type": "function",
                "function": {
                    "name": fname,
                    "description": t.description or "",
                    "parameters": t.input_schema or {"type": "object", "properties": {}},
                },
            })
        log(f"[MCP] '{sname}' 연결됨: {[t.name for t in listed.tools]}")


def switch_available(sname: str) -> bool:
    """스위치를 켤 수 있는 상태인지 : 서버가 연결됐고, DB 가 필요하면 DB 도 연결돼 있어야 한다."""
    sw = SERVERS[sname].switch
    if sname not in mcp_clients:
        return False
    return not (sw and sw.requires == "db" and not db_pool)


def server_active(sname: str, req: ChatRequest) -> bool:
    """이 요청에서 서버의 도구를 쓸 수 있는지.  스위치가 있는 서버는 스위치가 켜져 있어야 한다."""
    cfg = SERVERS.get(sname)
    if cfg is None or not switch_available(sname):
        return False
    if cfg.switch is None:
        return True                                   # 스위치 없는 서버 = 늘 켜짐
    return req.switches.get(sname, cfg.switch.default)


def slider_value(sname: str, req: ChatRequest) -> int | None:
    """서버 스위치에 달린 슬라이더 값 (min~max 로 맞춤). 슬라이더가 없으면 None."""
    sw = SERVERS[sname].switch
    if not sw or not sw.slider:
        return None
    return sw.slider.clamp(req.sliders.get(sname))


def tool_enabled(name: str, req: ChatRequest) -> bool:
    route = tool_route.get(name)
    return bool(route) and name not in AGENT.blocked_tools and server_active(route[0], req)


def enabled_tools(req: ChatRequest) -> list[dict]:
    """ollama_tools 중 이 요청에서 켜진 것만. 꺼진 도구는 모델이 존재 자체를 모른다."""
    return [t for t in ollama_tools if tool_enabled(t["function"]["name"], req)]


# ── 5-1. 도구 결과 변환 ──────────────────────────────────────
# MCP 도구 결과는 여러 조각(content block)으로 온다. 조각마다 이렇게 처리한다.
#   TextContent                 글 → 그대로
#   ImageContent                이미지 → role="tool" 메시지의 images 로 모델에 보여 준다
#   EmbeddedResource            결과 안에 담긴 리소스 → 아래 '리소스 내용' 규칙
#   ResourceLink                리소스 주소만 온 것 → 그 서버에서 read_resource 로 읽어 와 같은 규칙
#   AudioContent                모델이 들을 수 없으므로 '오디오가 있었다'는 안내 글만
# 리소스 내용(TextResourceContents / BlobResourceContents)
#   글                          짧으면 그대로, max_tool_chars 보다 길면 문서로 저장 (read_document 로 나눠 읽게)
#   이미지(blob)                이미지와 같게
#   문서(blob, doc_ext 확장자)  uploads/ 에 저장하고 첨부 목록으로 알린다 → 모델이 read_document 로 읽는다
#   그 밖의 blob                종류 · 크기만 안내 글로
OLLAMA_IMAGE_MIME = {"image/png", "image/jpeg", "image/webp", "image/gif"}   # Ollama 가 읽는 이미지 형식
# 확장자를 MIME 으로 알아내지 못할 때 쓰는 표 (doc_ext 에 있는 것만 쓰인다)
DOC_EXT_BY_MIME = {"application/pdf": ".pdf", "text/plain": ".txt", "text/markdown": ".md",
                   "application/json": ".json",
                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx"}


@dataclass
class ToolOutput:
    """도구 실행 결과 하나."""
    text: str = ""                                       # 모델에 넘길 글 (role="tool" 메시지의 content)
    error: bool = False
    images: list[tuple[str, str]] = field(default_factory=list)   # (MIME, base64) → 메시지의 images
    files: list[dict] = field(default_factory=list)      # uploads/ 에 저장한 파일 {name, original, size}


def upload_file_name(original: str, ext: str) -> str:
    """'20261206-193339_원래이름.pdf' 형태의 저장 이름.
    글자 · 숫자 · . - _ 외의 문자는 _ 로 바꿔 경로 탈출(../)과 이상한 문자를 막고,
    앞에 시각을 붙여 같은 이름끼리 덮어쓰지 않게 한다."""
    stem = re.sub(r"[^\w.-]+", "_", Path(original).stem).strip("._")[:60] or "file"
    return f"{datetime.now():%Y%m%d-%H%M%S}_{stem}{ext}"


def save_upload(data: bytes, original: str, ext: str) -> dict:
    """uploads/ 에 파일을 저장하고 {name: 저장 이름, original, size} 를 돌려준다.
    화면 첨부(/api/upload)와 도구 결과의 파일이 함께 쓴다."""
    saved = upload_file_name(original, ext)
    (UPLOAD.path / saved).write_bytes(data)
    return {"name": saved, "original": original, "size": len(data)}


def resource_name(uri: str, mime: str | None) -> tuple[str, str]:
    """리소스 주소에서 (원래 파일 이름, 확장자) 를 만든다. 확장자를 모르면 MIME 으로 짐작한다."""
    name = Path(urlparse(uri).path).name or "resource"
    ext = Path(name).suffix.lower()
    if ext not in UPLOAD.doc_ext:
        ext = DOC_EXT_BY_MIME.get((mime or "").split(";")[0].strip(), "")
        name = Path(name).stem + ext
    return name, ext


def add_image(out: ToolOutput, data_b64: str, mime: str | None, label: str) -> str:
    """이미지를 out.images 에 넣고, 모델에 넘길 짧은 안내 글을 돌려준다.
    Ollama 가 못 읽는 형식(BMP · TIFF 등)은 Pillow 가 있으면 PNG 로 바꾼다."""
    mime = (mime or "").lower()
    if len(out.images) >= AGENT.max_tool_images:
        return f"[{label}: 이미지가 {AGENT.max_tool_images}장을 넘어 생략]"
    try:
        raw = base64.b64decode(data_b64, validate=True)
    except (binascii.Error, ValueError):
        return f"[{label}: 이미지 데이터가 올바른 base64 가 아님]"
    if len(raw) > UPLOAD.max_bytes:
        return f"[{label}: 이미지가 {UPLOAD.max_mb}MB 를 넘어 생략]"
    if mime not in OLLAMA_IMAGE_MIME:
        if PILImage is None:
            return f"[{label}: 모델이 읽을 수 없는 이미지 형식 {mime or '알 수 없음'} (Pillow 를 설치하면 PNG 로 바꿔 넘김)]"
        try:
            buf = io.BytesIO()
            PILImage.open(io.BytesIO(raw)).save(buf, format="PNG")
        except Exception:
            return f"[{label}: 이미지 형식 {mime or '알 수 없음'} 을 읽지 못함]"
        data_b64, mime = base64.b64encode(buf.getvalue()).decode(), "image/png"
    out.images.append((mime, data_b64))
    return f"[{label}: 이미지 {len(out.images)}번째 — 이 메시지에 첨부됨]"


def convert_resource(contents, out: ToolOutput) -> str:
    """리소스 내용 하나(글 또는 blob)를 안내 글로 바꾸고, 이미지 · 파일이면 out 에 담는다."""
    uri, mime = str(contents.uri), contents.mime_type
    label = f"리소스 {uri}"
    if isinstance(contents, TextResourceContents):
        text = contents.text
        if len(text) <= AGENT.max_tool_chars:
            return f"[{label}" + (f" ({mime})" if mime else "") + f"]\n{text}"
        # 길면 문서로 저장 → 모델이 read_document 로 offset 을 옮겨 가며 끝까지 읽을 수 있다
        original, ext = resource_name(uri, mime)
        ext = ext if ext in (".md", ".json", ".txt") else ".txt"
        out.files.append(save_upload(text.encode("utf-8"), Path(original).stem + ext, ext))
        return f"[{label}: 글이 {len(text):,}자로 길어 파일로 저장함 — 아래 첨부 목록 참고]"

    if isinstance(contents, BlobResourceContents):
        if (mime or "").startswith("image/"):
            return add_image(out, contents.blob, mime, label)
        try:
            data = base64.b64decode(contents.blob, validate=True)
        except (binascii.Error, ValueError):
            return f"[{label}: 데이터가 올바른 base64 가 아님]"
        original, ext = resource_name(uri, mime)
        if ext in UPLOAD.doc_ext and len(data) <= UPLOAD.max_bytes:
            out.files.append(save_upload(data, original, ext))
            return f"[{label}: 파일 {original} ({len(data):,}바이트) 을 저장함 — 아래 첨부 목록 참고]"
        return f"[{label}: 읽을 수 없는 파일 ({mime or '종류 모름'}, {len(data):,}바이트)]"

    return f"[{label}: 알 수 없는 리소스 형식]"


async def convert_block(sname: str, block, out: ToolOutput) -> str:
    """도구 결과 조각 하나를 안내 글로 바꾸고, 이미지 · 파일이면 out 에 담는다 (위 표 참고)."""
    if isinstance(block, TextContent):
        return block.text
    if isinstance(block, ImageContent):
        return add_image(out, block.data, block.mime_type, "이미지")
    if isinstance(block, EmbeddedResource):
        return convert_resource(block.resource, out)
    if isinstance(block, ResourceLink):
        title = block.title or block.name
        try:
            read = await mcp_clients[sname].read_resource(str(block.uri))
        except Exception as e:
            return f"[리소스 링크 {title} ({block.uri}): 읽지 못함 — {e!r}]"
        parts = [convert_resource(c, out) for c in read.contents]
        head = f"[리소스 링크 {title}" + (f": {block.description}" if block.description else "") + "]"
        return "\n".join([head, *parts])
    if isinstance(block, AudioContent):
        return f"[오디오 ({block.mime_type}): 이 모델은 소리를 들을 수 없어 생략]"
    return f"[알 수 없는 결과 조각: {type(block).__name__}]"


async def call_mcp_tool(name: str, args, req: ChatRequest) -> ToolOutput:
    """모델이 요청한 도구를 MCP 서버에서 실행하고 결과(글 · 이미지 · 저장한 파일 · 오류 여부)를 돌려준다.

    오류도 예외로 터뜨리지 않고 글로 돌려준다 → 모델이 오류를 읽고 다른 방법을 시도할 수 있다.
    """
    # ① 쓸 수 있는 도구인지 확인 (꺼진 도구를 모델이 지어내서 부르는 경우도 막는다)
    route = tool_route.get(name)
    if not route:
        return ToolOutput(f"'{name}' 라는 도구는 없습니다. 사용 가능: "
                          f"{[t['function']['name'] for t in enabled_tools(req)]}", error=True)
    if name in AGENT.blocked_tools:
        return ToolOutput(f"'{name}' 도구는 관리자가 막아 두었습니다.", error=True)
    if not tool_enabled(name, req):
        return ToolOutput(f"'{name}' 도구는 지금 꺼져 있습니다 (화면의 스위치로 켤 수 있음).", error=True)
    sname, tname = route

    # ② 인자 정리
    if isinstance(args, str):                  # 일부 모델은 인자를 JSON 문자열로 준다
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return ToolOutput("도구 인자가 올바른 JSON 이 아닙니다.", error=True)
    args = dict(args or {})
    slider = SERVERS[sname].switch.slider if SERVERS[sname].switch else None
    if slider and tname == slider.tool:        # 슬라이더에 묶인 인자는 모델이 아니라 화면 값으로 고정
        args[slider.arg] = slider_value(sname, req)

    # ③ 실행
    try:
        result = await mcp_clients[sname].call_tool(tname, args)
    except Exception as e:
        return ToolOutput(f"도구 실행 중 오류: {e!r}", error=True)

    # ④ 결과 조각(글 · 이미지 · 파일 · 리소스)을 모델이 받을 수 있는 모양으로 바꾼다
    out = ToolOutput(error=bool(result.is_error))
    parts: list[str] = []
    for block in result.content:
        parts.append(await convert_block(sname, block, out))
    text = "\n".join(p for p in parts if p)
    if not text and result.structured_content is not None:
        text = json.dumps(result.structured_content, ensure_ascii=False)
    if out.files:                              # 저장한 파일은 사용자 첨부와 같은 목록 모양으로 알려 준다
        text += ("\n\n" if text else "") + UPLOAD.attach_mark + "\n" + "\n".join(
            f"- {f['name']}  (원래 이름: {f['original']})" for f in out.files)
    if len(text) > AGENT.max_tool_chars:
        text = text[:AGENT.max_tool_chars] + f"\n…(이하 {len(text) - AGENT.max_tool_chars}자 생략)"
    if not text:
        text = f"(이미지 {len(out.images)}장)" if out.images else "(결과 없음)"
    out.text = text
    return out


# ──────────────────────────────────────────────────────────────
# 6. 시스템 프롬프트  (config.json 의 기본 + mcp_servers.json 의 서버별 안내)
# ──────────────────────────────────────────────────────────────
def now_text() -> str:
    """서버 시간대의 지금 시각. 예) '2026-12-07 21:55 월요일 (KST)'"""
    t = datetime.now().astimezone()
    return f"{t:%Y-%m-%d %H:%M} {'월화수목금토일'[t.weekday()]}요일 ({t.tzname()})"


def render_prompt(lines: list[str], server: str | None = None) -> str:
    """줄 목록을 이어 붙이고 자리표시자를 채운다.
      {attach_mark} → 첨부 목록 머리말,  {tool:이름} → 그 서버의 전체 도구 이름 (예: docs__read_document)
      {now}         → 이 요청을 받은 시각 (모델이 학습 시점이나 옛 대화의 날짜를 '지금'으로 착각하지 않게)"""
    text = "\n".join(lines).replace("{attach_mark}", UPLOAD.attach_mark)
    if "{now}" in text:
        text = text.replace("{now}", now_text())
    if server:
        text = re.sub(r"\{tool:([\w-]+)\}", lambda m: tool_full_name(server, m.group(1)), text)
    return text


async def build_system_prompt(req: ChatRequest) -> str:
    """기본 프롬프트 + 서버마다 (켜짐 → prompt / 꺼짐·연결 안 됨 → prompt_off) + 이전 대화 기록 + system_tail.

    순서 : 매번 같은 부분을 앞에, 바뀌는 부분(이전 대화 기록 · 요청 시각)을 뒤에 둔다.
    앞부분이 같으면 재사용하는 엔진(llama.cpp 등)에서는 그만큼 계산이 줄어든다 (프롬프트 캐시).
    참고 : 지금 쓰는 Ollama 0.40 MLX 엔진은 '지난 요청을 그대로 늘린 요청'만 재사용한다 (실측).
          한 질문 안의 도구 단계는 빠르지만, 새 질문은 시스템 프롬프트 + 도구 설명(약 4,600토큰)을
          매번 새로 계산해 첫 글자까지 9초쯤 걸린다."""
    parts = [render_prompt(CONFIG.prompts.system)]
    for sname, cfg in SERVERS.items():
        active = server_active(sname, req)
        lines = cfg.prompt if active else (cfg.prompt_off if cfg.switch else [])
        if not lines:
            continue
        part = render_prompt(lines, sname)
        if active and cfg.switch and cfg.switch.inject_memory:     # 최근 대화 기록을 안내 바로 뒤에
            try:
                part += "\n" + await load_memory(req.session_id)
            except Exception as e:
                log(f"[DB] 이전 대화 불러오기 실패: {e!r}")
        parts.append(part)
    if CONFIG.prompts.system_tail:
        parts.append(render_prompt(CONFIG.prompts.system_tail))
    return "\n\n".join(parts)


# ──────────────────────────────────────────────────────────────
# 7. 토큰 예산  (긴 대화는 최근 것부터 max_history_tokens 안에 드는 만큼만 보낸다)
# ──────────────────────────────────────────────────────────────
def estimate_tokens(text: str) -> int:
    """토크나이저 없이 어림한다 : ASCII 는 ascii_chars_per_token 글자당 1토큰, 그 밖(한글 등)은 글자당 계수만큼.
    gemma4 실측으로 일반 글은 실제보다 조금 많게(안전한 쪽으로), JSON · URL 은 조금 적게 나온다."""
    ascii_chars = sum(1 for c in text if c < "\x80")
    return int(ascii_chars / OLLAMA.ascii_chars_per_token
               + (len(text) - ascii_chars) * OLLAMA.non_ascii_tokens_per_char) + 1


def message_tokens(msg: dict) -> int:
    """메시지 하나의 어림 토큰 수 = 본문 + 추론 + 도구 요청 + 이미지 + 역할 표시 몫(4)."""
    tokens = 4 + estimate_tokens(msg.get("content") or "") + estimate_tokens(msg.get("thinking") or "")
    if msg.get("tool_calls"):
        tokens += estimate_tokens(json.dumps(msg["tool_calls"], ensure_ascii=False))
    return tokens + len(msg.get("images") or []) * OLLAMA.image_tokens


def fit_history(conversation: list[dict], turn_start: int) -> tuple[list[dict], int]:
    """대화를 토큰 예산에 맞춘다.  돌려주는 값: (보낼 메시지들, 뺀 옛 메시지 수)

    - conversation[turn_start:] (지금 질문 + 이번 질문에서 오간 도구 호출 · 결과)는 항상 보낸다.
    - 그 앞의 대화는 최근 것부터 거꾸로 더해 가다가 max_history_tokens 를 넘기 직전에서 멈춘다.
    - 잘린 앞부분이 assistant 로 시작하면 맥락이 어색하므로 user 메시지부터 시작하게 한다.
    """
    used = sum(message_tokens(m) for m in conversation[turn_start:])
    start = turn_start
    while start > 0:
        cost = message_tokens(conversation[start - 1])
        if used + cost > OLLAMA.max_history_tokens:
            break
        used += cost
        start -= 1
    while start < turn_start and conversation[start].get("role") != "user":
        start += 1
    return conversation[start:], start


# ──────────────────────────────────────────────────────────────
# 8. Ollama 컨텍스트  (모델이 다른 num_ctx 로 이미 올라가 있으면 요청의 num_ctx 가 무시된다)
# ──────────────────────────────────────────────────────────────
async def loaded_context() -> int | None:
    """지금 메모리에 올라간 모델의 컨텍스트 크기 (안 올라가 있으면 None)."""
    async with httpx.AsyncClient(timeout=5) as client:
        r = await client.get(f"{OLLAMA.url}/api/ps")
    for m in r.json().get("models", []):
        if m.get("name") == OLLAMA.model:
            return m.get("context_length")
    return None


async def ensure_ollama_context() -> None:
    """모델이 config 의 num_ctx 와 다른 크기로 올라가 있으면 내린다 → 다음 질문 때 num_ctx 로 다시 올라온다."""
    try:
        ctx = await loaded_context()
        if ctx and ctx != OLLAMA.num_ctx:
            async with httpx.AsyncClient(timeout=30) as client:
                await client.post(f"{OLLAMA.url}/api/generate", json={"model": OLLAMA.model, "keep_alive": 0})
            log(f"[Ollama] {OLLAMA.model} 컨텍스트 {ctx} → {OLLAMA.num_ctx} 로 바꾸기 위해 모델을 내렸습니다.")
    except httpx.HTTPError as e:
        log(f"[Ollama] 컨텍스트 확인 실패 (Ollama 가 꺼져 있나요?): {e!r}")


# ── 8-1. 모델이 이미지를 정말 보는지 확인 ─────────────────────────
# Ollama 의 capabilities 에 'vision' 이 있어도 실제로는 이미지를 버리는 모델이 있다
# (예: 비전 부분이 빠진 MLX 변환 모델). 이런 모델에 이미지를 보내면 오류 없이 내용을 지어낸다.
# → 처음 이미지가 들어올 때 단색 이미지 두 장으로 시험해 보고, 결과를 모델 이름별로 기억한다.
VISION_PROBES = (((220, 30, 30), "red"), ((30, 60, 220), "blue"))   # (RGB, 정답) — 둘 다 맞혀야 통과
vision_cache: dict[str, bool] = {}
vision_lock = asyncio.Lock()


def solid_png_b64(rgb: tuple[int, int, int], size: int = 64) -> str:
    """한 가지 색으로 채운 PNG (base64). Pillow 없이 표준 라이브러리로 만든다."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\x00" + bytes(rgb) * size for _ in range(size))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return base64.b64encode(png).decode()


async def model_sees_images(client: httpx.AsyncClient) -> bool:
    """지금 모델(OLLAMA.model)이 이미지를 실제로 보는지. 처음 한 번만 시험하고 기억한다."""
    async with vision_lock:
        if OLLAMA.model in vision_cache:
            return vision_cache[OLLAMA.model]
        try:
            r = await client.post(f"{OLLAMA.url}/api/show", json={"model": OLLAMA.model})
            ok = "vision" in (r.json().get("capabilities") or [])
            for rgb, color in VISION_PROBES if ok else ():
                r = await client.post(f"{OLLAMA.url}/api/chat", json={
                    "model": OLLAMA.model, "stream": False, "think": False,
                    "options": {"num_ctx": OLLAMA.num_ctx, "temperature": 0},
                    "messages": [{"role": "user", "images": [solid_png_b64(rgb)],
                                  "content": "What single color fills this image? Answer with one English word."}]})
                reply = r.json().get("message", {}).get("content", "").lower()
                if color not in reply:
                    log(f"[이미지] 시험 실패: {color} 이미지에 '{reply.strip()[:40]}' 라고 답함")
                    ok = False
                    break
        except (httpx.HTTPError, ValueError) as e:
            log(f"[이미지] 시험 실패, 이번에는 이미지를 그대로 보냅니다: {e!r}")
            return True                              # 시험을 못 했을 때는 막지 않는다 (기억하지 않음)
        vision_cache[OLLAMA.model] = ok
        log(f"[이미지] {OLLAMA.model} : 이미지를 {'볼 수 있음' if ok else '볼 수 없음 → 이미지를 빼고 보냅니다'}")
        return ok


def no_vision_note(count: int) -> str:
    """이미지를 볼 수 없는 모델에 이미지 대신 넣는 안내."""
    return (f"[이미지 {count}장이 첨부되었지만, 지금 모델({OLLAMA.model})은 이미지를 볼 수 없어 전달되지 않았습니다. "
            "이미지 내용을 추측하거나 지어내지 말고, 이미지를 볼 수 없다고 솔직히 말하세요.]")


def strip_images(msg: dict) -> dict:
    """메시지에서 images 를 빼고 그 자리에 안내 글을 붙인다."""
    images = msg.pop("images", None)
    if images:
        msg["content"] = ((msg.get("content") or "") + "\n\n" + no_vision_note(len(images))).strip()
    return msg


# ──────────────────────────────────────────────────────────────
# 9. 서버 시작 / 종료
# ──────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(_app: FastAPI):
    """켜질 때: ① DB 연결 ② Ollama 컨텍스트 확인 ③ MCP 서버 연결.  꺼질 때: 모두 닫고 비운다.
    (_app : FastAPI 가 넘겨주지만 여기서는 쓰지 않는다)"""
    global db_pool
    db_pool = await connect_db()
    await ensure_ollama_context()
    async with AsyncExitStack() as stack:
        await connect_mcp_servers(stack)
        yield                                        # ← 이 동안 서버가 요청을 받는다
    mcp_clients.clear(); tool_route.clear(); ollama_tools.clear()
    if db_pool:
        await db_pool.close()


app = FastAPI(title=OLLAMA.model, lifespan=lifespan)


# ── 11-0. 로그인 (접속 비밀번호) ────────────────────────────────
# Cloudflare Quick Tunnel 로 밖에 열면 주소를 아는 누구나 들어올 수 있다 → 앱이 직접 비밀번호를 묻는다.
#   비밀번호 : APP_PASSWORD 환경변수 → 없으면 .env 파일의 APP_PASSWORD=...
#   로그인하면 쿠키(비밀번호로 만든 HMAC)를 30일 동안 준다. 비밀번호를 바꾸면 모두 다시 로그인해야 한다.
#   로그인 실패는 접속 IP 별로 LOGIN_MAX_FAILS 번까지 (LOGIN_WINDOW 초 동안) → 비밀번호 무작위 대입을 늦춘다.
AUTH_COOKIE = "chat_auth"
AUTH_MAX_AGE = 30 * 24 * 3600
LOGIN_MAX_FAILS, LOGIN_WINDOW = 5, 600
AUTH_OPEN_PATHS = {"/login", "/logout"}
login_fails: dict[str, list[float]] = {}     # IP → 최근 실패 시각들


def read_app_password() -> str:
    if os.getenv("APP_PASSWORD"):
        return os.environ["APP_PASSWORD"]
    env_file = Path(__file__).parent / ".env"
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


@app.middleware("http")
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


@app.get("/login", response_class=HTMLResponse)
async def login_form(request: Request):
    if not APP_PASSWORD or is_logged_in(request):
        return RedirectResponse("/", 303)
    return login_page()


@app.post("/login")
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


@app.get("/logout")
async def logout():
    resp = RedirectResponse("/login", 303)
    resp.delete_cookie(AUTH_COOKIE)
    return resp


# ──────────────────────────────────────────────────────────────
# 10. 에이전트 루프  (이 파일의 핵심)
# ──────────────────────────────────────────────────────────────
def to_ndjson(data: dict) -> str:
    """dict → NDJSON 한 줄."""
    return json.dumps(data, ensure_ascii=False) + "\n"


HEARTBEAT_SEC = 5   # 이만큼 보낼 것이 없으면 빈 줄을 보낸다


async def with_heartbeat(stream: AsyncIterator[str], interval: float = HEARTBEAT_SEC) -> AsyncIterator[str]:
    """stream 이 interval 초 동안 아무것도 내지 않으면 빈 줄("\n")을 끼워 보낸다.
    모델이 긴 프롬프트를 읽거나 도구 · 점검이 오래 걸리는 동안 연결이 조용하면
    공유기 포트포워딩 · 모바일망 · 모바일 브라우저가 연결을 끊는다 → 화면에 'network error'.
    화면(readNdjson)은 빈 줄을 건너뛰므로 다른 처리는 필요 없다.
    (asyncio.wait 로 기다린다. wait_for 는 시간이 지나면 진행 중인 단계를 취소해 버린다)"""
    it = stream.__aiter__()
    pending: asyncio.Task | None = None
    started, sent, finished = asyncio.get_running_loop().time(), 0, False
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(it.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=interval)
            if not done:
                yield "\n"
                continue
            task, pending = pending, None
            try:
                chunk = task.result()
            except StopAsyncIteration:
                finished = True
                return
            sent += len(chunk.encode())
            yield chunk
    finally:
        if not finished:   # 끝까지 보내기 전에 연결이 끊김 → 언제 · 얼마나 보냈는지 남긴다 (원인 찾기용)
            elapsed = asyncio.get_running_loop().time() - started
            log(f"[chat] 연결 끊김: {elapsed:.0f}초 뒤, {sent:,} bytes 보낸 상태", flush=True)
        # 브라우저가 연결을 끊은 경우 : 기다리던 단계를 취소하고 생성기를 닫는다 (Ollama 호출도 함께 정리된다)
        if pending is not None and not pending.done():
            pending.cancel()
            try:
                await pending
            except (asyncio.CancelledError, StopAsyncIteration):
                pass
        await stream.aclose()


def build_payload(messages: list[dict], req: ChatRequest) -> dict:
    """Ollama /api/chat 요청 본문.  켜진 도구만 tools 로 넣고, 컨텍스트 크기를 지정한다."""
    payload = {"model": OLLAMA.model, "messages": messages, "stream": True, "think": req.think,
               "options": {"num_ctx": OLLAMA.num_ctx}}
    tools = enabled_tools(req)
    if tools:
        payload["tools"] = tools
    return payload


def turn_meta(req: ChatRequest, steps: int, used_tools: list[str], dropped: int, check: dict | None) -> dict:
    """DB 에 답변과 함께 저장할 부가 정보."""
    return {"steps": steps, "tools": used_tools, "dropped": dropped, "check": check,
            "switches": {s: server_active(s, req) for s, c in SERVERS.items() if c.switch},
            "sliders": {s: v for s in SERVERS if (v := slider_value(s, req)) is not None}}


def done_event(steps: int, stats: dict, saved: bool, dropped: int, check: dict | None) -> dict:
    """마지막 NDJSON 이벤트. Ollama 의 마지막 조각(stats)으로 실제 입력 토큰 수와 초당 토큰 수를 낸다.
    check_status = 점검 결과 (ok · revise · skipped, 점검을 안 했으면 없음)."""
    done = {"done": True, "steps": steps, "saved": saved, "dropped": dropped}
    if check:
        done["check_status"] = check["status"]
    if stats.get("prompt_eval_count"):
        done["prompt_tokens"] = stats["prompt_eval_count"]
    count, duration = stats.get("eval_count"), stats.get("eval_duration")   # duration 단위: ns
    if count and duration:
        done["tokens_per_sec"] = round(count / duration * 1e9, 1)
    return done


# ── 10-1. 답변 점검 (ReAct 의 마지막 확인 : Reflection) ─────────────
# 최종 답변 초안이 나오면, 같은 모델에게 '점검자' 역할로 한 번 더 묻는다.
#   입력  : 질문 · 이번 질문에서 받은 도구 결과 · 답변 초안 (+ 바로 앞 대화 몇 개)
#   출력  : {"issues": "문제 설명 (없으면 빈 글)", "ok": true/false}  ← Ollama 의 format(JSON 스키마)으로 강제
#   issues 를 먼저 쓰게 해야 '문제를 적어 놓고 ok=true' 같은 모순이 줄어든다 (gemma4 실측)
# 문제가 있으면 그 내용을 붙여 에이전트 루프를 이어 간다 → 모델이 필요하면 도구를 더 쓰고 답을 고쳐 쓴다.
CHECK_SCHEMA = {
    "type": "object",
    "properties": {"issues": {"type": "string", "description": "고쳐야 할 문제. 없으면 빈 문자열"},
                   "ok": {"type": "boolean"}},
    "required": ["issues", "ok"],
}


def check_enabled(req: ChatRequest) -> bool:
    """이 요청에서 답변 점검을 할지. 화면 체크박스 값이 없으면 config.json 의 agent.reflect."""
    return AGENT.reflect if req.reflect is None else req.reflect


def check_input(conversation: list[dict], turn_start: int, draft: str) -> str:
    """점검자에게 줄 글 : [이전 대화] · [질문] · [도구 결과] · [답변 초안]."""
    def clip(text: str, n: int) -> str:
        return text if len(text) <= n else text[:n] + f"…(이하 {len(text) - n}자 생략)"

    before = conversation[max(turn_start - 4, 0):turn_start]          # 지금 질문 바로 앞의 대화 4개까지
    question = conversation[turn_start]
    tools = [m for m in conversation[turn_start + 1:] if m["role"] == "tool"]
    parts = []
    if before:
        parts.append("[이전 대화]\n" + "\n".join(
            f"{'사용자' if m['role'] == 'user' else '어시스턴트'}: {clip(m.get('content') or '', 500)}" for m in before))
    parts.append("[질문]\n" + question.get("content", "")
                 + (f"\n(사용자가 이미지 {len(question['images'])}장을 함께 보냄 — 이 메시지에 첨부됨)" if question.get("images") else ""))
    parts.append("[도구 결과]\n" + ("\n\n".join(
        f"- {m['tool_name']}:\n{clip(m['content'], AGENT.check_tool_chars)}" for m in tools) or "(이번 질문에서 부른 도구 없음)"))
    parts.append("[답변 초안]\n" + draft)
    return "\n\n".join(parts)


def check_images(conversation: list[dict], turn_start: int) -> list[str]:
    """점검자에게도 보여 줄 이미지 : 이번 질문과 이번 질문의 도구 결과에 붙은 이미지.
    (점검자가 이미지를 못 보면 '답변자도 못 봤다'고 잘못 판단해 멀쩡한 답을 고치게 만든다)"""
    return [img for m in conversation[turn_start:] if m["role"] in ("user", "tool") for img in m.get("images") or []]


async def check_answer(client: httpx.AsyncClient, req: ChatRequest,
                       conversation: list[dict], turn_start: int, draft: str) -> dict:
    """답변 초안을 점검한다.  돌려주는 값: {"status": "ok" | "revise" | "skipped", "issues": "..."}
    점검이 실패하면(연결 · 형식 오류) 초안을 그대로 쓰도록 skipped 를 돌려준다."""
    tool_list = "\n".join(f"- {t['function']['name']}: {t['function']['description'].splitlines()[0]}"
                          for t in enabled_tools(req)) or "(없음)"
    system = render_prompt(CONFIG.prompts.check).replace("{tools}", tool_list)
    user = {"role": "user", "content": check_input(conversation, turn_start, draft)}
    if images := check_images(conversation, turn_start):
        user["images"] = images
    payload = {"model": OLLAMA.model, "stream": False, "think": False, "format": CHECK_SCHEMA,
               "options": {"num_ctx": OLLAMA.num_ctx, "temperature": 0},
               "messages": [{"role": "system", "content": system}, user]}
    try:
        resp = await client.post(f"{OLLAMA.url}/api/chat", json=payload)
        resp.raise_for_status()
        verdict = json.loads(resp.json()["message"]["content"])
        issues = str(verdict.get("issues") or "").strip()
    except Exception as e:
        log(f"[점검] 실패, 초안을 그대로 씁니다: {e!r}")
        return {"status": "skipped", "issues": ""}
    if issues.lower() in ("none", "없음", "-"):                    # '문제 없음'을 글로 적는 경우
        issues = ""
    if verdict.get("ok") and not issues:                          # 문제를 적었으면 ok 라고 해도 고친다
        return {"status": "ok", "issues": ""}
    return {"status": "revise", "issues": issues or "점검자가 문제가 있다고 판단함 (내용 없음)"}


async def stream_agent(req: ChatRequest) -> AsyncIterator[str]:
    """ReAct 루프 : 모델이 도구를 요청하지 않을 때까지 '생각 → 행동(도구) → 관찰(결과)'을 반복하고,
    마지막에 답변을 한 번 점검한 뒤 NDJSON 으로 흘려보낸다.

    한 바퀴(step)의 흐름
      ① 대화를 토큰 예산에 맞춰 자르고, 켜진 tools 와 함께 Ollama 에 보낸다 (스트리밍)
         thinking / content 조각은 받는 즉시 브라우저로 흘려보내고, tool_calls 는 모아 둔다
      ② 도구 요청이 없으면 → 답변 초안
           - 비어 있으면 '이어서 답하라'를 붙여 한 번 다시 부른다
           - 점검이 켜져 있으면 점검(10-1). 문제가 있으면 문제를 붙여 ①로 (한 질문에 점검은 한 번)
           - 통과하면 DB 에 저장하고 done 을 보낸 뒤 끝
      ③ 도구 요청이 있으면 → [생각] 이 단계에서 모델이 쓴 글(과 추론)
                              [행동] MCP 로 도구 실행
                              [관찰] 결과를 role="tool" 메시지로 붙여 ①로 돌아간다
         (결과에 이미지가 있으면 그 메시지의 images 로 함께 보낸다 → 모델이 이미지를 본다)
    """
    system = {"role": "system", "content": await build_system_prompt(req)}
    conversation = [m.model_dump(exclude_none=True) for m in req.messages]
    turn_start = max(len(conversation) - 1, 0)     # 지금 질문의 위치 (이 뒤로 도구 메시지가 붙는다)

    answer = ""                     # 최종 답변 (DB 저장용). 도구를 부른 단계의 글은 '생각'이라 넣지 않는다
    draft = ""                      # 점검에서 고치라고 한 처음 답변 (고친 답이 안 나오면 이것을 쓴다)
    check: dict | None = None       # 점검 결과 {"status", "issues"} (점검을 안 했으면 None)
    used_tools: list[str] = []      # 이번 질문에서 부른 도구 이름 (DB 저장용)
    dropped = 0                     # 토큰 예산 때문에 빼고 보낸 옛 메시지 수
    retried_empty = False           # 빈 답 때문에 다시 부른 적이 있는지 (한 번만 다시 부른다)
    can_save = bool(db_pool and req.session_id)
    sees_images: bool | None = None # 모델이 이미지를 보는지 (이미지가 처음 나올 때 확인한다)

    try:
        async with httpx.AsyncClient(timeout=None) as client:
            # 이미지를 볼 수 없는 모델이면 이미지를 빼고 '볼 수 없다'는 안내를 넣는다 → 내용을 지어내지 않게
            if any(m.get("images") for m in conversation):
                sees_images = await model_sees_images(client)
                if not sees_images:
                    conversation = [strip_images(m) for m in conversation]
                    yield to_ndjson({"notice": f"지금 모델({OLLAMA.model})은 이미지를 볼 수 없어 이미지를 빼고 보냈습니다. "
                                               "이미지를 보려면 config.json 의 ollama.model 을 비전 모델로 바꾸세요."})
            for step in range(1, AGENT.max_steps + 1):
                # ① 모델 호출 ------------------------------------------------
                history, dropped = fit_history(conversation, turn_start)
                thinking, content, tool_calls, stats = "", "", [], {}
                async with client.stream(
                    "POST", f"{OLLAMA.url}/api/chat", json=build_payload([system] + history, req),
                ) as resp:
                    if resp.status_code != 200:
                        detail = (await resp.aread()).decode(errors="replace")
                        yield to_ndjson({"error": f"Ollama 오류 {resp.status_code}: {detail}"})
                        return

                    async for line in resp.aiter_lines():
                        if not line:
                            continue
                        chunk = json.loads(line)
                        msg = chunk.get("message", {})
                        out = {}
                        if msg.get("thinking"):
                            thinking += msg["thinking"]
                            out["thinking"] = msg["thinking"]
                        if msg.get("content"):
                            content += msg["content"]
                            out["content"] = msg["content"]
                        if msg.get("tool_calls"):
                            tool_calls.extend(msg["tool_calls"])
                        if out:
                            yield to_ndjson(out)
                        if chunk.get("done"):
                            stats = chunk

                # ② 답변 초안 ------------------------------------------------
                if not tool_calls:
                    # gemma4 는 도구 결과를 받은 뒤 가끔 빈 답을 내고 끝난다 → '이어서 답하라'는 말을 붙여 한 번만 다시 부른다
                    # (같은 대화를 그대로 다시 보내면 또 빈 답이 나오기 쉽다. 이 말은 이번 질문 안에서만 쓰이고 DB 에는 저장되지 않는다)
                    if not content.strip() and not retried_empty and step < AGENT.max_steps:
                        retried_empty = True
                        conversation.append({"role": "user", "content": CONFIG.prompts.empty_retry})
                        continue

                    # 점검 : 한 질문에 한 번만. 고칠 점이 있으면 그 내용을 붙여 루프를 이어 간다
                    if content.strip() and check is None and check_enabled(req) and step < AGENT.max_steps:
                        yield to_ndjson({"check": {"status": "running"}})
                        check = await check_answer(client, req, conversation, turn_start, content)
                        yield to_ndjson({"check": check})
                        if check["status"] == "revise":
                            draft = content
                            conversation.append({"role": "assistant", "content": content})
                            conversation.append({"role": "user", "content":
                                                 CONFIG.prompts.check_retry.replace("{issues}", check["issues"])})
                            continue

                    answer = content
                    await save_turn(req, answer, turn_meta(req, step, used_tools, dropped, check))
                    yield to_ndjson(done_event(step, stats, can_save, dropped, check))
                    return

                # ③ 생각 → 행동 → 관찰 ----------------------------------------
                # 모델의 '도구 요청'과 그때 쓴 글(생각)도 기록에 남겨야 다음 호출에서 맥락이 이어진다
                conversation.append({"role": "assistant", "content": content,
                                     "thinking": thinking, "tool_calls": tool_calls})
                for tc in tool_calls:
                    fn = tc.get("function", {})
                    name, args = fn.get("name", ""), fn.get("arguments", {})
                    # step : 화면이 같은 단계의 도구들을 한 항목으로 묶는 데 쓴다
                    yield to_ndjson({"tool_call": {"name": name, "arguments": args, "step": step}})
                    used_tools.append(name)

                    result = await call_mcp_tool(name, args, req)
                    yield to_ndjson({"tool_result": {
                        "name": name, "error": result.error,
                        "preview": result.text[:AGENT.tool_preview_chars],
                        "images": [f"data:{mime};base64,{b64}" for mime, b64 in result.images],
                        "files": result.files,
                    }})
                    tool_msg = {"role": "tool", "tool_name": name, "content": result.text}
                    if result.images:
                        tool_msg["images"] = [b64 for _, b64 in result.images]
                        if sees_images is None:
                            sees_images = await model_sees_images(client)
                        if not sees_images:
                            strip_images(tool_msg)
                    conversation.append(tool_msg)

            # max_steps 를 다 쓰도록 최종 답변이 나오지 않은 경우 (점검 뒤 고친 답이 안 나왔으면 처음 답변을 남긴다)
            yield to_ndjson({"error": f"도구 호출이 {AGENT.max_steps}번을 넘어 멈췄습니다."})
            answer = answer or draft
            if answer:
                await save_turn(req, answer, turn_meta(req, AGENT.max_steps, used_tools, dropped, check))
            yield to_ndjson(done_event(AGENT.max_steps, {}, can_save and bool(answer), dropped, check))

    except httpx.ConnectError:
        yield to_ndjson({"error": "Ollama 서버에 연결할 수 없습니다. 'ollama serve'로 실행했는지 확인하세요."})



# ──────────────────────────────────────────────────────────────
# 11. API 라우트
# ──────────────────────────────────────────────────────────────
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")   # style.css · app.js


def render_index() -> str:
    """static/index.html 의 자리표시자를 채운다.
      __MODEL__   → 모델 이름
      __VERSION__ → style.css · app.js 중 가장 최근 수정 시각
                    (파일을 고치면 주소의 ?v= 가 바뀌어 브라우저가 옛 캐시를 쓰지 않는다)
    요청마다 파일을 읽으므로 화면 파일을 고치면 서버 재시작 없이 새로고침만으로 반영된다."""
    version = int(max((STATIC_DIR / f).stat().st_mtime for f in ("style.css", "app.js")))
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return html.replace("__MODEL__", OLLAMA.model).replace("__VERSION__", str(version))


@app.get("/", response_class=HTMLResponse)
async def index():
    # index.html 자체는 캐시하지 않게 해야 ?v= 가 바뀐 새 주소를 브라우저가 받아 간다
    return HTMLResponse(render_index(), headers={"Cache-Control": "no-cache"})


@app.get("/api/config")
async def ui_config():
    """화면이 시작할 때 받아 가는 설정. 스위치 목록은 mcp_servers.json 에서 만들어진다."""
    switches = []
    for sname, cfg in SERVERS.items():
        sw = cfg.switch
        if not sw:
            continue
        switches.append({
            "id": sname, "label": sw.label, "placement": sw.placement, "default": sw.default,
            "title": sw.title, "card_title": sw.card_title or sw.label, "description": sw.description or sw.label,
            "requires": sw.requires, "available": switch_available(sname),
            "slider": sw.slider.model_dump(include={"label", "min", "max", "default"}) if sw.slider else None,
        })
    return {"model": OLLAMA.model, "attach_mark": UPLOAD.attach_mark, "doc_ext": UPLOAD.doc_ext,
            "reflect": AGENT.reflect,
            "db_available": bool(db_pool), "switches": switches}


@app.post("/api/chat")
async def chat(req: ChatRequest):
    return StreamingResponse(with_heartbeat(stream_agent(req)), media_type="application/x-ndjson")


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)):
    """첨부 문서를 uploads/ 에 저장하고, 모델이 read_document 에 넘길 파일 이름을 돌려준다."""
    original = Path(file.filename or "file").name
    ext = Path(original).suffix.lower()
    if ext not in UPLOAD.doc_ext:
        raise HTTPException(400, f"지원하지 않는 형식입니다. 가능: {sorted(UPLOAD.doc_ext)}")

    data = await file.read(UPLOAD.max_bytes + 1)     # 한도보다 1바이트 더 읽어 초과 여부를 안다
    if len(data) > UPLOAD.max_bytes:
        raise HTTPException(413, f"파일이 {UPLOAD.max_mb}MB 를 넘습니다.")

    return save_upload(data, original, ext)


@app.get("/api/db/status")
async def db_status():
    """첫 화면의 DB 카드에 보여 줄 상태."""
    if not db_pool:
        return {"available": False}
    row = await db_pool.fetchrow(
        """SELECT (SELECT count(*)        FROM chat_sessions) AS sessions,
                  (SELECT count(*)        FROM chat_messages) AS messages,
                  (SELECT max(created_at) FROM chat_messages) AS last_at"""
    )
    return {"available": True, "sessions": row["sessions"], "messages": row["messages"],
            "last_at": row["last_at"].isoformat() if row["last_at"] else None}


@app.get("/api/tools")
async def tools():
    """연결된 MCP 서버와 도구 전체 목록 (Ollama 에 넘기는 모양 그대로)."""
    return {"servers": list(mcp_clients), "separator": TOOL_SEP, "tools": ollama_tools}


@app.get("/api/health")
async def health():
    """Ollama 연결 · 모델 설치 여부 · 컨텍스트 크기 · MCP 도구 수 · DB 연결 상태."""
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.get(f"{OLLAMA.url}/api/tags")
            models = [m["name"] for m in r.json().get("models", [])]
        loaded = await loaded_context()
    except httpx.HTTPError as e:
        return JSONResponse({"ollama": "unreachable", "error": str(e)}, status_code=503)
    return {"ollama": "ok", "model": OLLAMA.model, "model_installed": OLLAMA.model in models,
            "num_ctx": OLLAMA.num_ctx, "loaded_context": loaded,
            "max_history_tokens": OLLAMA.max_history_tokens,
            "mcp_servers": list(mcp_clients), "tool_count": len(ollama_tools),
            "database": "ok" if db_pool else "unavailable"}
