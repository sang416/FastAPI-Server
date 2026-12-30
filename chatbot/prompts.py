"""시스템 프롬프트 만들기 : config.json 의 기본 글 + mcp_servers.json 의 서버별 안내."""

import re
from datetime import datetime

from chatbot import models
from chatbot.database import db
from chatbot.log import log
from chatbot.mcp_hub import hub
from chatbot.schema import ChatRequest
from config import CONFIG, ExternalModel, tool_full_name


def now_text() -> str:
    """서버 시간대의 지금 시각을 적는다. 예) '2026-12-07 21:55 월요일 (KST)'."""
    t = datetime.now().astimezone()
    return f"{t:%Y-%m-%d %H:%M} {'월화수목금토일'[t.weekday()]}요일 ({t.tzname()})"


def today_text() -> str:
    """오늘 날짜를 적는다. 예) '2026-12-07 월요일 (KST)'."""
    t = datetime.now().astimezone()
    return f"{t:%Y-%m-%d} {'월화수목금토일'[t.weekday()]}요일 ({t.tzname()})"


def render_prompt(lines: list[str], server: str | None = None) -> str:
    """줄 목록을 이어 붙이고 자리표시자를 채운다.

        {attach_mark} → 첨부 목록 머리말
        {tool:이름}   → 그 서버의 전체 도구 이름 (예: docs__read_document)
        {today}       → 오늘 날짜 (모델이 학습 시점이나 옛 대화의 날짜를 '지금'으로 착각하지 않게)
        {now}         → 지금 시각. 점검자의 프롬프트에만 쓴다 (매분 바뀌므로 — build_system_prompt 참고)

    Args:
        lines: 프롬프트의 줄들.
        server: {tool:이름} 을 채울 때 쓸 서버 이름.

    Returns:
        완성된 글.
    """
    text = "\n".join(lines).replace("{attach_mark}", CONFIG.upload.attach_mark)
    text = text.replace("{today}", today_text())
    if "{now}" in text:
        text = text.replace("{now}", now_text())
    if server:
        text = re.sub(r"\{tool:([\w-]+)\}", lambda m: tool_full_name(server, m.group(1)), text)
    return text


async def build_system_prompt(req: ChatRequest, user_id: str, outside: ExternalModel | None = None, memory: bool = True) -> str:
    """시스템 프롬프트를 만든다.

    기본 프롬프트 + 서버마다 (켜짐 → prompt / 꺼짐·연결 안 됨 → prompt_off) + 이전 대화 기록 + system_tail + (추론을 켰으면) think.

    모델은 지난 요청과 앞에서부터 똑같은 데까지만 다시 쓰고, 달라진 곳부터는 뒤의 대화까지 모두 새로 읽는다 (1만 토큰에 11초쯤 — 실측).
    → 자주 바뀌는 값을 넣지 않는다. 지금 시각도 넣지 않고 날짜만 적는다 (시각은 모델이 도구로 확인한다).

    Args:
        req: 화면이 보낸 요청 (스위치 값이 들어 있다).
        user_id: 이전 대화를 읽어 올 사용자.
        outside: 외부 모델에게 보낼 것이면 그 모델의 설정. 그러면 다른 대화의 기록을 넣지 않고, 그 모델에게 줄 안내를 붙인다.
        memory: False 면 다른 대화의 기록을 넣지 않는다 (지금 대화만 파일로 저장할 때).

    Returns:
        시스템 프롬프트.
    """
    parts = [render_prompt(CONFIG.prompts.system)]
    for sname, cfg in hub.servers.items():
        active = hub.active(sname, req)
        lines = cfg.prompt if active else (cfg.prompt_off if cfg.switch else [])
        if not lines or ((outside or not memory) and cfg.inject_memory):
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
    if outside and outside.prompt:
        parts.append(render_prompt(outside.prompt))
    if req.think and not outside and models.can(req.model, "thinking") and CONFIG.prompts.think:
        parts.append(render_prompt(CONFIG.prompts.think))
    return "\n\n".join(parts)
