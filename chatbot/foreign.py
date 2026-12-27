"""한국어 답변에 섞인 중국어 · 일본어 글자를 고친다.

qwen 같은 모델은 '섞지 말라'는 안내가 있어도 가끔 "공개后被 널리", "코드를额外 만들" 처럼 쓴다.
→ 답이 다 나온 뒤 그런 줄만 골라 고친다 (remove_foreign).
    ① 모델에게 그 줄을 다시 써 달라고 한다. 가장 자연스럽지만 열 줄에 한 줄쯤은 중국어를 그대로 베낀다 (실측)
    ② ①이 안 된 줄은 섞인 낱말의 한국어만 물어 그 자리에 바꿔 넣는다
    ③ 그래도 남은 글자만 지운다 (지우면 '백성의을 없애고'처럼 문장이 깨지므로 마지막 방법이다)

그대로 두는 경우
  · 한국어로 묻지 않았거나, 중국어 · 일본어 · 한자를 물은 경우
  · 질문 · 첨부 · 도구 결과에 있던 글자를 옮긴 것
  · 괄호 안의 표기  예) 방한(防寒)
  · 코드 블록 안

인포그래픽에 들어갈 글은 그린 뒤에 고칠 수 없어서, 그리기 전에 섞인 외국어 낱말(esperance, phục …)도 찾는다 (fix_words)
"""

import json
import re
from collections.abc import Callable
from typing import Any

import httpx

from chatbot import ollama
from chatbot.log import log

FOREIGN = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")   # 가나 · 한자
HANGUL = re.compile(r"[가-힣]")
ASKED = re.compile(r"중국|일본|일어|한자|漢|chinese|japanese", re.IGNORECASE)
IN_PARENS = re.compile(r"[(（][^()（）\n]*[)）]")
MAX_LINES = 8          # ①로 고칠 최대 줄 수 (넘는 줄은 더 빠른 ②로 고친다)

FIX_PROMPT = ("주어진 한 줄에 중국어(한자)나 일본어가 섞여 있습니다. 그 부분만 뜻이 같은 자연스러운 한국어로 바꾸세요. "
              "다른 글자 · 마크다운 기호(#, *, |, - 등) · 영어 · 숫자는 그대로 두고, 고친 한 줄만 출력하세요.")


def _strays(line: str, known: str) -> list[str]:
    """이 줄에서 고쳐야 할 글자 덩어리들을 찾는다."""
    return [run for run in FOREIGN.findall(IN_PARENS.sub("", line)) if run not in known]


def stray_lines(answer: str, conversation: list[dict]) -> dict[int, list[str]]:
    """답변에서 고칠 줄을 찾는다.

    Args:
        answer: 답변 전체.
        conversation: 지금까지의 대화 (여기에 있던 외국어는 고치지 않는다).

    Returns:
        {줄 번호: 고칠 글자들}. 고칠 것이 없으면 빈 dict.
    """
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


TRANSLATE_PROMPT = (
    "한국어 글에 중국어(한자)나 일본어 낱말이 실수로 섞였습니다. [낱말]마다 그 자리에 바꿔 넣을 한국어를 korean 에 한글로만 쓰세요. "
    "낱말 바로 뒤에 이미 있는 글자는 되풀이하지 말고, 이어 붙였을 때 자연스러워야 합니다. 사람 · 땅 이름은 한국에서 읽는 소리로 쓰세요. "
    "예) '세상에正式发布했습니다' → 정식으로 발표,  '의병장郭再祐 봉기' → 곽재우,  '이것이著名的한 오류' → 유명,  '백성의不便을 없애고' → 불편")


