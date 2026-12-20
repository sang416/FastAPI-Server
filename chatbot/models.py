"""
고를 수 있는 모델 : Ollama 에 설치된 것 중 대화할 수 있는 모델 (화면 오른쪽 위의 드롭다운)

- 기본 모델은 config.json 의 ollama.model. 화면을 새로 열면 늘 기본 모델로 시작한다.
- 고른 모델은 질문마다 요청(ChatRequest.model)에 실려 온다 → 사용자 · 기기마다 따로 고를 수 있다.
- Ollama 의 클라우드 모델은 뺀다. 대화를 외부 AI 회사로 보내지 않는다고 안내하고 있기 때문이다.
"""

import time

import httpx

from chatbot.log import log
from config import CONFIG

OLLAMA = CONFIG.ollama
FRESH_SEC = 5                                     # 이 시간 안에는 Ollama 에 다시 묻지 않는다

known: dict[str, list[str] | None] = {}           # 모델 이름 → 할 수 있는 일(capabilities). None = 알 수 없음
checked_at = float("-inf")


async def installed() -> dict[str, list[str] | None]:
    """설치된 대화 모델들. Ollama 에 물을 수 없으면 마지막으로 알던 목록."""
    global known, checked_at
    if time.monotonic() - checked_at < FRESH_SEC:
        return known
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.get(f"{OLLAMA.url}/api/tags")
            r.raise_for_status()
            found = {m["name"]: m.get("capabilities") for m in r.json().get("models", [])
                     if not (m.get("remote_host") or m.get("remote_model"))}
    except (httpx.HTTPError, ValueError) as e:
        log(f"[모델] 목록을 받지 못했습니다: {e!r}")
        return known
    known = {name: caps for name, caps in found.items() if caps is None or "completion" in caps}   # 임베딩 모델은 뺀다
    checked_at = time.monotonic()
    return known


async def choices() -> list[str]:
    """드롭다운에 보일 이름들. 기본 모델이 맨 앞."""
    return [OLLAMA.model, *sorted(name for name in await installed() if name != OLLAMA.model)]


async def is_usable(name: str) -> bool:
    """화면이 보낸 모델 이름을 써도 되는지 (목록에 없는 이름은 받지 않는다)."""
    return name in await choices()


def can(name: str, ability: str) -> bool:
    """모델이 ability("tools" · "thinking")를 할 수 있는지. 모르면 할 수 있다고 본다."""
    caps = known.get(name)
    return caps is None or ability in caps
