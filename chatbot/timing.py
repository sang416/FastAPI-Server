"""
답변에 걸릴 시간 어림 ("생각 중..." 아래의 '예상')

  답변을 저장할 때 걸린 시간(seconds)과 조건(timing)을 함께 남기고,
  다음 질문 때 조건이 비슷한 최근 답변들의 중간값을 예상 시간으로 쓴다.
  같은 컴퓨터가 모두 답하므로 사용자를 가리지 않고 시간만 본다 (글은 읽지 않는다).
"""

from statistics import median

from chatbot.mcp_hub import hub
from chatbot.review import check_enabled
from chatbot.schema import ChatRequest
from config import CONFIG

ENOUGH = 3      # 같은 조건의 기록이 이만큼 있으면 그것만으로 어림한다
RECENT = 20     # 최근 것 몇 개의 중간값을 쓸지


def timing_conditions(req: ChatRequest) -> dict:
    """걸리는 시간을 크게 바꾸는 조건들."""
    last = req.messages[-1] if req.messages else None
    return {
        "model": CONFIG.ollama.model,
        "think": req.think,
        "check": check_enabled(req),
        "attach": bool(last and (last.images or CONFIG.upload.attach_mark in last.content)),
        "switches": sorted(s for s, c in hub.servers.items() if c.switch and hub.active(s, req)),
    }


def expected_seconds(past: list[dict], now: dict) -> float | None:
    """past : 최근 → 오래된 순의 [{"seconds", "timing"}].  now 와 조건이 같은 것부터 찾고, 모자라면 조건을 줄인다.
    같은 모델의 기록이 하나도 없으면 None."""
    for keys in (("model", "think", "check", "attach", "switches"), ("model", "think", "check"), ("model",)):
        same = [p["seconds"] for p in past if all(p["timing"].get(k) == now[k] for k in keys)]
        if len(same) >= ENOUGH:
            break
    return round(median(same[:RECENT]), 2) if same else None