async def _translate(client: httpx.AsyncClient, model: str, line: str, runs: list[str]) -> dict[str, str]:
    """줄에 섞인 글자들을 한국어로 무엇이라 할지 모델에게 묻는다.

    Returns:
        {섞인 글자: 바꿔 넣을 한국어}. 쓸 수 없는 답은 뺀다.
    """
    words = list(dict.fromkeys(runs))
    schema = {"type": "object", "required": ["fixes"], "properties": {"fixes": {"type": "array", "items": {
        "type": "object", "required": ["word", "korean"],
        "properties": {"word": {"type": "string", "enum": words}, "korean": {"type": "string"}}}}}}
    try:
        reply = await ollama.ask(client, model, [{"role": "system", "content": TRANSLATE_PROMPT},
                                                 {"role": "user", "content": f"[글]\n{line.strip()}\n\n[낱말]\n" + ", ".join(words)}], format=schema)
        fixes = {f["word"]: f["korean"].strip() for f in json.loads(reply)["fixes"]}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
        log(f"[한국어] 낱말 바꾸기 실패: {e!r}")
        return {}
    return {w: k for w, k in fixes.items() if w in words and re.fullmatch(r"[가-힣 ]{1,30}", k)}


PARTICLES = {p: pair for pair in (("을", "를"), ("은", "는"), ("이", "가"), ("과", "와"), ("으로", "로")) for p in pair}   # (받침 있을 때, 없을 때)
AFTER_WORD = re.compile(r"(으로|로|을|를|은|는|이|가|과|와)(?![가-힣A-Za-z0-9])")


def _put(line: str, run: str, korean: str) -> str:
    """한 줄의 외국어 글자를 한국어로 바꾸고, 앞의 띄어쓰기와 바로 뒤의 조사를 맞춘다.

    예) '세상에正式发布했습니다' → '세상에 정식으로 발표했습니다', '检测结果이 양성' → '검사 결과가 양성'

    Args:
        line: 고칠 줄.
        run: 줄에 섞인 외국어 글자.
        korean: 바꿔 넣을 한국어.

    Returns:
        고친 줄.
    """
    final = (ord(korean[-1]) - ord("가")) % 28                  # 마지막 글자의 받침 번호 (0 = 없음, 8 = ㄹ)
    out, rest = "", line
    while run in rest:
        before, rest = rest.split(run, 1)
        out += before
        if len(run) > 1 and re.search(r"[가-힣,.:;)\]]$", out):   # 한 글자는 낱말의 일부일 때가 많다 (사徒 → 사도)
            out += " "
        out += korean
        if m := AFTER_WORD.match(rest):
            closed, opened = PARTICLES[m[1]]
            rest = (opened if final == 0 or (closed == "으로" and final == 8) else closed) + rest[m.end():]
        elif korean[-1] in "한된는" and rest.startswith(korean[-1]):    # '유명한' + '한 오류'
            rest = rest[1:]
    return out + rest


async def _replace_words(client: httpx.AsyncClient, model: str, line: str, runs: list[str]) -> str:
    """② 낱말만 바꾸고, ③ 바꾸지 못한 글자는 지운다 (번호는 맨 위 설명)."""
    fixes = await _translate(client, model, line, runs)
    for run in sorted(set(runs), key=len, reverse=True):         # 긴 것부터 : 짧은 낱말이 긴 낱말의 일부일 수 있다
        line = _put(line, run, fixes[run]) if run in fixes else line.replace(run, "")
    return line


