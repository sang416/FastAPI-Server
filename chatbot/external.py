"""외부 모델 (OpenAI · Claude) : 소유자가 메뉴에서 직접 고를 때만 쓴다. 설정은 config.json 의 external, 키와 계정의 잔액은 .env (COMPANIES · read_balance).

- 쓸 수 있는 사람은 USERS 뿐이다. 다른 사용자에게는 메뉴에도 보이지 않고, 이름을 알아내 보내도 받지 않는다 (models.is_usable).
- 요금은 부르기 전에 '최대로 나올 수 있는 금액'을 DB 에 적고, 끝나면 실제 금액으로 고친다 → 도중에 끊겨도 한도를 넘지 않는다.
  그 회사에 이번 달에 쓴 합계가 monthly_limit_usd 를 넘게 되면 부르지 않는다. 합계를 알 수 없을 때(DB 꺼짐)도 부르지 않는다.
- 고른 대화의 내용은 첨부 문서 · 이미지 · 노트까지 모두 보낸다. 고르지 않은 다른 대화는 보내지 않는다
  → 이전 대화 기록을 시스템 프롬프트에 넣지 않고 (prompts.py), 지난 대화를 찾으려고 하면 집 모델이 이어받는다 (agent.py).
- 쓰지 못할 때 집 모델로 바꾸는 일도 agent.py 가 한다 (use_home).

회사마다 다른 API 를 Ollama 의 조각 모양으로 바꿔 주므로, agent.py 는 모든 모델을 똑같이 다룬다.
OpenAI 의 Responses API 는 이 파일이, Claude 의 Messages API 는 claude.py 가 맡는다.
"""

import base64
import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime

import anthropic
import httpx
import httpx2

from chatbot import claude
from chatbot.database import db
from chatbot.log import log
from chatbot.ollama import OllamaError
from config import CONFIG, OWNER_ID, ExternalModel, read_env, tool_full_name

EXTERNAL = CONFIG.external
COMPANIES = {"openai": ("OpenAI", "OPENAI_API_KEY", "OPENAI_BALANCE"),       # 회사 이름 · .env 의 키 이름 · .env 의 잔액 이름
             "anthropic": ("Anthropic", "ANTHROPIC_API_KEY", "ANTHROPIC_BALANCE")}
URL = "https://api.openai.com/v1/responses"
TIMEOUT = httpx.Timeout(EXTERNAL.read_timeout_sec, connect=10)
USERS = {OWNER_ID}                # 쓸 수 있는 사용자 id (채점할 때만 evals/ask.py 가 채점용 사용자를 더한다)
TOKENS_PER_CHAR = 1.1              # 최대 요금을 어림할 때 글자 하나의 토큰 수 (Claude 에서 한글만 있는 글이 1.06 — 실측)
IMAGE_TOKENS = 10_000             # 최대 요금을 어림할 때 이미지 한 장을 이만큼으로 넉넉히 본다
HISTORY_TOOL = tool_full_name("history", "search")     # 다른 대화를 읽는 도구. 외부 모델이 부르면 집 모델이 이어받는다


class ExternalError(OllamaError):
    """외부 모델을 쓰지 못했다. 글은 '…집 모델이 답합니다' 앞에 붙여 화면에 보여 준다."""


class Refused(Exception):
    """OpenAI 가 200 이 아닌 답을 했다 (상태 번호, 오류 종류)."""


# ── 쓸 수 있는지 ─────────────────────────────────────────────
def find(model: str) -> ExternalModel | None:
    """이름으로 외부 모델의 설정을 찾는다. 외부 모델이 아니면 None."""
    return next((spec for spec in EXTERNAL.models if spec.model == model), None)


def is_external(model: str) -> bool:
    return find(model) is not None


def usable(user_id: str) -> list[ExternalModel]:
    """이 사용자가 고를 수 있는 외부 모델들 (키가 있는 회사의 것만)."""
    if not (EXTERNAL.enabled and user_id in USERS and db.available):
        return []
    return [spec for spec in EXTERNAL.models if read_env(COMPANIES[spec.provider][1])]


def allowed(user_id: str, model: str) -> bool:
    """이 사용자가 이 외부 모델을 고를 수 있는지."""
    return any(spec.model == model for spec in usable(user_id))


