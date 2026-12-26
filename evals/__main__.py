"""채점 명령 : python -m evals run | grade | report | compare | judge.

쓰는 법은 evals/__init__.py 에 있다.
"""

import argparse
import asyncio
import json
import logging
import re
import time
from collections.abc import Iterable
from pathlib import Path

import httpx

from config import CONFIG
from evals.ask import ask_all, load_questions
from evals.judge import JUDGE, Judge, JudgeError, examine
from evals.score import ACCURACY, PICTURE, WEIGHTS, accuracy, change, grade, summary, verdict

RESULTS = Path(__file__).parent / "results"
REASONS = {"빠진 것": "missed", "틀린 말": "errors", "확인하지 않은 출처": "links", "섞인 외국어": "stray", "깨진 문장": "broken"}


def file_of(name: str) -> Path:
    if not re.fullmatch(r"[\w.-]+", name):
        raise SystemExit("이름에는 글자 · 숫자 · . - _ 만 쓸 수 있습니다.")
    return RESULTS / f"{name}.json"


def load(name: str) -> dict:
    if not file_of(name).exists():
        raise SystemExit(f"'{name}' 결과가 없습니다. 있는 것: {', '.join(sorted(p.stem for p in RESULTS.glob('*.json'))) or '없음'}")
    return json.loads(file_of(name).read_text(encoding="utf-8"))


def save(name: str, data: dict) -> None:
    RESULTS.mkdir(exist_ok=True)
    file_of(name).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


async def run(args: argparse.Namespace) -> None:
    if file_of(args.name).exists() and not args.force:
        raise SystemExit(f"'{args.name}' 결과가 이미 있습니다. 다른 이름을 쓰거나 --force 를 붙이세요.")
    questions = load_questions(args.only.split(",") if args.only else None, args.core)
    data = {"model": args.model, "think": args.think, "reflect": args.reflect, "answers": [], "results": []}

    def keep(answer: dict) -> None:                          # 하나씩 저장해 두면 도중에 멈춰도 받은 답은 남는다
        data["answers"].append(answer)
        save(args.name, data)
    print(f"{args.model} 에게 질문 {len(questions)}개를 묻습니다.")
    await ask_all(questions, args.model, args.think, args.reflect, RESULTS / args.name, keep)
    if not args.no_grade:
        await grade_all(args)


async def grade_all(args: argparse.Namespace) -> None:
    data = load(args.name)
    questions = {q["id"]: q for q in load_questions()}
    chosen = set(args.only.split(",")) if args.only and data["results"] else None      # 고른 질문만 다시 채점하고 나머지 점수는 둔다
    if chosen and data["judge"] != args.judge:
        raise SystemExit(f"'{args.name}' 은 {data['judge']} 이(가) 채점했습니다. 일부만 다시 채점하려면 같은 모델로 해야 합니다.")
    kept = {r["id"]: r for r in data["results"]} if chosen else {}
    data |= {"judge": args.judge, "results": []}
    print(f"{args.judge} 이(가) 채점합니다.")
    async with httpx.AsyncClient() as client:
        for number, answer in enumerate(data["answers"], 1):
            if chosen and answer["id"] not in chosen:
                data["results"].append(kept[answer["id"]])
                continue
            result = await grade(Judge(client, args.judge), questions[answer["id"]], answer)
            data["results"].append(result)
            if not chosen:                                   # 일부만 채점할 때는 다 끝난 뒤에 저장한다 (도중에 멈춰도 앞의 점수가 남게)
                save(args.name, data)
            print(f"[{number}/{len(data['answers'])}] {result['id']:<16} 정확도 {percent(accuracy(result))}"
                  + (f"  채점 못 함: {'; '.join(result['failed'])}" if result["failed"] else ""), flush=True)
    save(args.name, data)
    report(args)


async def test_judge(args: argparse.Namespace) -> None:
    """채점 모델이 사람이 붙인 정답과 얼마나 같게 판단하는지 시험한다 (judge_cases.json)."""
    cases = json.loads((RESULTS.parent / "judge_cases.json").read_text(encoding="utf-8"))["cases"]
    marks: dict[str, list[bool]] = {}
    started = time.monotonic()
    async with httpx.AsyncClient() as client:
        for number, case in enumerate(cases, 1):
            try:
                right = await examine(Judge(client, args.judge), case)
            except JudgeError as e:
                right = [False]
                print(f"  {number}번 채점 못 함: {e}")
            marks.setdefault(case["kind"], []).extend(right)
            if not all(right):
                print(f"  {number}번 ({case['kind']}) 틀림: {right}", flush=True)
    everything = [r for rights in marks.values() for r in rights]
    print(f"{args.judge} : 판단 {len(everything)}개 중 {sum(everything)}개 맞음 ({100 * sum(everything) / len(everything):.0f}%), {time.monotonic() - started:.0f}초")
    print("  " + " · ".join(f"{kind} {sum(r)}/{len(r)}" for kind, r in marks.items()))


def percent(value: float | None) -> str:
    return "  -" if value is None else f"{100 * value:3.0f}"


