"""Ollama 호출 : 대화(스트리밍) · 한 번에 받기 · 컨텍스트 크기 확인 · 이미지 시험.

연결 실패 · 시간 초과 · 중간에 끊김은 모두 OllamaError (화면에 그대로 보여 줄 글) 로 바꿔 던진다.
"""

import asyncio
import base64
import json
import struct
import zlib
from collections.abc import AsyncIterator
from typing import Any

import httpx

from chatbot.log import log
from config import CONFIG

OLLAMA = CONFIG.ollama
# read : 다음 조각이 이 시간 동안 안 오면 멈춘 것으로 본다 (답변 전체 시간이 아니다)
#        조각이 계속 오는 한 끝나지 않으므로, 답변 길이는 num_predict 로 따로 막는다
TIMEOUT = httpx.Timeout(OLLAMA.read_timeout_sec, connect=10)
KEEP_ALIVE = OLLAMA.keep_alive_min * 60      # 초. 부를 때마다 보내야 한다 (안 보내면 Ollama 의 기본값 5분으로 돌아간다)
ASK_TOKENS = 1024        # ask() 로 받는 짧은 답의 최대 토큰 (점검 JSON · 이미지 시험)


class OllamaError(Exception):
    """모델 호출 실패. 글은 화면에 그대로 보여 준다."""


class BadReplyError(OllamaError):
    """Ollama 가 모델의 답을 처리하지 못했다 (500).

    모델이 도구 요청의 형식을 깨뜨리면 난다 → 다시 부르면 대개 된다.
    """


# ── 모델 호출 ────────────────────────────────────────────────
async def chat_stream(client: httpx.AsyncClient, model: str, messages: list[dict], tools: list[dict],
                      think: bool) -> AsyncIterator[dict]:
    """/api/chat 을 스트리밍으로 부른다.

    Args:
        client: Ollama 를 부를 HTTP 클라이언트.
        model: 모델 이름.
        messages: 보낼 대화.
        tools: 모델에게 줄 도구 정의들.
        think: 추론을 켤지.

    Yields:
        받은 조각(dict). 마지막 조각은 done 이 true 다.

    Raises:
        OllamaError: 연결 실패 · 시간 초과 · 중간에 끊김.
        BadReplyError: Ollama 가 모델의 답을 처리하지 못했을 때.
    """
    payload = {"model": model, "messages": messages, "stream": True, "think": think, "keep_alive": KEEP_ALIVE,
               "options": {"num_ctx": OLLAMA.num_ctx, "num_predict": OLLAMA.num_predict}}
    if OLLAMA.temperature is not None:
        payload["options"]["temperature"] = OLLAMA.temperature
    if tools:
        payload["tools"] = tools
    try:
        async with client.stream("POST", f"{OLLAMA.url}/api/chat", json=payload) as resp:
            if resp.status_code != 200:
                detail = (await resp.aread()).decode(errors="replace")
                raise (BadReplyError if resp.status_code == 500 else OllamaError)(f"Ollama 오류 {resp.status_code}: {detail}")
            async for line in resp.aiter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):                     # 답변 도중에 난 오류는 200 응답 안에 섞여 온다
                    raise BadReplyError(f"Ollama 오류: {chunk['error']}")
                yield chunk
                if chunk.get("done"):
                    return
        raise OllamaError("Ollama 답변이 끝나기 전에 끊겼습니다. 다시 시도해 주세요.")
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        raise OllamaError("Ollama 서버에 연결할 수 없습니다. 'ollama serve'로 실행했는지 확인하세요.") from e
    except httpx.TimeoutException as e:
        raise OllamaError(f"Ollama 가 {OLLAMA.read_timeout_sec:g}초 동안 응답하지 않아 멈췄습니다.") from e
    except (httpx.HTTPError, json.JSONDecodeError) as e:
        log(f"[Ollama] 답변 도중 오류: {e!r}")
        raise OllamaError("Ollama 와의 연결이 도중에 끊겼습니다. 다시 시도해 주세요.") from e


async def ask(client: httpx.AsyncClient, model: str, messages: list[dict], *, think: bool = False,
              max_tokens: int = ASK_TOKENS, **extra: Any) -> str:
    """짧은 확인용 질문을 한다 (스트리밍 없이, 늘 같은 답이 나오게 temperature 0).

    스트리밍이 아니라 답 전체를 한 번에 받으므로 시간 제한이 곧 전체 시간 제한이다 → agent.check_timeout_sec.

    Args:
        client: Ollama 를 부를 HTTP 클라이언트.
        model: 모델 이름.
        messages: 보낼 대화.
        think: 추론을 켤지.
        max_tokens: 답의 최대 토큰 (추론한 글도 들어간다).
            format(JSON 강제)을 쓰면 모델이 공백만 끝없이 내는 일이 있어 길이를 막는다.
        **extra: 요청에 더 넣을 값 (예: format).

    Returns:
        답변 글.

    Raises:
        httpx.HTTPError: 시간 초과 · 연결 실패.
    """
    resp = await client.post(f"{OLLAMA.url}/api/chat", json={
        "model": model, "messages": messages, "stream": False, "think": think, "keep_alive": KEEP_ALIVE,
        "options": {"num_ctx": OLLAMA.num_ctx, "temperature": 0, "num_predict": max_tokens}, **extra},
        timeout=httpx.Timeout(CONFIG.agent.check_timeout_sec, connect=10))
    resp.raise_for_status()
    return resp.json().get("message", {}).get("content", "")


