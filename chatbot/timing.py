"""답변에 걸릴 시간 어림 ("생각 중..." 아래의 진행 막대).

답변을 저장할 때 걸린 시간(seconds)과 조건(timing)을 함께 남기고,
다음 질문 때 조건이 비슷한 최근 답변들의 '분포'를 화면에 보낸다.
  past_seconds : 걸린 시간들 (초, 작은 → 큰 순)
  past_chars   : 그 답변들의 글자 수 (작은 → 큰 순)
화면(static/js/eta.js)은 이 분포로
  ① 생성 전  : 이미 지난 시간보다 오래 걸린 기록들의 중간값을 예상으로 쓰고 (시간이 지날수록 고쳐 잡는다)
  ② 생성 중  : 받은 글자 수 · 속도와 past_chars 로 남은 시간을 다시 잰다.
같은 컴퓨터가 모두 답하므로 사용자를 가리지 않고 시간과 글자 수만 본다 (글은 읽지 않는다).
질문 길이는 쓰지 않는다 : 지난 기록에서 걸린 시간과의 상관이 약했다 (기본 모델 0.14, 답변 길이는 0.48).
"""

from chatbot.mcp_hub import hub
from chatbot.review import check_enabled
from chatbot.schema import ChatRequest
from config import CONFIG

ENOUGH = 3      # 같은 조건의 기록이 이만큼 있으면 그것만으로 어림한다
RECENT = 20     # 최근 것 몇 개의 분포를 쓸지


def timing_conditions(req: ChatRequest) -> dict:
    """걸리는 시간을 크게 바꾸는 조건들을 모은다."""
    last = req.messages[-1] if req.messages else None
    return {
        "model": req.model,
        "think": req.think,
        "check": check_enabled(req),
        "attach": bool(last and (last.images or CONFIG.upload.attach_mark in last.content)),
        "switches": sorted(s for s, c in hub.servers.items() if c.switch and hub.switch_on(s, req)),
    }


def similar(past: list[dict], now: dict) -> list[dict]:
    """이번 질문과 조건이 같은 기록부터 찾고, 모자라면 조건을 줄인다.

    Args:
        past: 최근 → 오래된 순의 [{"seconds", "chars", "timing"}].
        now: 이번 질문의 조건.

    Returns:
        참고할 기록들. 같은 모델의 기록이 하나도 없으면 빈 목록.
    """
    for keys in (("model", "think", "check", "attach", "switches"), ("model", "think", "check"), ("model",)):
        same = [p for p in past if all(p["timing"].get(k) == now[k] for k in keys)]
        if len(same) >= ENOUGH:
            break
    return same[:RECENT]


def expectation(past: list[dict], now: dict) -> dict | None:
    """화면에 보낼 예상 이벤트를 만든다.

    Args:
        past: 최근 답변들의 기록 (Database.recent_timings).
        now: 이번 질문의 조건.

    Returns:
        예상 이벤트. 참고할 기록이 없으면 None.
    """
    same = similar(past, now)
    if not same:
        return None
    return {"past_seconds": sorted(round(p["seconds"], 2) for p in same),
            "past_chars": sorted(p["chars"] for p in same if p.get("chars")),
            "check": now["check"]}        # 점검을 하면 답변 글이 끝난 뒤에도 시간이 더 걸린다
