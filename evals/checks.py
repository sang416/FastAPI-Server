"""모델 없이 하는 검사 : 정규식 · 섞인 외국어 · 답의 모양 · 찾아온 자료 나누기."""

import json
import re

from chatbot.agent import INFO_TOOL
from chatbot.foreign import HANGUL, stray_lines

CODE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`", re.DOTALL)
MATH = re.compile(r"\$\$.*?\$\$|\$[^$\n]+\$", re.DOTALL)
LINK = re.compile(r"\[[^\]]*\]\([^)]*\)|https?://\S+")
IN_PARENS = re.compile(r"[(（][^()（）\n]*[)）]")
OTHER_SCRIPT = re.compile(r"[\u0370-\u03ff\u0400-\u04ff\u0600-\u06ff\u0900-\u097f\u0e00-\u0e7f\u1ea0-\u1eff]{2,}")   # 그리스 · 키릴 · 아랍 · 인도 · 태국 · 베트남
# 라틴 글자 낱말 : 소문자가 든 3글자 이상 (DNA 같은 약자는 뺀다) · 한글 바로 뒤에 붙은 것 (이LAND). 파일 이름 · 변수 이름 같은 것은 뺀다
FOREIGN_WORD = re.compile(r"(?<![A-Za-z0-9_./-])(?=[A-Z]*[a-zà-ɏ])[A-Za-zà-ɏ]{3,}(?![A-Za-z0-9_/(]|\.[a-z])|(?<=[가-힣])[A-Za-z]{3,}")
WEB_LINK = re.compile(r"\]\(([^)\s]+)\)|(https?://[^\s)\]<>]+)")
RETRIEVAL = ("web__", "bible__", "docs__", "history__")       # 자료를 찾아오는 도구 (시각 · 음력 계산은 찾기가 아니다)
TOO_LONG = 400          # '짧은 답'이어야 하는 질문에서 이보다 길면 짧지 않다

FORMS = {
    "table": lambda t: bool(re.search(r"^\s*\|.+\|\s*\n\s*\|[\s:|-]+\|", t, re.MULTILINE)),
    "code": lambda t: "```" in t,
    "formula": lambda t: bool(MATH.search(t)),
    "list": lambda t: len(re.findall(r"^\s*(?:[-*]|\d+[.)])\s+\S|^#{1,6}\s+\S|^\|.+\|", t, re.MULTILINE)) >= 3,
    "short": lambda t: len(t) <= TOO_LONG,
}


def matches(q: dict, answer: dict) -> list[bool]:
    """match 의 정규식마다 답에 있는지 본다. {date} · {weekday} 는 질문한 날의 값이다."""
    text = answer["answer"].replace("**", "")
    return [bool(re.search(p.replace("{date}", answer["date"].replace(" ", r"\s*")).replace("{weekday}", answer["weekday"]), text))
            for p in q.get("match", [])]


def right_forms(q: dict, answer: dict) -> list[bool]:
    return [FORMS[form](answer["answer"]) for form in q.get("forms", [])]


def contexts(answer: dict, only_retrieval: bool = False) -> list[str]:
    """답의 근거로 받은 자료들을 나눈다 (찾아온 순서대로).

    검색 결과는 한 건씩, 성경은 한 절씩 나눈다.
    """
    chunks = []
    for call in answer["calls"]:
        if call["error"] or call["name"] == INFO_TOOL or not call["text"].strip() or (only_retrieval and not call["name"].startswith(RETRIEVAL)):
            continue
        text, pattern = call["text"], {"web__search": r"^(?=\[\d+\] )", "bible__search": r"^(?=\S+ \d+:\d+  )"}.get(call["name"])
        parts = re.split(pattern, text, flags=re.MULTILINE)[1:] if pattern else []
        chunks += [p.strip() for p in parts] or [text.strip()]
    return chunks


def foreign_letters(q: dict, answer: dict, text: str) -> list[str]:
    """한국어 답에 섞인 중국어 · 일본어 · 그 밖의 글자를 찾는다.

    질문이나 자료에 있던 것 · 괄호 안 · 코드 · 수식은 뺀다.
    """
    if q.get("english") or not HANGUL.search(q["question"]):
        return []
    talk = [{"role": "user", "content": q["question"]}, *({"role": "tool", "content": c["text"]} for c in answer["calls"])]
    known = "\n".join(m["content"] for m in talk)
    plain = IN_PARENS.sub("", MATH.sub("", CODE.sub("", text)))
    found = [run for runs in stray_lines(text, talk).values() for run in runs] + [w for w in OTHER_SCRIPT.findall(plain) if w not in known]
    return list(dict.fromkeys(found))


def foreign_words(q: dict, text: str) -> list[str]:
    """한국어 문장 속의 영어(또는 독일어 · 프랑스어 …) 낱말 후보를 찾는다.

    전문용어 · 고유명사일 수도 있어서, 정말 불필요한지는 채점 모델이 고른다 (judge.py).
    """
    if q.get("english"):
        return []
    plain = re.sub(r"[*_]{1,3}(?=\S)|(?<=\S)[*_]{1,3}", " ", IN_PARENS.sub("", LINK.sub("", MATH.sub("", CODE.sub("", text)))))
    lines = [line for line in plain.split("\n") if HANGUL.search(line)]
    return list(dict.fromkeys(w for line in lines for w in FOREIGN_WORD.findall(line) if w not in q["question"]))


def unseen_links(q: dict, answer: dict) -> list[str]:
    """답에 적은 주소 가운데 믿을 수 없는 것을 찾는다.

    질문에도 도구 결과에도 없던 것(지어냈거나 확인하지 않은 출처)과 열 수 없는 것(http 로 시작하지 않음)이다.
    """
    seen = q["question"] + "\n".join(c["text"] + str(c["args"]) for c in answer["calls"])
    links = [a or b for a, b in WEB_LINK.findall(CODE.sub("", answer["answer"]))]
    return list(dict.fromkeys(u for u in links if not u.startswith("http") or u.rstrip(".,/") not in seen))


def picture_text(args: dict | None) -> str:
    """그림에 들어간 글을 모은다 (그림 도구에 넘긴 내용 그대로)."""
    if not args:
        return ""
    return json.dumps({k: args.get(k) for k in ("title", "subtitle", "sections", "note") if args.get(k)}, ensure_ascii=False)