async def remove_foreign(client: httpx.AsyncClient, model: str, answer: str, found: dict[int, list[str]]) -> str:
    """stray_lines 가 찾은 줄을 고친다 (순서는 맨 위 설명의 ①②③).

    Args:
        client: Ollama 를 부를 HTTP 클라이언트.
        model: 고쳐 쓸 모델.
        answer: 답변 전체.
        found: stray_lines 의 결과.

    Returns:
        고친 답변.
    """
    lines = answer.split("\n")
    for count, (number, runs) in enumerate(found.items()):
        line, fixed = lines[number], ""
        if count < MAX_LINES:
            try:
                fixed = (await ollama.ask(client, model, [{"role": "system", "content": FIX_PROMPT},
                                                          {"role": "user", "content": line}])).strip()
            except (httpx.HTTPError, ValueError) as e:
                log(f"[한국어] 다시 쓰기 실패: {e!r}")
        # 여러 줄로 늘었거나 크게 줄고 늘었으면 믿지 않는다
        usable = fixed and "\n" not in fixed and 0.6 < len(fixed) / len(line.strip()) < 1.8 and not _strays(fixed, "")
        indent = line[:len(line) - len(line.lstrip())]
        lines[number] = indent + fixed if usable else await _replace_words(client, model, line, runs)
    log(f"[한국어] 섞인 글자를 고침: {[r for runs in found.values() for r in runs]}")
    return "\n".join(lines)


# ── 그림에 들어갈 글 ───────────────────────────────────────────
WORD = re.compile(r"(?<![A-Za-z0-9_$\\./@`{-])[a-zà-ɏḁ-ỿ]{4,}(?![A-Za-z0-9_/(`}-]|\.[a-z])"      # 소문자로만 쓴 4글자 이상의 외국어 낱말
                  r"|(?<=[가-힣])[A-Za-z]{3,}")                                               # 한글 바로 뒤에 붙은 영어 (성City)
URL_OR_WORD = re.compile(r"https?://\S+|" + WORD.pattern)      # 주소를 통째로 찾아, 그 안의 낱말은 건드리지 않는다
NOT_TEXT = {"type", "kind", "code", "language", "latex", "plot", "icon", "theme", "parent"}   # 글이 아닌 칸 (infographic_draw.py)
WORDS_SCHEMA = {"type": "object", "required": ["fixes"], "properties": {"fixes": {"type": "array", "items": {
    "type": "object", "required": ["word", "korean"], "properties": {"word": {"type": "string"}, "korean": {"type": "string"}}}}}}
WORDS_PROMPT = ("한국어 글에 실수로 섞여 들어간 외국어 낱말을 찾습니다. [낱말] 중에서 전문용어 · 고유명사 · 단위 · 프로그램이나 코드의 이름처럼 "
                "일부러 쓴 것은 빼고, 한국어로 써야 할 자리에 잘못 들어간 것만 fixes 에 넣으세요. "
                "korean 에는 그 자리에 바꿔 넣을 한국어를 씁니다. 없으면 fixes 를 비우세요.")


def _change_texts(value: Any, change: Callable[[str], str | None], key: str = "") -> Any:
    """dict · list 안의 글마다 change 를 부른다.

    Args:
        value: 고칠 값.
        change: 글을 받아 바꾼 글을 돌려주는 함수.
        key: value 가 들어 있던 칸의 이름.

    Returns:
        글을 바꾼 새 값. NOT_TEXT 칸은 그대로 둔다.
    """
    if isinstance(value, dict):
        return {k: v if k in NOT_TEXT else _change_texts(v, change, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_change_texts(v, change, key) for v in value]
    return change(value) if isinstance(value, str) else value


async def fix_words(client: httpx.AsyncClient, model: str, value: Any) -> Any:
    """도구 인자 안의 한국어 글에 섞인 외국어 낱말을 고친다.

    의심스러운 낱말이 있을 때만 모델에게 한 번 묻는다.

    Args:
        client: Ollama 를 부를 HTTP 클라이언트.
        model: 물을 모델.
        value: 도구 인자.

    Returns:
        고친 도구 인자. 고칠 것이 없거나 확인에 실패하면 그대로.
    """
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
        if not HANGUL.search(text):
            return text
        text = URL_OR_WORD.sub(lambda m: fixes[m[0]] + "\0" if m[0] in fixes else m[0], text)
        for korean in set(fixes.values()):
            text = text.replace(f"{korean}\0{korean}", korean)      # '3년 phục종속' → '3년 종속' (종속종속 이 되지 않게)
        return text.replace("\0", "")
    return _change_texts(value, swap)