def read_balance(provider: str) -> tuple[float | None, datetime]:
    """.env 에 "7.5 2026-01-31 19:00" 처럼 적은, 결제 화면에서 본 잔액(달러)과 그때의 시각을 읽는다.

    없거나 틀리게 적었으면 잔액은 None 이고, 시각은 아주 옛날이다 (이번 달에 쓴 금액을 모두 센다).
    """
    usd, _, at = read_env(COMPANIES[provider][2]).partition(" ")
    try:
        return float(usd), datetime.fromisoformat(at.strip()).astimezone()
    except ValueError:
        return None, datetime(2000, 1, 1, tzinfo=UTC)


async def menu_info(user_id: str) -> dict | None:
    """메뉴에 보일 정보. 고를 수 있는 외부 모델이 없으면 None.

    spent 는 이번 달에 그 모델의 회사에 쓴 금액, left 는 그 회사 계정에 남은 금액이다. 알 수 없으면 None 이다.
    계정의 잔액은 일반 API 키로 알 수 없다 → .env 에 적은 잔액에서, 그 시각부터 쓴 금액을 뺀다 (read_balance).
    spent 도 그 시각부터 센다. 한도(reserve)는 이와 상관없이 1일부터 쓴 금액을 모두 센다.
    """
    if not (specs := usable(user_id)):
        return None
    info = []
    for s in specs:
        balance, at = read_balance(s.provider)
        month, total = await db.spends_since(s.model, at) or (None, None)
        info.append({"model": s.model, "label": s.label, "company": COMPANIES[s.provider][0], "spent": month,
                     "left": None if total is None or balance is None else max(balance - total, 0)})
    return {"models": info}


# ── OpenAI 요청 만들기 ───────────────────────────────────────────────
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


def payload(spec: ExternalModel, messages: list[dict], tools: list[dict], think: bool) -> dict:
    """요청 본문을 만든다. store=False : 대화를 OpenAI 의 대화 보관함에 남기지 않는다."""
    system, items = to_input(messages)
    body = {"model": spec.model, "instructions": system, "input": items, "stream": True, "store": False,
            "max_output_tokens": spec.max_output_tokens, "include": ["reasoning.encrypted_content"],
            "reasoning": {"effort": spec.think_effort if think else spec.effort}}
    if tools:
        body["tools"] = [{"type": "function", "strict": False,
                          **{k: t["function"].get(k) for k in ("name", "description", "parameters")}} for t in tools]
    return body


# ── 요금 ─────────────────────────────────────────────────────
def worst_cost(spec: ExternalModel, messages: list[dict], tools: list[dict]) -> float:
    """나올 수 있는 최대 요금(달러). 입력은 글자 수로, 답변은 최대 길이로 넉넉히 잡는다."""
    images = sum(len(m.get("images") or []) for m in messages)
    texts = [{k: v for k, v in m.items() if k != "images"} for m in messages]
    size = len(json.dumps([texts, tools], ensure_ascii=False)) * TOKENS_PER_CHAR + images * IMAGE_TOKENS
    return (size * max(spec.usd_input, spec.usd_cache_write) + spec.max_output_tokens * spec.usd_output) / 1e6


def real_cost(spec: ExternalModel, total: int, cached: int, written: int, output: int) -> float:
    """실제 토큰 수로 요금(달러)을 구한다.

    Args:
        spec: 부른 모델.
        total: 입력 토큰 (아래 둘을 포함한다).
        cached: 그중 캐시에서 읽은 토큰.
        written: 그중 캐시에 쓴 토큰 (Claude 만 따로 받는다).
        output: 출력 토큰 (추론 포함).
    """
    return ((total - cached - written) * spec.usd_input + cached * spec.usd_cached + written * spec.usd_cache_write
            + output * spec.usd_output) / 1e6