# ── 컨텍스트 크기 (모델이 다른 num_ctx 로 이미 올라가 있으면 요청의 num_ctx 가 무시된다) ──
async def loaded_context() -> int | None:
    """지금 메모리에 올라간 기본 모델의 컨텍스트 크기를 돌려준다 (안 올라가 있으면 None)."""
    async with httpx.AsyncClient(timeout=5) as client:
        r = await client.get(f"{OLLAMA.url}/api/ps")
    for m in r.json().get("models", []):
        if m.get("name") == OLLAMA.model:
            return m.get("context_length")
    return None


loading: set[asyncio.Task] = set()        # 뒤에서 모델을 올리는 작업 (참조를 들고 있어야 도중에 사라지지 않는다)


async def load_default_model() -> None:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            await client.post(f"{OLLAMA.url}/api/generate", json={
                "model": OLLAMA.model, "keep_alive": KEEP_ALIVE, "options": {"num_ctx": OLLAMA.num_ctx}})
    except httpx.HTTPError as e:
        log(f"[Ollama] 기본 모델을 미리 올리지 못했습니다: {e!r}")


async def default_model_ready() -> bool:
    """기본 모델이 메모리에 올라가 있는지 본다. 아니면 기다리지 않고 뒤에서 올리기 시작한다.

    외부 모델이 답할 때 쓴다. 짧은 검사를 할 집 모델이 없으면 답변마다 검사 시간 제한까지 헛되이 기다리게 된다 (실측).
    """
    try:
        if await loaded_context():
            return True
    except httpx.HTTPError as e:
        log(f"[Ollama] 모델이 올라가 있는지 확인하지 못했습니다: {e!r}")
        return False
    if not loading:
        task = asyncio.create_task(load_default_model())
        loading.add(task)
        task.add_done_callback(loading.discard)
    return False


async def ensure_ollama_context() -> None:
    """기본 모델이 config 의 num_ctx 와 다른 크기로 올라가 있으면 내린다.

    다음 질문 때 num_ctx 로 다시 올라온다.
    """
    try:
        ctx = await loaded_context()
        if ctx and ctx != OLLAMA.num_ctx:
            async with httpx.AsyncClient(timeout=30) as client:
                await client.post(f"{OLLAMA.url}/api/generate", json={"model": OLLAMA.model, "keep_alive": 0})
            log(f"[Ollama] {OLLAMA.model} 컨텍스트 {ctx} → {OLLAMA.num_ctx} 로 바꾸기 위해 모델을 내렸습니다.")
    except httpx.HTTPError as e:
        log(f"[Ollama] 컨텍스트 확인 실패 (Ollama 가 꺼져 있나요?): {e!r}")


# ── 모델이 이미지를 정말 보는지 확인 ─────────────────────────────
# Ollama 의 capabilities 에 'vision' 이 있어도 실제로는 이미지를 버리는 모델이 있다
# (예: 비전 부분이 빠진 MLX 변환 모델). 이런 모델에 이미지를 보내면 오류 없이 내용을 지어낸다.
# → 처음 이미지가 들어올 때 단색 이미지 두 장으로 시험해 보고, 결과를 모델 이름별로 기억한다.
VISION_PROBES = (((220, 30, 30), "red"), ((30, 60, 220), "blue"))   # (RGB, 정답) — 둘 다 맞혀야 통과
vision_cache: dict[str, bool] = {}
vision_lock = asyncio.Lock()


def solid_png_b64(rgb: tuple[int, int, int], size: int = 64) -> str:
    """한 가지 색으로 채운 PNG 를 base64 로 만든다. Pillow 없이 표준 라이브러리만 쓴다."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\x00" + bytes(rgb) * size for _ in range(size))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return base64.b64encode(png).decode()


async def model_sees_images(client: httpx.AsyncClient, model: str) -> bool:
    """이 모델이 이미지를 실제로 보는지 알아낸다.

    모델마다 처음 한 번만 시험하고 기억한다.
    """
    async with vision_lock:
        if model in vision_cache:
            return vision_cache[model]
        try:
            r = await client.post(f"{OLLAMA.url}/api/show", json={"model": model})
            r.raise_for_status()                     # 잠깐 난 오류를 '이미지를 못 본다'로 기억하지 않게
            ok = "vision" in (r.json().get("capabilities") or [])
            for rgb, color in VISION_PROBES if ok else ():
                reply = (await ask(client, model, [{
                    "role": "user", "images": [solid_png_b64(rgb)],
                    "content": "What single color fills this image? Answer with one English word."}])).lower()
                if color not in reply:
                    log(f"[이미지] 시험 실패: {color} 이미지에 '{reply.strip()[:40]}' 라고 답함")
                    ok = False
                    break
        except (httpx.HTTPError, ValueError) as e:
            log(f"[이미지] 시험 실패, 이번에는 이미지를 그대로 보냅니다: {e!r}")
            return True                              # 시험을 못 했을 때는 막지 않는다 (기억하지 않음)
        vision_cache[model] = ok
        log(f"[이미지] {model} : 이미지를 {'볼 수 있음' if ok else '볼 수 없음 → 이미지를 빼고 보냅니다'}")
        return ok


def no_vision_note(count: int, model: str) -> str:
    """이미지를 볼 수 없는 모델에 이미지 대신 넣는 안내를 만든다."""
    return (f"[이미지 {count}장이 첨부되었지만, 지금 모델({model})은 이미지를 볼 수 없어 전달되지 않았습니다. "
            "이미지 내용을 추측하거나 지어내지 말고, 이미지를 볼 수 없다고 솔직히 말하세요.]")


def strip_images(msg: dict, model: str) -> dict:
    """메시지에서 images 를 빼고 그 자리에 안내 글을 붙인다."""
    images = msg.pop("images", None)
    if images:
        msg["content"] = ((msg.get("content") or "") + "\n\n" + no_vision_note(len(images), model)).strip()
    return msg
