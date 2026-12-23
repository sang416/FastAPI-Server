"""시스템 프롬프트 만들기 : config.json 의 기본 글 + mcp_servers.json 의 서버별 안내."""

import re
from datetime import datetime

from chatbot import models
from chatbot.database import db
from chatbot.log import log
from chatbot.mcp_hub import hub
from chatbot.schema import ChatRequest
from config import CONFIG, tool_full_name


def now_text() -> str:
    """서버 시간대의 지금 시각. 예) '2026-12-07 21:55 월요일 (KST)'"""
    t = datetime.now().astimezone()
    return f"{t:%Y-%m-%d %H:%M} {'월화수목금토일'[t.weekday()]}요일 ({t.tzname()})"


def render_prompt(lines: list[str], server: str | None = None) -> str:
    """줄 목록을 이어 붙이고 자리표시자를 채운다.
      {attach_mark} → 첨부 목록 머리말,  {tool:이름} → 그 서버의 전체 도구 이름 (예: docs__read_document)
      {now}         → 이 요청을 받은 시각 (모델이 학습 시점이나 옛 대화의 날짜를 '지금'으로 착각하지 않게)"""
    text = "\n".join(lines).replace("{attach_mark}", CONFIG.upload.attach_mark)
    if "{now}" in text:
        text = text.replace("{now}", now_text())
    if server:
        text = re.sub(r"\{tool:([\w-]+)\}", lambda m: tool_full_name(server, m.group(1)), text)
    return text


async def build_system_prompt(req: ChatRequest, user_id: str) -> str:
    """기본 프롬프트 + 서버마다 (켜짐 → prompt / 꺼짐·연결 안 됨 → prompt_off) + 이전 대화 기록 + system_tail + (추론을 켰으면) think.

    순서 : 매번 같은 부분을 앞에, 바뀌는 부분(이전 대화 기록 · 요청 시각)을 뒤에 둔다.
    앞부분이 같으면 재사용하는 엔진(llama.cpp 등)에서는 그만큼 계산이 줄어든다 (프롬프트 캐시).
    참고 : 지금 쓰는 Ollama 0.40 MLX 엔진은 '지난 요청을 그대로 늘린 요청'만 재사용한다 (실측).
          한 질문 안의 도구 단계는 빠르지만, 새 질문은 시스템 프롬프트 + 도구 설명(약 4,600토큰)을
          매번 새로 계산해 첫 글자까지 9초쯤 걸린다."""
    parts = [render_prompt(CONFIG.prompts.system)]
    for sname, cfg in hub.servers.items():
        active = hub.active(sname, req)
        lines = cfg.prompt if active else (cfg.prompt_off if cfg.switch else [])
        if not lines:
            continue
        part = render_prompt(lines, sname)
        if active and cfg.inject_memory:     # 최근 대화 기록을 안내 바로 뒤에
            try:
                part += "\n" + await db.load_memory(user_id, req.session_id)
            except Exception as e:
                log(f"[DB] 이전 대화 불러오기 실패: {e!r}")
        parts.append(part)
    if CONFIG.prompts.system_tail:
        parts.append(render_prompt(CONFIG.prompts.system_tail))
    if req.think and models.can(req.model, "thinking") and CONFIG.prompts.think:
        parts.append(render_prompt(CONFIG.prompts.think))
    return "\n\n".join(parts)
