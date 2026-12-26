"""토큰 예산 : 모델에 보내는 글이 컨텍스트(num_ctx)를 넘지 않게 줄인다.

num_ctx = 시스템 프롬프트 + 도구 설명 + [ 옛 대화 + 지금 질문과 도구 결과 ] + 답변 몫(answer_tokens)
                                        └──────── fit_messages 가 맞추는 부분 ────────┘
"""

import json

from config import CONFIG

OLLAMA = CONFIG.ollama
SHORT_TOOL_CHARS = 500          # 자리가 모자랄 때 도구 결과를 이 길이까지 줄인다


def estimate_tokens(text: str) -> int:
    """토크나이저 없이 토큰 수를 어림한다.

    ASCII 는 ascii_chars_per_token 글자당 1토큰, 그 밖(한글 등)은 글자당 계수만큼 센다.
    gemma4 실측으로 일반 글은 실제보다 조금 많게(안전한 쪽으로), JSON · URL 은 조금 적게 나온다.
    """
    ascii_chars = sum(1 for c in text if c < "\x80")
    return int(ascii_chars / OLLAMA.ascii_chars_per_token
               + (len(text) - ascii_chars) * OLLAMA.non_ascii_tokens_per_char) + 1


def message_tokens(msg: dict) -> int:
    """메시지 하나의 토큰 수를 어림한다.

    본문 + 추론 + 도구 요청 + 이미지 + 역할 표시 몫(4).
    """
    tokens = 4 + estimate_tokens(msg.get("content") or "") + estimate_tokens(msg.get("thinking") or "")
    if msg.get("tool_calls"):
        tokens += estimate_tokens(json.dumps(msg["tool_calls"], ensure_ascii=False))
    return tokens + len(msg.get("images") or []) * OLLAMA.image_tokens


def room_for_messages(system: str, tools: list[dict], num_ctx: int | None = None) -> int:
    """대화에 쓸 수 있는 토큰 수를 구한다.

    Args:
        system: 시스템 프롬프트.
        tools: 모델에게 줄 도구 정의들.
        num_ctx: 컨텍스트 크기. 모델마다 다르므로 models.context() 의 값을 넘긴다. 없으면 config 값.

    Returns:
        컨텍스트에서 시스템 프롬프트 · 도구 설명 · 답변 몫을 뺀 토큰 수.
    """
    fixed = estimate_tokens(system) + estimate_tokens(json.dumps(tools, ensure_ascii=False))
    return max((num_ctx or OLLAMA.num_ctx) - OLLAMA.answer_tokens - fixed, 0)


def fit_messages(conversation: list[dict], turn_start: int, room: int) -> tuple[list[dict], int]:
    """대화를 room 토큰 안에 맞춘다. conversation 은 고치지 않는다.

    ① 지금 질문(conversation[turn_start:])은 늘 보낸다. 다만 room 을 넘으면 도구 결과를 줄인다.
    ② 남는 자리에 그 앞의 대화를 최근 것부터 넣는다 (max_history_tokens 까지).

    Args:
        conversation: 지금까지의 대화.
        turn_start: 이번 질문이 시작하는 자리.
        room: 쓸 수 있는 토큰 수.

    Returns:
        (보낼 메시지들, 뺀 옛 메시지 수).
    """
    turn = shrink_turn(conversation[turn_start:], room)
    limit = min(OLLAMA.max_history_tokens, room)
    used = sum(message_tokens(m) for m in turn)
    start = turn_start
    while start > 0:
        cost = message_tokens(conversation[start - 1])
        if used + cost > limit:
            break
        used += cost
        start -= 1
    # 잘린 앞부분이 assistant 로 시작하면 맥락이 어색하므로 user 메시지부터 시작하게 한다
    while start < turn_start and conversation[start].get("role") != "user":
        start += 1
    return conversation[start:turn_start] + turn, start


def shrink_turn(turn: list[dict], room: int) -> list[dict]:
    """이번 질문의 메시지들을 room 안에 들 때까지 줄인다.

    이미 읽고 지나간 오래된 것부터 줄인다.

    Args:
        turn: 이번 질문의 메시지들.
        room: 쓸 수 있는 토큰 수.

    Returns:
        줄인 메시지들.
    """
    turn = list(turn)

    def over() -> bool:
        return sum(message_tokens(m) for m in turn) > room

    # ① 앞 단계의 추론과 도구 결과를 오래된 것부터 줄인다 (마지막 단계 = 마지막 도구 요청과 그 결과)
    requests = [i for i, m in enumerate(turn) if m.get("tool_calls")]
    for i in range(requests[-1] if requests else 0):
        if not over():
            return turn
        turn[i] = shorten(turn[i], SHORT_TOOL_CHARS)

    # ② 그래도 넘치면 방금 받은 결과 중 가장 긴 것을 반씩 줄인다
    while over():
        longest = max((i for i, m in enumerate(turn) if m["role"] == "tool"),
                      key=lambda i: message_tokens(turn[i]), default=None)
        if longest is None:
            break
        length = len(turn[longest]["content"])
        shorter = shorten(turn[longest], max(length // 2, SHORT_TOOL_CHARS))
        if message_tokens(shorter) >= message_tokens(turn[longest]):
            break                                   # 더 줄일 것이 없다 (질문 자체가 아주 긴 경우)
        turn[longest] = shorter
    return turn


def shorten(msg: dict, max_chars: int) -> dict:
    """메시지 하나를 줄인 사본을 만든다.

    도구 결과는 앞 max_chars 글자만 남기고(이미지는 뺀다), 도구를 요청한 메시지는 추론을 뺀다.
    """
    if msg["role"] == "tool":
        if len(msg["content"]) <= max_chars and not msg.get("images"):
            return msg
        short = {k: v for k, v in msg.items() if k != "images"}
        short["content"] = msg["content"][:max_chars] + "\n…(자리가 모자라 나머지 결과를 생략함. 필요하면 도구를 다시 부르세요)"
        return short
    if msg.get("thinking"):
        return {k: v for k, v in msg.items() if k != "thinking"}
    return msg