async def reserve(spec: ExternalModel, usd: float) -> int:
    """부르기 전에 최대 요금을 적어 둔다.

    Returns:
        적은 줄의 번호 (끝나면 실제 요금으로 고친다).

    Raises:
        ExternalError: 한도를 넘게 되거나, 쓴 금액을 확인할 수 없을 때.
    """
    limit = getattr(EXTERNAL.monthly_limit_usd, spec.provider)
    try:
        spend_id = await db.reserve_spend(spec.model, usd, limit)
    except Exception as e:
        raise ExternalError("이번 달 사용 금액을 확인할 수 없어") from e
    if spend_id is None:
        raise ExternalError(f"{COMPANIES[spec.provider][0]}의 한 달 한도 ${limit:g}에 닿아")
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
async def openai_stream(client: httpx.AsyncClient, spec: ExternalModel, messages: list[dict], tools: list[dict],
                        think: bool) -> AsyncIterator[dict]:
    """OpenAI 를 스트리밍으로 부른다. 조각의 모양은 claude.stream 과 같다."""
    reasoning: list[dict] = []
    async with client.stream("POST", URL, json=payload(spec, messages, tools, think), timeout=TIMEOUT,
                             headers={"Authorization": f"Bearer {read_env('OPENAI_API_KEY')}"}) as resp:
        if resp.status_code != 200:
            raise Refused(resp.status_code, error_code(await resp.aread()))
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
                usage = event["response"]["usage"]
                total, output = usage["input_tokens"], usage["output_tokens"]
                cached = (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0
                yield {"done": True, "done_reason": "length" if kind == "response.incomplete" else "stop",
                       "prompt_eval_count": total, "eval_count": output, "usage": (total, cached, 0, output)}
                return
            elif kind in ("error", "response.failed"):
                raise ValueError(f"답변 도중 오류 {error_code(line[6:].encode())}")
    raise ValueError("답변이 도중에 끊김")


async def chat_stream(client: httpx.AsyncClient, model: str, messages: list[dict], tools: list[dict], think: bool) -> AsyncIterator[dict]:
    """외부 모델을 스트리밍으로 부른다.

    도중에 끊기면 적어 둔 최대 요금을 그대로 둔다 (실제 요금을 알 수 없다).

    Args:
        client: HTTP 클라이언트 (OpenAI 만 쓴다. Claude 는 SDK 가 따로 연다).
        model: 부를 외부 모델.
        messages: 보낼 대화.
        tools: 모델에게 줄 도구 정의들.
        think: 추론을 더 하게 할지.

    Yields:
        ollama.chat_stream 과 같은 모양의 조각. 도구 요청에는 다음 호출 때 돌려줄 값(id · _reasoning · _blocks)이 더 있다.

    Raises:
        ExternalError: 한도 초과 · 연결 실패 · 거절 · 중간에 끊김.
    """
    spec = find(model)
    company = COMPANIES[spec.provider][0]
    spend_id = await reserve(spec, worst_cost(spec, messages, tools))
    chunks = (openai_stream(client, spec, messages, tools, think) if spec.provider == "openai"
              else claude.stream(spec, messages, tools, think))
    try:
        async with aclosing(chunks):
            async for chunk in chunks:
                if usage := chunk.pop("usage", None):
                    total, cached, _, output = usage
                    await db.settle_spend(spend_id, real_cost(spec, *usage), total, cached, output)
                    if chunk["done_reason"] == "refusal":
                        log(f"[외부 모델] {company} 가 안전 정책으로 답하지 않음")
                        raise ExternalError(f"{company}의 안전 정책에 걸려")
                yield chunk
    except anthropic.APIStatusError as e:
        if e.status_code == 200:                                    # 답변 도중에 온 오류
            log(f"[외부 모델] {company} 답변 도중 오류: {e.type}")
            raise ExternalError(f"{company}에서 오류가 나") from e
        await refused(spend_id, company, e.status_code, str(e.type))
    except Refused as e:
        await refused(spend_id, company, *e.args)
    except (httpx.HTTPError, httpx2.HTTPError, anthropic.APIError, ValueError, KeyError) as e:      # ValueError : JSON 오류 · 도중에 끊김
        log(f"[외부 모델] {company} 연결 오류: {type(e).__name__}")
        raise ExternalError(f"{company}의 답변을 끝까지 받지 못해({type(e).__name__})") from e


async def refused(spend_id: int, company: str, status: int, code: str) -> None:
    """받아 주지 않은 요청에는 요금이 없다 → 적어 둔 금액을 지우고 알린다."""
    await db.settle_spend(spend_id, 0)
    log(f"[외부 모델] {company} 오류 {status}: {code}")
    raise ExternalError(f"{company}가 요청을 받지 않아(오류 {status})")
