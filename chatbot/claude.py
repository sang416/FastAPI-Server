"""Claude (Anthropic) 부르기 : Ollama 모양의 대화를 Messages API 로 보내고, 답을 Ollama 의 조각 모양으로 바꾼다.

누가 쓸 수 있는지 · 요금 · 오류 때 할 일은 external.py 가 정한다.

- 생각(thinking)은 끌 수 없는 모델이라 effort 로 양을 줄인다.
- 도구를 부른 답은 받은 블록 그대로(_blocks) 돌려줘야 생각이 이어진다. 앞의 대화나 도구 목록이 바뀌면
  (자리가 모자라 줄임 · 마지막 단계에 도구를 뺌) 그 생각은 못 쓰게 되므로, 오류 대신 빼고 읽게 한다 (drop_block).
- 다시 시도하지 않는다 (max_retries=0) : 요금을 한 번만 적어 두었고, 안 되면 집 모델이 바로 답하는 편이 빠르다.
"""

import base64
import copy
import json
from collections.abc import AsyncIterator

import anthropic

from config import CONFIG, ExternalModel, read_env

BETAS = ["thinking-binding-controls-2026-08-01"]        # block_binding (drop_block) 을 쓰는 데 필요하다
LENGTH = ("max_tokens", "model_context_window_exceeded")


def make_client() -> anthropic.AsyncAnthropic:
    timeout = anthropic.Timeout(CONFIG.external.read_timeout_sec, connect=10)
    return anthropic.AsyncAnthropic(api_key=read_env("ANTHROPIC_API_KEY"), timeout=timeout, max_retries=0)


# ── 요청 만들기 ───────────────────────────────────────────────
def image_part(b64: str) -> dict:
    head = base64.b64decode(b64[:16])
    mime = ("image/jpeg" if head.startswith(b"\xff\xd8") else "image/webp" if head.startswith(b"RIFF")
            else "image/gif" if head.startswith(b"GIF8") else "image/png")
    return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}


def text_part(text: str) -> list[dict]:
    """빈 글은 받지 않으므로 뺀다."""
    return [{"type": "text", "text": text}] if text.strip() else []


def to_messages(messages: list[dict]) -> tuple[str, list[dict]]:
    """Ollama 의 대화를 Messages API 의 모양으로 바꾼다.

    Ollama 의 도구 결과에는 어느 요청의 답인지가 없다 → 요청한 순서대로 짝을 짓는다.
    한 번에 요청한 도구들의 결과는 user 메시지 하나에 모아야 한다.

    Args:
        messages: 시스템 프롬프트가 든 대화.

    Returns:
        (안내문, 메시지들).
    """
    system, out, waiting, made = [], [], [], 0
    for m in messages:
        role, text = m["role"], m.get("content") or ""
        images = [image_part(b64) for b64 in m.get("images") or []]
        if role == "system":
            system.append(text)
            continue
        if role == "tool":
            result = {"type": "tool_result", "tool_use_id": waiting.pop(0), "content": [*text_part(text), *images]}
            role, blocks = "user", [result]
        elif role == "assistant":
            calls = m.get("tool_calls") or []
            blocks = calls[0].get("_blocks", []) if calls else []
            if len(calls) != sum(b["type"] == "tool_use" for b in blocks) or not calls:      # 앱이 대신 부른 도구이거나, 요청 중 일부만 실행했다
                blocks = text_part(text)
                for call in calls:
                    made += 1
                    blocks.append({"type": "tool_use", "id": f"call_local_{made}", "name": call["function"]["name"],
                                   "input": parse_input(call["function"].get("arguments"))})
            waiting += [b["id"] for b in blocks if b["type"] == "tool_use"]
        else:
            blocks = [*images, *text_part(text)]
        if not blocks:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"] += blocks
        else:
            out.append({"role": role, "content": list(blocks)})
    return "\n\n".join(system), out


def parse_input(args: dict | str | None) -> dict:
    """도구 인자는 객체여야 한다."""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return {"arguments": args}
    return args if isinstance(args, dict) else {}


def to_tools(tools: list[dict]) -> list[dict]:
    """도구 정의를 바꾼다. 긴 인자(파일 내용)를 쓰는 동안에도 조각이 오게 한다 (read_timeout_sec 에 걸리지 않게)."""
    return [{"name": t["function"]["name"], "description": t["function"].get("description") or "",
             "input_schema": {"type": "object", **(t["function"].get("parameters") or {})},
             "eager_input_streaming": True} for t in tools]


def payload(spec: ExternalModel, messages: list[dict], tools: list[dict], think: bool) -> dict:
    """요청 본문을 만든다. cache_control : 도구를 쓸 때마다 다시 보내는 앞부분을 싸게 읽는다."""
    system, items = to_messages(messages)
    thinking = {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}
    if think:
        thinking["display"] = "summarized"
    body = {"model": spec.model, "max_tokens": spec.max_output_tokens, "messages": items, "thinking": thinking,
            "output_config": {"effort": spec.think_effort if think else spec.effort},
            "cache_control": {"type": "ephemeral"}, "betas": BETAS}
    if system:
        body["system"] = system
    if tools:
        body["tools"] = to_tools(tools)
    return body


# ── 모델 호출 ────────────────────────────────────────────────
async def stream(spec: ExternalModel, messages: list[dict], tools: list[dict], think: bool) -> AsyncIterator[dict]:
    """Claude 를 스트리밍으로 부른다.

    Yields:
        ollama.chat_stream 과 같은 모양의 조각. 마지막 조각에는 usage(입력 · 캐시에서 읽은 것 · 캐시에 쓴 것 · 출력 토큰)가 더 있고,
        done_reason 은 stop · length · refusal(안전 정책으로 거절) 중 하나다.

    Raises:
        anthropic.APIError: 연결 실패 · 거절된 요청 · 중간에 난 오류.
        ValueError: 도구 인자를 읽을 수 없거나, 끝을 알리지 않고 끊겼을 때.
    """
    async with make_client() as client, client.beta.messages.stream(**payload(spec, messages, tools, think)) as events:
        async for event in events:
            if event.type == "text":
                yield {"message": {"content": event.text}}
            elif event.type == "thinking" and think:
                yield {"message": {"thinking": event.thinking}}
        final = await events.get_final_message()
    if final.stop_reason is None:
        raise ValueError("답변이 도중에 끊김")
    if final.stop_reason == "tool_use":                     # 길이에 걸려 잘린 도구 요청은 실행하지 않는다
        blocks = [b.model_dump(mode="json", exclude_none=True, by_alias=True) for b in final.content]
        calls = [{"id": b["id"], "function": {"name": b["name"], "arguments": copy.deepcopy(b["input"])}} for b in blocks if b["type"] == "tool_use"]
        calls[0]["_blocks"] = blocks
        yield {"message": {"tool_calls": calls}}
    used = final.usage
    cached, written = used.cache_read_input_tokens or 0, used.cache_creation_input_tokens or 0
    yield {"done": True, "prompt_eval_count": used.input_tokens + cached + written, "eval_count": used.output_tokens,
           "done_reason": "refusal" if final.stop_reason == "refusal" else "length" if final.stop_reason in LENGTH else "stop",
           "usage": (used.input_tokens + cached + written, cached, written, used.output_tokens)}
