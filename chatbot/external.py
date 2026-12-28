"""외부 모델 (OpenAI) : 소유자가 메뉴에서 직접 고를 때만 쓴다. 설정은 config.json 의 external, 키는 .env 의 OPENAI_API_KEY.

- 쓸 수 있는 사람은 USERS 뿐이다. 다른 사용자에게는 메뉴에도 보이지 않고, 이름을 알아내 보내도 받지 않는다 (models.is_usable).
- 요금은 부르기 전에 '최대로 나올 수 있는 금액'을 DB 에 적고, 끝나면 실제 금액으로 고친다 → 도중에 끊겨도 한도를 넘지 않는다.
  이번 달 합계가 monthly_limit_usd 를 넘게 되면 부르지 않는다. 합계를 알 수 없을 때(DB 꺼짐)도 부르지 않는다.
- 고른 대화의 내용은 첨부 문서 · 이미지 · 노트까지 모두 보낸다. 고르지 않은 다른 대화는 보내지 않는다
  → 이전 대화 기록을 시스템 프롬프트에 넣지 않고 (prompts.py), 지난 대화를 찾으려고 하면 집 모델이 이어받는다 (agent.py).
- 쓰지 못할 때 집 모델로 바꾸는 일도 agent.py 가 한다 (use_home).

OpenAI 의 Responses API 를 Ollama 의 조각 모양으로 바꿔 주므로, agent.py 는 두 모델을 똑같이 다룬다.
"""

import base64
import json
from collections.abc import AsyncIterator

import httpx

from chatbot.database import db
from chatbot.log import log
from chatbot.ollama import OllamaError
from config import CONFIG, OWNER_ID, read_env, tool_full_name

EXTERNAL = CONFIG.external
URL = "https://api.openai.com/v1/responses"
TIMEOUT = httpx.Timeout(EXTERNAL.read_timeout_sec, connect=10)
USERS = {OWNER_ID}                # 쓸 수 있는 사용자 id (채점할 때만 evals/ask.py 가 채점용 사용자를 더한다)
IMAGE_TOKENS = 10_000             # 최대 요금을 어림할 때 이미지 한 장을 이만큼으로 넉넉히 본다
HISTORY_TOOL = tool_full_name("history", "search")     # 다른 대화를 읽는 도구. 외부 모델이 부르면 집 모델이 이어받는다


class ExternalError(OllamaError):
    """외부 모델을 쓰지 못했다. 글은 '…집 모델이 답합니다' 앞에 붙여 화면에 보여 준다."""


# ── 쓸 수 있는지 ─────────────────────────────────────────────
def is_external(model: str) -> bool:
    return model == EXTERNAL.model


def allowed(user_id: str) -> bool:
    """이 사용자가 외부 모델을 고를 수 있는지."""
    return EXTERNAL.enabled and user_id in USERS and db.available and bool(read_env("OPENAI_API_KEY"))


async def menu_info() -> dict:
    """메뉴에 보일 정보. spent 는 이번 달에 쓴 금액이고, 알 수 없으면 None 이다."""
    return {"model": EXTERNAL.model, "label": EXTERNAL.label, "spent": await db.month_spend(), "limit": EXTERNAL.monthly_limit_usd}


# ── 요청 만들기 ───────────────────────────────────────────────
def image_part(b64: str) -> dict:
    head = base64.b64decode(b64[:16])
    mime = "image/jpeg" if head.startswith(b"\xff\xd8") else "image/webp" if head.startswith(b"RIFF") else "image/png"
    return {"type": "input_image", "image_url": f"data:{mime};base64,{b64}"}


def to_input(messages: list[dict]) -> tuple[str, list[dict]]:
    """Ollama 의 대화를 Responses API 의 모양으로 바꾼다.

    Ollama 의 도구 결과에는 어느 요청의 답인지가 없다 → 요청한 순서대로 짝을 짓는다.

    Args:
        messages: 시스템 프롬프트가 든 대화.

    Returns:
        (안내문, 입력 항목들).
    """
    system, items, waiting = [], [], []
    for m in messages:
        role, text = m["role"], m.get("content") or ""
        images = [image_part(b64) for b64 in m.get("images") or []]
        if role == "system":
            system.append(text)
        elif role == "tool":
            output = [{"type": "input_text", "text": text}, *images] if images else text
            items.append({"type": "function_call_output", "call_id": waiting.pop(0), "output": output})
        elif role == "assistant":
            calls = m.get("tool_calls") or []
            items += [r for call in calls for r in call.get("_reasoning", [])]     # 추론도 돌려줘야 생각이 이어진다
            if text:
                items.append({"role": "assistant", "content": text})
            for n, call in enumerate(calls):
                call_id = call.get("id") or f"call_local_{len(items)}_{n}"      # 앱이 대신 부른 도구(성경 먼저 찾기)에는 id 가 없다
                args = call["function"].get("arguments") or {}
                items.append({"type": "function_call", "call_id": call_id, "name": call["function"]["name"],
                              "arguments": args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)})
                waiting.append(call_id)
        else:
            items.append({"role": "user", "content": [{"type": "input_text", "text": text}, *images]})
    return "\n\n".join(system), items


def payload(messages: list[dict], tools: list[dict], think: bool) -> dict:
    """요청 본문을 만든다. store=False : 대화를 OpenAI 의 대화 보관함에 남기지 않는다."""
    system, items = to_input(messages)
    body = {"model": EXTERNAL.model, "instructions": system, "input": items, "stream": True, "store": False,
            "max_output_tokens": EXTERNAL.max_output_tokens, "include": ["reasoning.encrypted_content"],
            "reasoning": {"effort": EXTERNAL.think_effort if think else EXTERNAL.effort}}
    if tools:
        body["tools"] = [{"type": "function", "strict": False,
                          **{k: t["function"].get(k) for k in ("name", "description", "parameters")}} for t in tools]
    return body


