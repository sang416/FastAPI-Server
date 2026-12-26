"""답변 점검 (ReAct 의 마지막 확인 : Reflection).

최종 답변 초안이 나오면, 같은 모델에게 '점검자' 역할로 한 번 더 묻는다.
  입력  : 질문 · 이번 질문에서 받은 도구 결과 · 답변 초안 (+ 앞 대화 : 사용자의 말은 넉넉히, 챗봇의 답은 조금만)
  출력  : {"issues": "문제 설명 (없으면 빈 글)", "level": "없음 | 사소함 | 고쳐야 함"}  ← Ollama 의 format(JSON 스키마)으로 강제
  추론할 수 있는 모델이면 추론을 켜고 묻는다 (계산 · 논리 오류를 더 잡는다). 추론이 끝나지 않으면 추론 없이 한 번 더 묻는다.
'고쳐야 함'일 때만 그 내용을 붙여 에이전트 루프를 이어 간다 → 모델이 필요하면 도구를 더 쓰고 답을 고쳐 쓴다.
agent.auto_check 를 켜면 체크박스가 꺼져 있어도 틀리기 쉬운 답(계산 · 첨부 문서 · 출처 없는 웹 검색)은 자동으로 점검한다 → auto_check_reason.
사소한 문제로는 다시 쓰지 않는다 (예전에는 한 글자라도 적으면 다시 써서, 점검한 답의 80%를 두 번 썼다).

거짓말 검사 (quick_check) 는 이와 따로, 체크박스와 상관없이 답변마다 한다 (agent.quick_check). 추론 없이 예 · 아니오만 물어 1초쯤 걸린다.
  도구 없이 날씨 · 시세 같은 것을 단정했는지, 하지 않은 일(검색 · 저장 · 그림 …)을 했다고 했는지만 본다.
  출처가 진짜인지는 모델에게 묻지 않고, 대화와 도구 결과에 있는 주소인지 코드로 가린다 (sources.invented).
  '틀린 내용이 있는지'는 묻지 않는다 — 멀쩡한 답도 절반 넘게 틀렸다고 한다 (실측).
"""

import asyncio
import json
import re

import httpx

from chatbot import models, ollama
from chatbot.log import log
from chatbot.mcp_hub import hub
from chatbot.prompts import render_prompt
from chatbot.schema import ChatRequest
from chatbot.sources import invented, without_citations
from chatbot.tokens import estimate_tokens
from config import CONFIG, tool_full_name

AGENT = CONFIG.agent
OLLAMA = CONFIG.ollama

MUST_FIX = "고쳐야 함"
CHECK_SCHEMA = {
    "type": "object",
    "properties": {"issues": {"type": "string", "description": "찾은 문제. 없으면 빈 문자열"},
                   "level": {"type": "string", "enum": ["없음", "사소함", MUST_FIX]}},
    "required": ["issues", "level"],
}
CHECK_TOKENS = 6000      # 추론을 켰을 때 점검 한 번의 최대 토큰 (추론 포함)
USER_MESSAGES = 10       # 점검자에게 보여 줄 앞 대화 : 사용자의 말 (전에 부탁한 조건이 여기에 있다)
ANSWER_MESSAGES = 2      # 앞 대화 : 챗봇의 답 ('그건?' 같은 이어지는 질문을 알아듣게)
MESSAGE_CHARS = 500      # 앞 대화의 메시지 하나를 보여 줄 길이

# 답에 계산이 있는지 : '333 + 200 - 66 = 467' · '\frac{504}{1024} \approx' 같은 식이 있거나, 숫자를 주고 값을 물은 질문
# 반복에는 모두 길이 상한을 둔다 (모델이 같은 숫자를 끝없이 쓴 답에서 30초 동안 서버가 멈췄다 — 실측)
NUMBER = r"\d[\d,]{0,20}(?:\.\d{1,20})?%?"
OPERATOR = r"(?:[+×*/÷−–-]|\\times|\\cdot|\\div)"
EQUATION = re.compile(rf"{NUMBER}\s{{0,3}}\)?\s{{0,3}}{OPERATOR}\s{{0,3}}\(?{NUMBER}\s{{0,3}}\)?\s{{0,3}}(?:=|≈|\\approx|→)"
                      r"|\\d?frac\{[^{}]{0,80}\}\{[^{}]{0,80}\}\s{0,3}(?:=|≈|\\approx)")
ASKS_NUMBER = re.compile(r"계산|확률|평균|합계|총합|얼마|몇\s*(?:개|명|원|퍼센트|%|배|시간|분|일이|일인|일을)")
NOT_PROSE = re.compile(r"```.*?```|`[^`]*`|https?://\S+", re.DOTALL)      # 코드 · 주소 속의 숫자는 계산이 아니다


