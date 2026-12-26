"""점수 매기기 : 질문 하나 → 항목별 점수(0~1) → 전체 점수(0~100) → 두 결과 비교."""

import math
import random
from collections.abc import Awaitable, Callable, Iterable
from statistics import mean, median
from typing import Any

from evals.checks import contexts, foreign_letters, foreign_words, matches, picture_text, right_forms, unseen_links
from evals.judge import Judge, JudgeError

WEIGHTS = {"정확도": 50, "속도": 25, "다양성": 15, "그림": 10}                                    # 합이 100
ACCURACY = {"정답": 0.35, "충실도": 0.2, "관련성": 0.15, "검색정밀": 0.1, "한국어": 0.2}           # 매기지 않은 항목은 빼고 나눈다
PICTURE = {"그림 나옴": 0.3, "그림 내용": 0.25, "글과 맞음": 0.2, "글 설명": 0.25}
# (이보다 빠르면 100점, 이보다 느리면 0점) 초. 사이는 로그로 잇는다 : 10초 → 20초와 20초 → 40초를 같은 차이로 본다
FIRST_SEC, TOTAL_SEC, PICTURE_SEC = (2, 30), (10, 120), (45, 240)
WEAKEST = 3                # 다양성에서 보는 '가장 약한 분야'의 수
SHOWN, BEFORE_FIX = 0.7, 0.3     # 한국어 점수의 비중 : 다 고친 답 · 앱이 고치기 전의 글 (화면에 흘러나올 때 잠깐 보인다)


def average(values: Iterable[float | None]) -> float | None:
    values = [v for v in values if v is not None]
    return mean(values) if values else None


def weighted(parts: dict[str, float | None], weights: dict[str, float]) -> float | None:
    """가중 평균을 낸다. 값이 None 인 항목은 비중째로 뺀다."""
    used = {k: w for k, w in weights.items() if parts.get(k) is not None}
    return sum(parts[k] * w for k, w in used.items()) / sum(used.values()) if used else None


def fewer(count: int) -> float:
    """잘못이 적을수록 높은 점수를 준다.

    잘못이 없으면 1, 하나면 2/3, 둘이면 1/2, 넷이면 1/3 … 많아도 0 이 되지 않아 줄어든 것이 점수에 드러난다.
    """
    return 1 / (1 + count / 2)


def speed(seconds: float | None, best_worst: tuple[float, float]) -> float:
    best, worst = best_worst
    if seconds is None:
        return 0.0
    return min(max(math.log(worst / max(seconds, 0.01)) / math.log(worst / best), 0.0), 1.0)


# ── 질문 하나 ────────────────────────────────────────────────
async def grade(judge: Judge, q: dict, answer: dict) -> dict:
    """질문 하나를 채점한다.

    Args:
        judge: 채점 모델.
        q: 대표 질문 (questions.json 의 항목).
        answer: ask_one 이 받은 답.

    Returns:
        항목별 점수(0~1). 매길 수 없는 항목은 None.
    """
    result = {"id": q["id"], "field": q["field"], "seconds": answer["seconds"], "first_sec": answer["first_sec"], "failed": []}
    text, question = answer["answer"], q["question"]

    async def judged[T](name: str, ask: Awaitable[T]) -> T | None:
        try:
            return await ask
        except JudgeError as e:
            result["failed"].append(f"{name}: {e}")
            return None

    if not text or answer["error"]:                          # 답을 못 했으면 모두 0점
        result |= {k: 0.0 for k in ("정답", "관련성", "한국어")} | {"충실도": None, "검색정밀": None}
        result |= {"속도": 0.0, "모양": 0.0 if q.get("forms") else None, "missed": q.get("points", []), "errors": [], "links": [], "stray": [], "broken": [], "raw_stray": 0}
        return result | ({k: 0.0 for k in PICTURE} if q.get("picture") else {})

    points, patterns, sources = q.get("points", []), q.get("match", []), contexts(answer)
    has = await judged("정답", judge.has_points(question, text, points)) if points else []
    found = matches(q, answer)
    result["missed"] = [p for p, ok in [*zip(points, has or []), *zip(patterns, found)] if not ok]
    errors = []
    if q.get("wrong") and (said := await judged("틀린 말", judge.says_wrong(question, text, q["wrong"]))):
        errors += [w for w, yes in zip(q["wrong"], said) if yes]
    if q.get("truth"):
        errors += await judged("틀린 말", judge.contradictions(text, q["truth"])) or []
    result["errors"] = errors
    result["정답"] = average([*map(float, has), *map(float, found)]) * fewer(len(errors)) if has is not None else None

    ground, links = [question] if q.get("grounded") else sources, unseen_links(q, answer)
    result["충실도"] = await judged("충실도", judge.faithfulness(question, text, ground)) if ground else None
    if links:                                                # 찾아보지 않고 출처를 적었으면 0점, 찾아본 것에 섞어 적었으면 깎는다
        result["충실도"] = (result["충실도"] or 0.0) * fewer(len(links))
    result["links"] = links
    found_material = [] if q.get("absent") else contexts(answer, only_retrieval=True)
    result["검색정밀"] = await judged("검색정밀", judge.precision(question, points or patterns, found_material)) if found_material else None
    result["관련성"] = await judged("관련성", judge.relevancy(question, text))

    stray = foreign_letters(q, answer, text)
    if words := foreign_words(q, text):
        stray += await judged("한국어", judge.needless_words(text, words)) or []
    broken = [] if q.get("english") else await judged("깨진 문장", judge.broken_text(text)) or []
    raw = len(foreign_letters(q, answer, answer["raw"]))
    result |= {"stray": stray, "broken": broken, "raw_stray": raw, "한국어": SHOWN * fewer(len(stray) + len(broken)) + BEFORE_FIX * fewer(raw)}

    result["모양"] = average(map(float, right_forms(q, answer)))
    if q.get("picture"):
        result["속도"] = speed(answer["seconds"], PICTURE_SEC)
        result |= await grade_picture(judged, judge, q, answer, has, sources)
    else:
        result["속도"] = (speed(answer["first_sec"], FIRST_SEC) + speed(answer["seconds"], TOTAL_SEC)) / 2
    return result


