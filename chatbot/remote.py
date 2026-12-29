"""'/file' 과 '/remote-control' : 소유자가 챗봇 화면에서 자기 컴퓨터의 파일을 보고 고친다.

- Google 계정으로 로그인한 소유자만 쓴다. 앱 비밀번호 로그인도 '소유자'지만 여기서는 받지 않는다.
- agent.py 와 따로 돈다. 파일 도구와 검사(Ruff · 시험)만 주고 웹 · 노트 같은 다른 도구는 주지 않는다 (파일 내용이 밖으로 새지 않게).
- 고친 내용은 화면에서 '적용'을 눌러야 저장한다 (local_files.py).
- 대화 · 파일 내용은 DB 에 저장하지 않는다. 외부 모델을 고르면 읽은 파일 내용이 그 회사(OpenAI · Anthropic)로 간다.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from chatbot import auth, external, local_files, models, ollama
from chatbot.auth import User, current_user
from chatbot.jobs import Job, jobs
from chatbot.local_files import LOCAL, LocalError, Workspace, changes
from chatbot.log import log
from chatbot.schema import Message
from chatbot.stream import to_ndjson, with_heartbeat
from chatbot.tokens import fit_messages, message_tokens, room_for_messages
from config import CONFIG

JOB_USER = "local"          # jobs 에서 보통 답변과 나누는 이름 (이어 받기 · 중지도 이 파일의 주소로만 한다)
HISTORY = 19                # 모델에게 보내는 최근 메시지 수


def allowed(user: User | None) -> bool:
    """이 사용자가 파일 명령을 쓸 수 있는지."""
    return bool(LOCAL.enabled and user and user.is_owner and user.email and user.email.lower() == auth.OWNER_EMAIL)


def google_owner(user: User | None = Depends(current_user)) -> User:
    if not allowed(user):
        raise HTTPException(403, "Google 계정으로 로그인한 소유자만 쓸 수 있습니다.")
    return user


router = APIRouter(prefix="/api/local", dependencies=[Depends(google_owner)])


class PathRequest(BaseModel):
    path: str = Field("", max_length=2000)


class LocalChat(BaseModel):
    messages: list[Message]
    model: str = Field(CONFIG.ollama.model, max_length=200)
    think: bool = False
    folder: str = Field("", max_length=2000)           # 작업 폴더 (local.root 기준)
    request_id: str | None = Field(None, max_length=64)


def work_folder(text: str) -> Path:
    folder = local_files.resolve(text)
    if not folder.is_dir():
        raise LocalError(f"폴더가 아닙니다: {text}")
    return folder


def answer_or_400(do, *args):
    try:
        return do(*args)
    except LocalError as e:
        raise HTTPException(400, str(e)) from e


# ── 주소 ─────────────────────────────────────────────────────
@router.post("/file")
def view_file(req: PathRequest) -> dict:
    """/file : 폴더 목록이나 파일 내용."""
    return answer_or_400(local_files.view, req.path)


@router.post("/folder")
def choose_folder(req: PathRequest) -> dict:
    """/remote-control 의 작업 폴더를 확인한다."""
    folder = answer_or_400(work_folder, req.path)
    return {"folder": local_files.show(folder), "full": str(folder)}


@router.post("/changes/{change_id}/apply")
def apply_change(change_id: str) -> dict:
    message = answer_or_400(changes.apply, change_id)
    log(f"[원격] 적용: {changes.get(change_id).path}")
    return {"message": message}


@router.post("/changes/{change_id}/undo")
def undo_change(change_id: str) -> dict:
    message = answer_or_400(changes.undo, change_id)
    log(f"[원격] 되돌림: {changes.get(change_id).path}")
    return {"message": message}


def follow(job: Job, after: int = 0) -> StreamingResponse:
    return StreamingResponse(with_heartbeat(job.follow(after)), media_type="application/x-ndjson")


@router.post("/chat")
async def chat(req: LocalChat, user: User = Depends(google_owner)) -> StreamingResponse:
    """원격 제어 질문에 답하는 작업을 시작하고 따라 읽는다."""
    if not await models.is_usable(req.model, user.id):
        raise HTTPException(400, "지금 쓸 수 없는 모델입니다. 페이지를 새로고침한 뒤 다시 골라 주세요.")
    if not external.is_external(req.model) and not models.can(req.model, "tools"):
        raise HTTPException(400, "이 모델은 도구를 쓰지 못합니다. 다른 모델을 골라 주세요.")
    folder = answer_or_400(work_folder, req.folder)
    job = jobs.start(JOB_USER, req.request_id or uuid4().hex, lambda: stream(req, user, folder))
    if job is None:
        raise HTTPException(429, "이전 답변을 아직 만드는 중입니다. 잠시 뒤에 다시 보내 주세요.")
    return follow(job)


@router.get("/chat/{request_id}")
async def resume(request_id: str, after: int = 0) -> StreamingResponse:
    job = jobs.get(JOB_USER, request_id)
    if job is None:
        raise HTTPException(404, "이어 받을 답변이 없습니다.")
    return follow(job, after)


@router.post("/chat/{request_id}/cancel")
async def cancel(request_id: str) -> dict:
    jobs.cancel(JOB_USER, request_id)
    return {"ok": True}


# ── 답변 만들기 ───────────────────────────────────────────────
async def stream(req: LocalChat, user: User, folder: Path) -> AsyncIterator[str]:
    try:
        async with httpx.AsyncClient(timeout=ollama.TIMEOUT) as client:
            async for event in run(req, user, folder, client):
                yield to_ndjson(event)
    except (ollama.OllamaError, external.ExternalError) as e:
        yield to_ndjson({"error": str(e)})
    except Exception as e:
        log(f"[원격] 오류: {e!r}")
        yield to_ndjson({"error": "원격 제어 중에 오류가 났습니다. 서버의 터미널을 확인해 주세요."})


def model_reply(req: LocalChat, user: User, client: httpx.AsyncClient, messages: list[dict],
                tools: list[dict]) -> AsyncIterator[dict]:
    """고른 모델을 부른다."""
    if external.is_external(req.model):
        if not external.allowed(user.id, req.model):
            raise external.ExternalError("외부 모델을 쓸 수 없습니다.")
        return external.chat_stream(client, req.model, messages, tools, req.think)
    think = req.think and models.can(req.model, "thinking")
    return ollama.chat_stream(client, req.model, messages, tools, think)


async def context_size(model: str, client: httpx.AsyncClient) -> int:
    """이 모델에 한 번에 보낼 수 있는 토큰 수."""
    return spec.context if (spec := external.find(model)) else await models.context(client, model)


async def run(req: LocalChat, user: User, folder: Path, client: httpx.AsyncClient) -> AsyncIterator[dict]:
    """모델 호출 → 파일 도구 → 다시 호출. 도구를 부르지 않으면 끝.

    Yields:
        화면에 보낼 이벤트 (/api/chat 과 같은 모양 + {"proposal": 적용을 기다리는 수정}).
    """
    workspace = Workspace(folder)
    system = "\n".join(LOCAL.prompt).replace("{folder}", str(folder))
    messages = [{"role": m.role, "content": m.content} for m in req.messages[-HISTORY:]]
    turn_start = max(len(messages) - 1, 0)                          # 이번 질문이 시작하는 자리
    context = await context_size(req.model, client)
    steps, last, dropped = 0, {}, 0
    for steps in range(1, LOCAL.max_steps + 1):
        content, thinking, calls = "", "", []
        tools = workspace.tools if steps < LOCAL.max_steps else []   # 마지막 한 번은 도구 없이 마무리
        # 파일을 많이 읽으면 넘친다 → 앞에서 읽은 내용부터 줄여 보낸다 (외부 모델은 넘치면 요금도 더 비싸진다)
        room = room_for_messages(system, tools, context)
        fitted, dropped = fit_messages(messages, turn_start, room)
        if sum(map(message_tokens, fitted)) > room:
            yield {"error": "한 번에 보낼 수 있는 양을 넘었습니다. 파일이나 폴더를 좁혀 다시 질문해 주세요."}
            return
        sent = [{"role": "system", "content": system}, *fitted]
        async with aclosing(model_reply(req, user, client, sent, tools)) as reply:
            async for chunk in reply:
                message = chunk.get("message", {})
                if message.get("thinking"):
                    thinking += message["thinking"]
                    yield {"thinking": message["thinking"]}
                if message.get("content"):
                    content += message["content"]
                    yield {"content": message["content"]}
                calls += message.get("tool_calls") or []
                if chunk.get("done"):
                    last = chunk
        if not calls or not tools:
            break
        messages.append({"role": "assistant", "content": content, "thinking": thinking, "tool_calls": calls})
        for call in calls:
            name, args = call["function"]["name"], call["function"].get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {"arguments": args}
            yield {"tool_call": {"name": name, "arguments": args, "step": steps}}
            text, error = await asyncio.to_thread(workspace.call, name, args)
            yield {"tool_result": {"name": name, "error": error, "preview": text[:CONFIG.agent.tool_preview_chars],
                                   "images": [], "files": [], "downloads": []}}
            messages.append({"role": "tool", "tool_name": name, "content": text})
    for change in workspace.finish():
        yield {"proposal": change.public()}
    count, duration = last.get("eval_count"), last.get("eval_duration")        # 외부 모델은 걸린 시간을 알려 주지 않는다
    yield {"done": True, "steps": steps, "saved": False, "dropped": dropped, "prompt_tokens": last.get("prompt_eval_count"),
           "tokens_per_sec": round(count / duration * 1e9, 1) if count and duration else None}