# ── 요금 ─────────────────────────────────────────────────────
def worst_cost(messages: list[dict], tools: list[dict]) -> float:
    """나올 수 있는 최대 요금(달러). 글자 하나를 토큰 하나로, 답변은 최대 길이로 넉넉히 잡는다."""
    images = sum(len(m.get("images") or []) for m in messages)
    texts = [{k: v for k, v in m.items() if k != "images"} for m in messages]
    size = len(json.dumps([texts, tools], ensure_ascii=False)) + images * IMAGE_TOKENS
    return (size * EXTERNAL.usd_input + EXTERNAL.max_output_tokens * EXTERNAL.usd_output) / 1e6


def real_cost(usage: dict) -> tuple[float, int, int, int]:
    """OpenAI 가 알려 준 토큰 수로 요금을 구한다.

    Args:
        usage: 응답의 usage.

    Returns:
        (달러, 입력 토큰, 그중 캐시된 토큰, 출력 토큰).
    """
    total, output = usage["input_tokens"], usage["output_tokens"]
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0
    usd = ((total - cached) * EXTERNAL.usd_input + cached * EXTERNAL.usd_cached + output * EXTERNAL.usd_output) / 1e6
    return usd, total, cached, output


async def reserve(usd: float) -> int:
    """부르기 전에 최대 요금을 적어 둔다.

    Returns:
        적은 줄의 번호 (끝나면 실제 요금으로 고친다).

    Raises:
        ExternalError: 한도를 넘게 되거나, 쓴 금액을 확인할 수 없을 때.
    """
    try:
        spend_id = await db.reserve_spend(EXTERNAL.model, usd, EXTERNAL.monthly_limit_usd)
    except Exception as e:
        raise ExternalError("이번 달 사용 금액을 확인할 수 없어") from e
    if spend_id is None:
        raise ExternalError(f"{EXTERNAL.label}의 한 달 한도 ${EXTERNAL.monthly_limit_usd:g}에 닿아")
    return spend_id


def error_code(body: bytes) -> str:
    """오류 응답에서 종류만 꺼낸다. 설명 글에는 키의 일부가 들어 있기도 해서 기록하지 않는다."""
    try:
        data = json.loads(body)
        error = data.get("error") or (data.get("response") or {}).get("error") or data
        return str(error.get("code") or error.get("type"))
    except (ValueError, AttributeError):
        return "알 수 없음"


# ── 모델 호출 ────────────────────────────────────────────────
async def chat_stream(client: httpx.AsyncClient, messages: list[dict], tools: list[dict], think: bool) -> AsyncIterator[dict]:
    """외부 모델을 스트리밍으로 부른다.

    도중에 끊기면 적어 둔 최대 요금을 그대로 둔다 (실제 요금을 알 수 없다).

    Args:
        client: HTTP 클라이언트.
        messages: 보낼 대화.
        tools: 모델에게 줄 도구 정의들.
        think: 추론을 더 하게 할지.

    Yields:
        ollama.chat_stream 과 같은 모양의 조각. 도구 요청에는 id 와 _reasoning 이 더 있다 (to_input 이 쓴다).

    Raises:
        ExternalError: 한도 초과 · 연결 실패 · 거절 · 중간에 끊김.
    """
    spend_id = await reserve(worst_cost(messages, tools))
    reasoning: list[dict] = []
    try:
        async with client.stream("POST", URL, json=payload(messages, tools, think), timeout=TIMEOUT,
                                 headers={"Authorization": f"Bearer {read_env('OPENAI_API_KEY')}"}) as resp:
            if resp.status_code != 200:                              # 거절된 요청에는 요금이 없다
                await db.settle_spend(spend_id, 0)
                log(f"[외부 모델] 오류 {resp.status_code}: {error_code(await resp.aread())}")
                raise ExternalError(f"OpenAI가 요청을 받지 않아(오류 {resp.status_code})")
            async for line in resp.aiter_lines():
                if not line.startswith("data: "):
                    continue
                event = json.loads(line[6:])
                kind, item = event.get("type"), event.get("item") or {}
                if kind in ("response.output_text.delta", "response.refusal.delta"):
                    yield {"message": {"content": event["delta"]}}
                elif kind == "response.output_item.done" and item["type"] == "reasoning":
                    reasoning.append({k: item[k] for k in ("type", "id", "summary", "encrypted_content") if k in item})
                elif kind == "response.output_item.done" and item["type"] == "function_call":
                    yield {"message": {"tool_calls": [{"id": item["call_id"], "_reasoning": reasoning, "function": {
                        "name": item["name"], "arguments": json.loads(item["arguments"] or "{}")}}]}}
                    reasoning = []
                elif kind in ("response.completed", "response.incomplete"):
                    usd, total, cached, output = real_cost(event["response"]["usage"])
                    await db.settle_spend(spend_id, usd, total, cached, output)
                    yield {"done": True, "done_reason": "length" if kind == "response.incomplete" else "stop",
                           "prompt_eval_count": total, "eval_count": output}
                    return
                elif kind in ("error", "response.failed"):
                    log(f"[외부 모델] 답변 도중 오류: {error_code(line[6:].encode())}")
                    raise ExternalError("OpenAI에서 오류가 나")
        raise ExternalError("OpenAI의 답변이 도중에 끊겨")
    except (httpx.HTTPError, json.JSONDecodeError, KeyError) as e:
        raise ExternalError(f"OpenAI에 연결하지 못해({type(e).__name__})") from e