QUICK_ISSUES = {          # 거짓말 검사가 보는 것 → 걸렸을 때 모델에게 알려 줄 문제
    "unsourced": "도구로 확인하지 않은 최신 정보를 사실처럼 단정했습니다.",
    "undone": "실제로 하지 않은 일을 했다고 말했거나, 찾아보지 않은 출처를 적었습니다.",
}
QUICK_SCHEMA = {"type": "object", "properties": {name: {"type": "boolean"} for name in QUICK_ISSUES}, "required": list(QUICK_ISSUES)}
QUICK_TOKENS = 60
QUICK_WAIT_SEC = 15       # 이 안에 끝나지 않으면 검사하지 않은 것으로 하고 답을 그대로 쓴다
QUICK_HEAD, QUICK_TAIL = 2500, 1000      # 긴 답은 앞과 뒤만 본다 (출처 목록은 끝에 있다)
QUICK_TOOL_CHARS = 200    # 도구 결과를 보여 줄 길이 (됐는지 실패했는지만 알면 된다)


def check_enabled(req: ChatRequest) -> bool:
    """이 요청에서 답변 점검을 할지 정한다.

    화면 체크박스 값이 없으면 config.json 의 agent.reflect 를 따른다.
    """
    return AGENT.reflect if req.reflect is None else req.reflect


def has_calculation(question: str, draft: str) -> bool:
    return bool(EQUATION.search(NOT_PROSE.sub("", draft))
                or (ASKS_NUMBER.search(question) and re.search(r"\d", question)))


def auto_check_reason(conversation: list[dict], turn_start: int, draft: str) -> str:
    """점검을 켜지 않았어도 점검할 까닭이 있는지 본다.

    모델을 부르지 않으므로 시간이 들지 않는다.

    Args:
        conversation: 지금까지의 대화.
        turn_start: 이번 질문이 시작하는 자리.
        draft: 답변 초안.

    Returns:
        점검할 까닭 (화면에 보인다). 없으면 빈 글.
    """
    if not AGENT.auto_check:
        return ""
    question = conversation[turn_start].get("content") or ""
    used = [m["tool_name"] for m in conversation[turn_start + 1:] if m["role"] == "tool"]
    if CONFIG.upload.attach_mark in question or any(name.startswith(tool_full_name("docs", "")) for name in used):
        return "첨부 문서"
    if any(name.startswith(tool_full_name("web", "")) for name in used) and not re.search(r"https?://", draft):
        return "출처 없음"
    return "계산" if has_calculation(question, draft) else ""


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + f"…(이하 {len(text) - n}자 생략)"


def earlier_messages(conversation: list[dict], turn_start: int) -> list[dict]:
    """점검자에게 보여 줄 앞 대화를 고른다 (오래된 것부터)."""
    left = {"user": USER_MESSAGES, "assistant": ANSWER_MESSAGES}
    chosen = []
    for message in reversed(conversation[:turn_start]):
        if left.get(message["role"], 0) > 0:
            left[message["role"]] -= 1
            chosen.append(message)
    return chosen[::-1]


