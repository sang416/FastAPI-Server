"""
답변 점검 (ReAct 의 마지막 확인 : Reflection)

최종 답변 초안이 나오면, 같은 모델에게 '점검자' 역할로 한 번 더 묻는다.
  입력  : 질문 · 이번 질문에서 받은 도구 결과 · 답변 초안 (+ 바로 앞 대화 몇 개)
  출력  : {"issues": "문제 설명 (없으면 빈 글)", "ok": true/false}  ← Ollama 의 format(JSON 스키마)으로 강제
  issues 를 먼저 쓰게 해야 '문제를 적어 놓고 ok=true' 같은 모순이 줄어든다 (gemma4 실측)
문제가 있으면 그 내용을 붙여 에이전트 루프를 이어 간다 → 모델이 필요하면 도구를 더 쓰고 답을 고쳐 쓴다.
"""

import json

import httpx

from chatbot import models, ollama
from chatbot.log import log
from chatbot.mcp_hub import hub
from chatbot.prompts import render_prompt
from chatbot.schema import ChatRequest
from chatbot.tokens import estimate_tokens
from config import CONFIG

AGENT = CONFIG.agent
OLLAMA = CONFIG.ollama

CHECK_SCHEMA = {
    "type": "object",
    "properties": {"issues": {"type": "string", "description": "고쳐야 할 문제. 없으면 빈 문자열"},
                   "ok": {"type": "boolean"}},
    "required": ["issues", "ok"],
}


def check_enabled(req: ChatRequest) -> bool:
    """이 요청에서 답변 점검을 할지. 화면 체크박스 값이 없으면 config.json 의 agent.reflect."""
    return AGENT.reflect if req.reflect is None else req.reflect



def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + f"…(이하 {len(text) - n}자 생략)"


def check_input(conversation: list[dict], turn_start: int, draft: str, room: int) -> str:
    """점검자에게 줄 글 : [이전 대화] · [질문] · [도구 결과] · [답변 초안].
    도구 결과가 많으면 room 토큰 안에 들도록 하나하나를 더 짧게 자른다."""
    before = conversation[max(turn_start - 4, 0):turn_start]          # 지금 질문 바로 앞의 대화 4개까지
    question = conversation[turn_start]
    tools = [m for m in conversation[turn_start + 1:] if m["role"] == "tool"]

    head = []
    if before:
        head.append("[이전 대화]\n" + "\n".join(
            f"{'사용자' if m['role'] == 'user' else '어시스턴트'}: {clip(m.get('content') or '', 500)}" for m in before))
    head.append("[질문]\n" + question.get("content", "")
                + (f"\n(사용자가 이미지 {len(question['images'])}장을 함께 보냄 — 이 메시지에 첨부됨)" if question.get("images") else ""))
    tail = "[답변 초안]\n" + draft

    room -= estimate_tokens("\n\n".join([*head, tail]))
    per_tool = min(AGENT.check_tool_chars, max(room // max(len(tools), 1), 300))
    results = "\n\n".join(f"- {m['tool_name']}:\n{clip(m['content'], per_tool)}" for m in tools)
    return "\n\n".join([*head, "[도구 결과]\n" + (results or "(이번 질문에서 부른 도구 없음)"), tail])


def check_images(conversation: list[dict], turn_start: int) -> list[str]:
    """점검자에게도 보여 줄 이미지 : 이번 질문과 이번 질문의 도구 결과에 붙은 이미지.
    (점검자가 이미지를 못 보면 '답변자도 못 봤다'고 잘못 판단해 멀쩡한 답을 고치게 만든다)"""
    return [img for m in conversation[turn_start:] if m["role"] in ("user", "tool") for img in m.get("images") or []]


async def check_answer(client: httpx.AsyncClient, req: ChatRequest,
                       conversation: list[dict], turn_start: int, draft: str) -> dict:
    """답변 초안을 점검한다.  돌려주는 값: {"status": "ok" | "revise" | "skipped", "issues": "..."}
    점검이 실패하면(연결 · 시간 초과 · 형식 오류) 초안을 그대로 쓰도록 skipped 를 돌려준다."""
    tool_list = "\n".join(f"- {t['function']['name']}: {(t['function']['description'] or '(설명 없음)').splitlines()[0]}"
                          for t in hub.enabled_tools(req)) or "(없음)"
    system = render_prompt(CONFIG.prompts.check).replace("{tools}", tool_list)
    images = check_images(conversation, turn_start)
    room = (await models.context(client, req.model) - OLLAMA.answer_tokens - estimate_tokens(system)
            - len(images) * OLLAMA.image_tokens)
    user = {"role": "user", "content": check_input(conversation, turn_start, draft, room)}
    if images:
        user["images"] = images
    try:
        reply = await ollama.ask(client, req.model, [{"role": "system", "content": system}, user], format=CHECK_SCHEMA)
        verdict = json.loads(reply)
        issues = str(verdict.get("issues") or "").strip()
    except Exception as e:
        log(f"[점검] 실패, 초안을 그대로 씁니다: {e!r}")
        return {"status": "skipped", "issues": ""}
    if issues.lower() in ("none", "없음", "-"):                    # '문제 없음'을 글로 적는 경우
        issues = ""
    if verdict.get("ok") and not issues:                          # 문제를 적었으면 ok 라고 해도 고친다
        return {"status": "ok", "issues": ""}
    return {"status": "revise", "issues": issues or "점검자가 문제가 있다고 판단함 (내용 없음)"}