async def grade_picture(judged: Callable[[str, Awaitable[Any]], Awaitable[Any]], judge: Judge, q: dict, answer: dict,
                        has: list[bool] | None, sources: list[str]) -> dict:
    """그림이 나와야 하는 질문을 채점한다.

    그림을 보는 대신 그림에 넣은 글을 읽는다 (글자가 겹치는지 같은 것은 보지 못한다).
    """
    parts = {"그림 나옴": float(bool(answer["picture"])), "그림 내용": 0.0, "글과 맞음": 0.0, "글 설명": average(map(float, has or []))}
    if text := picture_text(answer["picture"]):
        drawn = await judged("그림 내용", judge.has_points(q["question"], text, q["points"]))
        parts["그림 내용"] = average(map(float, drawn)) if drawn is not None else None
        parts["글과 맞음"] = await judged("글과 맞음", judge.faithfulness(q["question"], text, [answer["answer"], *sources]))
    return parts


# ── 전체 ─────────────────────────────────────────────────────
def accuracy(result: dict) -> float | None:
    return weighted(result, ACCURACY)


def summary(results: list[dict]) -> dict:
    """전체 점수(0~100)와 항목별 평균을 낸다. 그림 질문이 없으면 그 비중은 빼고 나눈다."""
    fields = {}
    for r in results:
        fields.setdefault(r["field"], []).append(r["정답"])
    by_field = {f: average(v) for f, v in fields.items()}
    weakest = sorted(v for v in by_field.values() if v is not None)[:WEAKEST]
    items = {k: average(r.get(k) for r in results) for k in (*ACCURACY, "속도", "모양", *PICTURE)}
    groups = {"정확도": average(map(accuracy, results)), "속도": items["속도"],
              "다양성": average([average(weakest), items["모양"]]),
              "그림": average(weighted(r, PICTURE) for r in results if "그림 나옴" in r)}
    text_only = [r for r in results if "그림 나옴" not in r]
    pictures = [r for r in results if "그림 나옴" in r]
    return {"total": 100 * (weighted(groups, WEIGHTS) or 0), "groups": groups, "items": items, "fields": by_field,
            "first_sec": median([r["first_sec"] for r in text_only if r["first_sec"]] or [0]),
            "seconds": median([r["seconds"] for r in text_only] or [0]),
            "picture_seconds": median([r["seconds"] for r in pictures]) if pictures else None}


# ── 비교 ─────────────────────────────────────────────────────
def change(before: list[dict], after: list[dict], value: Callable[[dict], float | None]) -> tuple[float, float, float] | None:
    """같은 질문끼리의 점수 차이를 낸다.

    질문을 다시 뽑아 보는 방법(부트스트랩)으로 우연인지 가늠한다.

    Args:
        before: 고치기 전의 점수들.
        after: 고친 뒤의 점수들.
        value: 점수 하나에서 견줄 값을 꺼내는 함수.

    Returns:
        (평균, 90% 구간의 아래, 위). 견줄 질문이 없으면 None.
    """
    old = {r["id"]: value(r) for r in before}
    gaps = [value(r) - old[r["id"]] for r in after if value(r) is not None and old.get(r["id"]) is not None]
    if not gaps:
        return None
    rng = random.Random(0)                                   # 같은 결과를 비교하면 늘 같은 판단이 나오게
    means = sorted(mean(rng.choices(gaps, k=len(gaps))) for _ in range(2000))
    return mean(gaps), means[100], means[1899]


def verdict(gap: tuple[float, float, float] | None) -> str:
    if gap is None:
        return "비교할 수 없음"
    _, low, high = gap
    return "나아짐" if low > 0 else "나빠짐" if high < 0 else "차이가 분명하지 않음"
