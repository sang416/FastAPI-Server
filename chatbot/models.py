"""고를 수 있는 모델 : Ollama 에 설치된 것 중 대화할 수 있는 모델 (화면 메뉴의 "모델").

- 기본 모델은 config.json 의 ollama.model. 화면을 새로 열면 늘 기본 모델로 시작한다.
- 고른 모델은 질문마다 요청(ChatRequest.model)에 실려 온다 → 사용자 · 기기마다 따로 고를 수 있다.
- Ollama 의 클라우드 모델은 뺀다. 이용자의 대화를 외부 AI 회사로 보내지 않는다고 안내하고 있기 때문이다.
- 외부 모델(external.py)은 소유자에게만 맨 뒤에 보인다.
"""

import time

import httpx

from chatbot import external
from chatbot.log import log
from config import CONFIG

OLLAMA = CONFIG.ollama
FRESH_SEC = 5                                     # 이 시간 안에는 Ollama 에 다시 묻지 않는다

known: dict[str, list[str] | None] = {}           # 모델 이름 → 할 수 있는 일(capabilities). None = 알 수 없음
checked_at = float("-inf")


async def installed() -> dict[str, list[str] | None]:
    """설치된 대화 모델들을 알아낸다. Ollama 에 물을 수 없으면 마지막으로 알던 목록을 쓴다."""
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


async def choices(user_id: str) -> list[str]:
    """이 사용자의 메뉴에 보일 모델 이름들을 돌려준다. 기본 모델이 맨 앞이다."""
    outside = [external.EXTERNAL.model] if external.allowed(user_id) else []
    home = sorted(name for name in await installed() if name != OLLAMA.model and not external.is_external(name))
    return [OLLAMA.model, *home, *outside]


async def is_usable(name: str, user_id: str) -> bool:
    """화면이 보낸 모델 이름을 이 사용자가 써도 되는지 확인한다 (그의 목록에 없는 이름은 받지 않는다)."""
    return name in await choices(user_id)


contexts: dict[str, int] = {}                     # 모델 이름 → 실제로 쓰이는 컨텍스트 크기


async def context(client: httpx.AsyncClient, name: str) -> int:
    """이 모델에 실제로 쓰이는 컨텍스트 크기를 알아낸다.

    Ollama 는 num_ctx 가 모델의 최대보다 크면 모델의 최대로 줄여서 올린다 (예: 27B · 9B 는 262144).
    토큰 예산(tokens.py · review.py)을 이 크기로 잡아야 대화가 넘쳐 시스템 프롬프트가 잘리지 않는다.

    Args:
        client: Ollama 를 부를 HTTP 클라이언트.
        name: 모델 이름.

    Returns:
        min(config 의 num_ctx, 모델이 배운 최대 길이).
    """
    if name not in contexts:
        try:
            r = await client.post(f"{OLLAMA.url}/api/show", json={"model": name}, timeout=5)
            r.raise_for_status()
            info = r.json().get("model_info") or {}
        except (httpx.HTTPError, ValueError) as e:
            log(f"[모델] {name} 의 최대 길이를 알지 못해 num_ctx 로 봅니다: {e!r}")
            return OLLAMA.num_ctx                 # 기억하지 않는다 → 다음 질문 때 다시 묻는다
        trained = next((v for k, v in info.items() if k.endswith(".context_length") and isinstance(v, int)), None)
        contexts[name] = min(OLLAMA.num_ctx, trained) if trained else OLLAMA.num_ctx
    return contexts[name]


def can(name: str, ability: str) -> bool:
    """모델이 어떤 일을 할 수 있는지 알아낸다.

    Args:
        name: 모델 이름.
        ability: "tools" 또는 "thinking".

    Returns:
        할 수 있는지. 모르면 할 수 있다고 본다.
    """
    caps = known.get(name)
    return caps is None or ability in caps