def report(args: argparse.Namespace) -> None:
    data = load(args.name)
    if not data["results"]:
        raise SystemExit("아직 채점하지 않았습니다.")
    s = summary(data["results"])

    def line(keys: Iterable[str], values: dict) -> str:
        return " · ".join(f"{k} {percent(values[k]).strip()}" for k in keys)

    print(f"\n═══ {args.name}  ({data['model']}, 질문 {len(data['results'])}개, 채점 {data['judge']}) ═══")
    print(f"총점 {s['total']:.1f}")
    print(f"  정확도 {percent(s['groups']['정확도'])}  (비중 {WEIGHTS['정확도']})  {line(ACCURACY, s['items'])}")
    print(f"  속도   {percent(s['groups']['속도'])}  (비중 {WEIGHTS['속도']})  첫 글자 {s['first_sec']:.1f}초 · 답 끝 {s['seconds']:.1f}초"
          + (f" · 그림까지 {s['picture_seconds']:.0f}초" if s["picture_seconds"] else "") + " (중간값)")
    print(f"  다양성 {percent(s['groups']['다양성'])}  (비중 {WEIGHTS['다양성']})  어울리는 모양 {percent(s['items']['모양']).strip()} · 분야별 정답: {line(s['fields'], s['fields'])}")
    print(f"  그림   {percent(s['groups']['그림'])}  (비중 {WEIGHTS['그림']})  {line(PICTURE, s['items'])}")
    errors = [(a["id"], a["error"]) for a in data["answers"] if a["error"]]
    failed = sum(len(r["failed"]) for r in data["results"])
    print(f"  답하지 못한 질문 {len(errors)}개 · 채점하지 못한 항목 {failed}개 · 앱이 고치기 전에 섞여 있던 외국어 {sum(r['raw_stray'] for r in data['results'])}곳")
    print("\n정확도가 낮은 질문")
    for r in sorted((r for r in data["results"] if accuracy(r) is not None), key=accuracy)[:8]:
        why = [f"{title}: {' / '.join(r[key])[:160]}" for title, key in REASONS.items() if r[key]]
        print(f"  {percent(accuracy(r))}  {r['id']:<16} {line([k for k in ACCURACY if r[k] is not None], r)}")
        for w in why:
            print(f"         - {w}")


def compare(args: argparse.Namespace) -> None:
    before, after = load(args.before), load(args.after)
    if before["judge"] != after["judge"]:
        print(f"주의: 채점 모델이 다릅니다 ({before['judge']} · {after['judge']}). 같은 모델로 다시 채점한 뒤 비교하세요.")
    shared = {r["id"] for r in before["results"]} & {r["id"] for r in after["results"]}
    if not shared:
        raise SystemExit("두 결과에 같은 질문이 없습니다.")
    old, new = ([r for r in d["results"] if r["id"] in shared] for d in (before, after))
    a, b = summary(old), summary(new)
    print(f"\n═══ {args.before} → {args.after}  (같은 질문 {len(shared)}개) ═══")
    print(f"총점   {a['total']:5.1f} → {b['total']:5.1f}")
    for group in WEIGHTS:
        print(f"{group:<6} {percent(a['groups'][group])} → {percent(b['groups'][group])}")
    accuracy_gap, speed_gap = change(old, new, accuracy), change(old, new, lambda r: r["속도"])
    for name, gap in (("정확도", accuracy_gap), ("속도", speed_gap)):
        detail = f" (평균 {100 * gap[0]:+.1f}, 90% 구간 {100 * gap[1]:+.1f} ~ {100 * gap[2]:+.1f})" if gap else ""
        print(f"{name} : {verdict(gap)}{detail}")
    found = {verdict(accuracy_gap), verdict(speed_gap)}
    print("→ " + ("하나는 나아지고 하나는 나빠졌습니다. 무엇이 중요한지 보고 사람이 정하세요." if found == {"나아짐", "나빠짐"}
                  else "받아들일 만합니다." if "나아짐" in found and b["total"] > a["total"]
                  else "받아들이지 않는 것이 좋습니다." if "나빠짐" in found else "받아들일 근거가 부족합니다."))
    by_id = {r["id"]: accuracy(r) for r in old}
    moved = sorted(((accuracy(r) - by_id[r["id"]], r["id"]) for r in new if None not in (accuracy(r), by_id[r["id"]])), key=lambda m: m[0])
    for title, rows in (("정확도가 가장 떨어진 질문", [m for m in moved[:5] if m[0] < -0.05]), ("정확도가 가장 오른 질문", [m for m in moved[::-1][:5] if m[0] > 0.05])):
        if rows:
            print(f"{title}: " + ", ".join(f"{i} {100 * g:+.0f}" for g, i in rows))


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evals", description="챗봇 채점")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "grade"):
        p = commands.add_parser(name)
        p.add_argument("name")
        p.add_argument("--judge", default=JUDGE, help="채점할 모델")
        p.add_argument("--only", help="질문 id 들 (쉼표로 나눔)")
        if name == "run":
            p.add_argument("--model", default=CONFIG.ollama.model, help="답할 모델")
            p.add_argument("--core", action="store_true", help="core 질문만")
            p.add_argument("--think", action="store_true", help="추론을 켠다")
            p.add_argument("--reflect", action="store_true", help="답변 점검을 켠다")
            p.add_argument("--no-grade", action="store_true", help="답만 받아 둔다 (나중에 grade 로 채점)")
            p.add_argument("--force", action="store_true", help="같은 이름의 결과를 덮어쓴다")
    commands.add_parser("judge").add_argument("--judge", default=JUDGE, help="시험 볼 채점 모델")
    commands.add_parser("report").add_argument("name")
    p = commands.add_parser("compare")
    p.add_argument("before")
    p.add_argument("after")
    args = parser.parse_args()
    logging.getLogger("httpx").setLevel(logging.WARNING)     # 요청마다 남기는 로그가 진행 상황을 덮지 않게
    if args.command == "run":
        asyncio.run(run(args))
    elif args.command == "judge":
        asyncio.run(test_judge(args))
    elif args.command == "grade":
        asyncio.run(grade_all(args))
    else:
        {"report": report, "compare": compare}[args.command](args)


main()
