"""
한국어 답변에 섞인 중국어 · 일본어 글자를 고친다

  qwen 같은 모델은 '섞지 말라'는 안내가 있어도 가끔 "공개后被 널리", "코드를额外 만들" 처럼 쓴다.
  → 답이 다 나온 뒤 그런 줄만 골라 모델에게 다시 써 달라고 하고, 그래도 남으면 그 글자를 지운다.

  그대로 두는 경우
    · 한국어로 묻지 않았거나, 중국어 · 일본어 · 한자를 물은 경우
    · 질문 · 첨부 · 도구 결과에 있던 글자를 옮긴 것
    · 괄호 안의 표기  예) 방한(防寒)
    · 코드 블록 안

  인포그래픽에 들어갈 글은 그린 뒤에 고칠 수 없어서, 그리기 전에 섞인 외국어 낱말(esperance, phục …)도 찾는다 (fix_words)
"""

import json
import re

import httpx

from chatbot import ollama
from chatbot.log import log

FOREIGN = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")   # 가나 · 한자
HANGUL = re.compile(r"[가-힣]")
ASKED = re.compile(r"중국|일본|일어|한자|漢|chinese|japanese", re.IGNORECASE)
IN_PARENS = re.compile(r"[(（][^()（）\n]*[)）]")
MAX_LINES = 8          # 모델에게 다시 쓰게 할 최대 줄 수 (넘는 줄은 글자만 지운다)

FIX_PROMPT = ("주어진 한 줄에 중국어(한자)나 일본어가 섞여 있습니다. 그 부분만 뜻이 같은 자연스러운 한국어로 바꾸세요. "
              "다른 글자 · 마크다운 기호(#, *, |, - 등) · 영어 · 숫자는 그대로 두고, 고친 한 줄만 출력하세요.")


def _strays(line: str, known: str) -> list[str]:
    """이 줄에서 고쳐야 할 글자 덩어리들."""
    return [run for run in FOREIGN.findall(IN_PARENS.sub("", line)) if run not in known]


def stray_lines(answer: str, conversation: list[dict]) -> dict[int, list[str]]:
    """{줄 번호: 고칠 글자들}.  고칠 것이 없으면 빈 dict."""
    asked = " ".join(m.get("content") or "" for m in conversation if m["role"] == "user")
    if not FOREIGN.search(answer) or not HANGUL.search(asked) or ASKED.search(asked):
        return {}
    known = "\n".join(m.get("content") or "" for m in conversation if m["role"] in ("user", "tool"))
    found, in_code = {}, False
    for number, line in enumerate(answer.split("\n")):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        elif not in_code and (runs := _strays(line, known)):
            found[number] = runs
    return found


def _erase(line: str, runs: list[str]) -> str:
    for run in runs:
        line = line.replace(run, "")
    return line


async def remove_foreign(client: httpx.AsyncClient, model: str, answer: str, found: dict[int, list[str]]) -> str:
    """stray_lines 가 찾은 줄을 고친 답변."""
    lines = answer.split("\n")
    for count, (number, runs) in enumerate(found.items()):
        line, fixed = lines[number], ""
        if count < MAX_LINES:
            try:
                fixed = (await ollama.ask(client, model, [{"role": "system", "content": FIX_PROMPT},
                                                          {"role": "user", "content": line}])).strip()
            except (httpx.HTTPError, ValueError) as e:
                log(f"[한국어] 다시 쓰기 실패, 글자를 지웁니다: {e!r}")
        # 여러 줄로 늘었거나 크게 줄고 늘었으면 믿지 않는다
        usable = fixed and "\n" not in fixed and 0.6 < len(fixed) / len(line.strip()) < 1.8 and not _strays(fixed, "")
        indent = line[:len(line) - len(line.lstrip())]
        lines[number] = indent + fixed if usable else _erase(line, runs)
    log(f"[한국어] 섞인 글자를 고침: {[r for runs in found.values() for r in runs]}")
    return "\n".join(lines)


# ── 그림에 들어갈 글 ───────────────────────────────────────────
WORD = re.compile(r"(?<![A-Za-z0-9_$\\./@`{-])[a-zà-ɏḁ-ỿ]{4,}(?![A-Za-z0-9_/(`}-]|\.[a-z])"      # 소문자로만 쓴 4글자 이상의 외국어 낱말
                  r"|(?<=[가-힣])[A-Za-z]{3,}")                                               # 한글 바로 뒤에 붙은 영어 (성City)
NOT_TEXT = {"type", "kind", "code", "language", "latex", "plot", "icon", "theme", "parent"}   # 글이 아닌 칸 (infographic_draw.py)
WORDS_SCHEMA = {"type": "object", "required": ["fixes"], "properties": {"fixes": {"type": "array", "items": {
    "type": "object", "required": ["word", "korean"], "properties": {"word": {"type": "string"}, "korean": {"type": "string"}}}}}}
WORDS_PROMPT = ("한국어 글에 실수로 섞여 들어간 외국어 낱말을 찾습니다. [낱말] 중에서 전문용어 · 고유명사 · 단위 · 프로그램이나 코드의 이름처럼 "
                "일부러 쓴 것은 빼고, 한국어로 써야 할 자리에 잘못 들어간 것만 fixes 에 넣으세요. "
                "korean 에는 그 자리에 바꿔 넣을 한국어를 씁니다. 없으면 fixes 를 비우세요.")


def _change_texts(value, change, key: str = ""):
    """dict · list 안의 글마다 change(글) 로 바꾼 것 (NOT_TEXT 칸은 그대로)."""
    if isinstance(value, dict):
        return {k: v if k in NOT_TEXT else _change_texts(v, change, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_change_texts(v, change, key) for v in value]
    return change(value) if isinstance(value, str) else value


async def fix_words(client: httpx.AsyncClient, model: str, value):
    """도구 인자(value) 안의 한국어 글에 섞인 외국어 낱말을 고친다. 의심스러운 낱말이 있을 때만 모델에게 한 번 묻는다."""
    texts: list[str] = []
    _change_texts(value, texts.append)
    texts = [t for t in texts if HANGUL.search(t) and WORD.search(t)]
    words = list(dict.fromkeys(w for t in texts for w in WORD.findall(t)))
    if not words:
        return value
    try:
        reply = await ollama.ask(client, model, [{"role": "system", "content": WORDS_PROMPT},
                                                 {"role": "user", "content": "[글]\n" + "\n".join(texts) + "\n\n[낱말]\n" + ", ".join(words)}],
                                 format=WORDS_SCHEMA)
        fixes = {f["word"]: f["korean"].strip() for f in json.loads(reply)["fixes"]}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
        log(f"[한국어] 낱말 확인 실패, 그대로 씁니다: {e!r}")
        return value
    fixes = {w: k for w, k in fixes.items() if w in words and re.fullmatch(r"[가-힣 ]{1,20}", k)}
    if fixes:
        log(f"[한국어] 그림에 섞인 낱말을 고침: {fixes}")

    def swap(text: str) -> str:
        for word, korean in fixes.items() if HANGUL.search(text) else ():
            text = re.sub(re.escape(word) + f"(?:{korean})?", korean, text)      # '3년 phục종속' → '3년 종속' (종속종속 이 되지 않게)
        return text
    return _change_texts(value, swap)