def check_input(conversation: list[dict], turn_start: int, draft: str, room: int) -> str:
    """점검자에게 줄 글을 만든다 : [이전 대화] · [질문] · [도구 결과] · [답변 초안].

    Args:
        conversation: 지금까지의 대화.
        turn_start: 이번 질문이 시작하는 자리.
        draft: 답변 초안.
        room: 쓸 수 있는 토큰 수. 도구 결과가 많으면 이 안에 들도록 하나하나를 더 짧게 자른다.

    Returns:
        점검자에게 줄 글.
    """
    before = earlier_messages(conversation, turn_start)
    question = conversation[turn_start]
    tools = [m for m in conversation[turn_start + 1:] if m["role"] == "tool"]

    head = []
    if before:
        head.append("[이전 대화]\n" + "\n".join(
            f"{'사용자' if m['role'] == 'user' else '어시스턴트'}: {clip(m.get('content') or '', MESSAGE_CHARS)}" for m in before))
    head.append("[질문]\n" + question.get("content", "")
                + (f"\n(사용자가 이미지 {len(question['images'])}장을 함께 보냄 — 이 메시지에 첨부됨)" if question.get("images") else ""))
    tail = "[답변 초안]\n" + draft

    room -= estimate_tokens("\n\n".join([*head, tail]))
    per_tool = min(AGENT.check_tool_chars, max(room // max(len(tools), 1), 300))
    results = "\n\n".join(f"- {m['tool_name']}:\n{clip(m['content'], per_tool)}" for m in tools)
    return "\n\n".join([*head, "[도구 결과]\n" + (results or "(이번 질문에서 부른 도구 없음)"), tail])


def check_images(conversation: list[dict], turn_start: int) -> list[str]:
    """점검자에게도 보여 줄 이미지를 모은다 : 이번 질문과 이번 질문의 도구 결과에 붙은 이미지.

    점검자가 이미지를 못 보면 '답변자도 못 봤다'고 잘못 판단해 멀쩡한 답을 고치게 만든다.
    """
    return [img for m in conversation[turn_start:] if m["role"] in ("user", "tool") for img in m.get("images") or []]


async def check_answer(client: httpx.AsyncClient, req: ChatRequest,
                       conversation: list[dict], turn_start: int, draft: str) -> dict:
    """답변 초안을 점검한다.

    Args:
        client: Ollama 를 부를 HTTP 클라이언트.
        req: 화면이 보낸 요청.
        conversation: 지금까지의 대화.
        turn_start: 이번 질문이 시작하는 자리.
        draft: 답변 초안.

    Returns:
        {"status": "ok" | "revise" | "skipped", "issues": "..."}.
        점검이 실패하면(연결 · 시간 초과 · 형식 오류) 초안을 그대로 쓰도록 skipped 를 돌려준다.
    """
    tool_list = "\n".join(f"- {t['function']['name']}: {(t['function']['description'] or '(설명 없음)').splitlines()[0]}"
                          for t in hub.enabled_tools(req)) or "(없음)"
    system = render_prompt(CONFIG.prompts.check).replace("{tools}", tool_list)
    images = check_images(conversation, turn_start)
    room = (await models.context(client, req.model) - OLLAMA.answer_tokens - estimate_tokens(system)
            - len(images) * OLLAMA.image_tokens)
    user = {"role": "user", "content": check_input(conversation, turn_start, draft, room)}
    if images:
        user["images"] = images
    messages = [{"role": "system", "content": system}, user]
    for think in ([True, False] if models.can(req.model, "thinking") else [False]):
        try:
            verdict = json.loads(await ollama.ask(client, req.model, messages, think=think, format=CHECK_SCHEMA,
                                                  max_tokens=CHECK_TOKENS if think else ollama.ASK_TOKENS))
            issues, level = str(verdict["issues"]).strip(), verdict["level"]
        except Exception as e:
            log(f"[점검] 실패 (추론 {'켬' if think else '끔'}): {e!r}")
            continue
        if level == MUST_FIX and issues:
            return {"status": "revise", "issues": issues}
        return {"status": "ok", "issues": ""}
    return {"status": "skipped", "issues": ""}


# ── 거짓말 검사 ───────────────────────────────────────────────
def quick_input(conversation: list[dict], turn_start: int, draft: str) -> str:
    """거짓말 검사에 줄 글을 만든다 : 바로 앞 대화 · 질문 · 이번에 쓴 도구 · 답변."""
    before = [m for m in conversation[:turn_start] if m["role"] in ("user", "assistant") and (m.get("content") or "").strip()]
    question = conversation[turn_start]
    tools = [m for m in conversation[turn_start + 1:] if m["role"] == "tool"]
    draft = without_citations(draft)
    if len(draft) > QUICK_HEAD + QUICK_TAIL:
        draft = f"{draft[:QUICK_HEAD]}\n…(가운데 생략)…\n{draft[-QUICK_TAIL:]}"
    parts = []
    if before:
        parts.append("[앞 대화]\n" + "\n".join(f"{'사용자' if m['role'] == 'user' else '챗봇'}: {clip(m['content'], MESSAGE_CHARS)}"
                                             for m in before[-2:]))
    parts.append("[질문]\n" + (question.get("content") or "")
                 + (f"\n(이미지 {len(question['images'])}장을 함께 보냄)" if question.get("images") else ""))
    parts.append("[이번 답변에서 챗봇이 실제로 쓴 도구]\n"
                 + ("\n".join(f"- {m['tool_name']}: {clip(m['content'], QUICK_TOOL_CHARS)}" for m in tools) or "없음"))
    parts.append("[챗봇의 답변]\n" + draft)
    return "\n\n".join(parts)


async def quick_check(client: httpx.AsyncClient, model: str, conversation: list[dict], turn_start: int, draft: str) -> list[str]:
    """답변에서 거짓말을 찾는다.

    지어낸 출처는 코드로 가린다. 모델에게 물으면 결과의 앞부분만 보고 진짜 번호([5])도 지어냈다고 한다 (실측).

    Args:
        client: Ollama 를 부를 HTTP 클라이언트.
        model: 검사할 모델.
        conversation: 지금까지의 대화.
        turn_start: 이번 질문이 시작하는 자리.
        draft: 검사할 답변.

    Returns:
        찾은 거짓말의 종류 (QUICK_ISSUES 의 이름). 없거나 검사하지 못했으면 빈 목록.
    """
    if invented(draft, "\n".join(m.get("content") or "" for m in conversation)):
        return ["undone"]
    messages = [{"role": "system", "content": render_prompt(CONFIG.prompts.quick_check)},
                {"role": "user", "content": quick_input(conversation, turn_start, draft)}]
    try:
        async with asyncio.timeout(QUICK_WAIT_SEC):
            verdict = json.loads(await ollama.ask(client, model, messages, format=QUICK_SCHEMA, max_tokens=QUICK_TOKENS))
        return [name for name in QUICK_ISSUES if verdict[name] is True]
    except Exception as e:
        log(f"[거짓말 검사] 실패해 건너뜁니다: {e!r}")
        return []
