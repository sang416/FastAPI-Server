r"""답변 수식(LaTeX) 고치기.

qwen 은 긴 수식을 쓰다가 가끔 없는 명령을 쓴다.  예) \mathbb{F}_p 를 \mathF_p 로
→ 화면의 KaTeX 가 그 부분을 빨간 글자로 보여 준다.  답이 다 나온 뒤
  ① 자주 나오는 오타(ALIASES)는 모델 없이 바로 바꾼다.
     같은 표를 화면 KaTeX 의 macros 로도 보내므로 (/api/config 의 math_macros)
     답이 흐르는 동안과 이전에 저장된 답변도 제대로 보인다.
  ② 그래도 KaTeX 가 모르는 명령이 남은 수식만 모델에게 고쳐 달라고 한다 (최대 MAX_FIXES 개).
     고친 것도 틀리면 원래 수식을 그대로 둔다.
있는 명령을 못 쓰는 자리에 쓴 것도 있다.  예) \text{N·s} : KaTeX 는 · 를 수식 전용 명령 \cdotp 로 바꾸는데 \text{…} 안에서는 그릴 수 없다
→ 답변 글은 그대로 두고, 그 기호들을 글자 안에서도 그리는 규칙(TEXT_SYMBOLS)을 KaTeX 의 macros 로 준다.
수식 안의 % 도 바로 고친다.  예) \text{(95.1%)} : LaTeX 에서 % 는 '줄 끝까지 무시' 라는 뜻이라 뒤의 )} 까지 사라져 수식이 깨진다 → \%
→ 화면(static/js/markdown.js)도 같은 일을 하므로 답이 흐르는 동안과 이전에 저장된 답변도 제대로 보인다.
KaTeX 가 아는 명령 목록은 katex_commands.txt (만든 방법은 그 파일 맨 위).
그대로 두는 것 : 코드 안, 답변 안에서 \newcommand · \def · \let 으로 직접 만든 명령
"""

import re
from collections.abc import Callable
from pathlib import Path
from string import ascii_uppercase

import httpx

from chatbot import ollama
from chatbot.log import log

KNOWN = frozenset(line.strip() for line in Path(__file__).with_name("katex_commands.txt").read_text().splitlines()
                  if line.strip() and not line.startswith("#"))
MAX_FIXES = 6          # 모델에게 고쳐 달라고 할 최대 수식 수

# 코드와 수식을 찾는 규칙. HTML 파일(mcp_servers/files.py)도 이것을 쓴다. 화면(static/js/markdown.js)에는 같은 규칙이 JS 로 따로 있다.
# 닫는 $ 바로 뒤가 숫자면 수식이 아니라 금액이다 ($5~$10)
CODE = re.compile(r"```[\s\S]*?(?:```|$)|`[^`\n]*`")
MATH = re.compile(r"\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$(?!\s)([^$\n]+?)(?<!\s)\$(?!\d)")
COMMAND = re.compile(r"\\\\|\\([A-Za-z]+)")      # \\ (줄바꿈) 은 명령이 아니다
PERCENT = re.compile(r"(?<!\\)((?:\\\\)*)%")    # \% 로 쓰지 않은 %  (\\% 는 줄바꿈 뒤의 %)
DEFINED = re.compile(r"\\(?:re)?newcommand\*?\s*\{?\s*\\([A-Za-z]+)|\\(?:g?def|let)\s*\\([A-Za-z]+)")


# 흔히 쓰지만 표준 명령이 아닌 연산자 이름 (\\rank · \\softmax …) → \\operatorname{rank}
OPERATORS = ("rank ord Tor tors tr Tr sgn diag Var Cov Cor Corr argmin argmax softmax sigmoid relu ReLU lcm erf Gal Aut Hom End Reg Res Span "
             "span Spec rk codim supp vol grad curl divergence Pr Bias MSE KL").split()


def _aliases() -> dict[str, str]:
    r"""자주 나오는 오타와 바른 명령을 짝지은 표를 만든다.

    \mathbbR · \mathcalO 처럼 글꼴 명령의 중괄호를 빠뜨린 것, \mathF 처럼 bb 까지 빠뜨린 것 (수 집합에 쓰는 글자만).

    Returns:
        {오타: 바른 명령}.
    """
    table = {font + ch: f"\\{font}{{{ch}}}"
             for font in ("mathbb", "mathcal", "mathfrak", "mathscr", "mathbf", "mathrm", "mathsf", "mathit")
             for ch in ascii_uppercase}
    table |= {"math" + ch: f"\\mathbb{{{ch}}}" for ch in "ACFHKNPQRZ"}
    table |= {name: f"\\operatorname{{{name}}}" for name in OPERATORS}
    table["Sha"] = "\\text{Ш}"                    # 테이트-샤파레비치 군
    return {name: real for name, real in table.items() if name not in KNOWN}


ALIASES = _aliases()

# 수식 전용이라 \\text{…} 안에서는 빨간 글자로 나오는 기호들. 단위 · 설명에 자주 쓴다 : \\text{N·s} · \\text{5 \\times 3} · \\text{k\\Omega}
TEXT_SYMBOLS = {"cdot": "⋅", "cdotp": "⋅", "times": "×", "div": "÷", "pm": "±", "mu": "μ", "Omega": "Ω", "approx": "≈",
                "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "to": "→", "rightarrow": "→"}

FIX_PROMPT = ("주어진 LaTeX 수식은 KaTeX 로 그려지지 않습니다. 없는 명령을 썼기 때문입니다. "
              "뜻을 바꾸지 말고 표준 LaTeX(KaTeX 가 지원하는) 명령으로 고친 수식만 출력하세요. "
              "$ 기호 · 설명 · 코드 블록 없이 수식 본문만 씁니다.")


def text_macros() -> dict[str, str]:
    """TEXT_SYMBOLS 를 글자 안에서도 그리는 KaTeX 규칙을 만든다.

    글자 안에서는 $…$ 로 감싸고, 수식에서는 원래 모양 그대로다.
    """
    return {"\\" + name: f"\\TextOrMath{{${symbol}$}}{{{symbol}}}" for name, symbol in TEXT_SYMBOLS.items()}


def macros() -> dict[str, str]:
    r"""화면 KaTeX 의 macros 옵션을 만든다 ({"\mathF": "\mathbb{F}", ...})."""
    return {"\\" + name: real for name, real in ALIASES.items()} | text_macros()


def _math_spans(text: str) -> list[tuple[int, int]]:
    r"""코드 밖 수식 본문의 위치들을 찾는다 (구분 기호 $ · \[ 등은 뺀 안쪽)."""
    masked = CODE.sub(lambda m: "\0" * len(m.group(0)), text)     # 위치는 그대로 두고 코드만 가린다
    spans = []
    for m in MATH.finditer(masked):
        group = next(g for g in range(1, 5) if m.group(g) is not None)
        spans.append(m.span(group))
    return spans


def _replace_spans(text: str, spans: list[tuple[int, int]], change: Callable[[str], str]) -> str:
    """각 수식 본문을 바꾼 글을 만든다.

    Args:
        text: 원래 글.
        spans: 수식 본문의 위치들.
        change: 본문을 받아 바꾼 본문을 돌려주는 함수.

    Returns:
        수식을 바꾼 글.
    """
    out, last = [], 0
    for start, end in spans:
        out += [text[last:start], change(text[start:end])]
        last = end
    return "".join(out) + text[last:]


def defined_names(text: str) -> set[str]:
    return {a or b for a, b in DEFINED.findall(text)}


def unknown_commands(tex: str, defined: frozenset | set = frozenset()) -> list[str]:
    """KaTeX 가 모르는 명령 이름들을 찾는다 (나온 차례대로, 겹치지 않게)."""
    names = [m.group(1) for m in COMMAND.finditer(tex) if m.group(1)]
    return list(dict.fromkeys(n for n in names if n not in KNOWN and n not in ALIASES and n not in defined))


def fix_aliases(text: str) -> str:
    r"""수식 안의 자주 나오는 오타를 바른 명령으로, % 를 \% 로 바꾼다.

    코드 안은 그대로 둔다.
    """
    def swap(tex: str) -> str:
        return PERCENT.sub(r"\1\\%", COMMAND.sub(lambda m: ALIASES.get(m.group(1) or "", m.group(0)), tex))
    return _replace_spans(text, _math_spans(text), swap)


def _usable(fixed: str, tex: str, defined: set[str]) -> bool:
    """모델이 고친 수식을 믿을 만한지 확인한다.

    비지 않고, 길이가 크게 바뀌지 않고, 모르는 명령이 없고, 수식 밖으로 넘치지 않아야 한다.
    """
    return (bool(fixed) and "$" not in fixed and ("\n" not in fixed or "\n" in tex)
            and 0.5 < len(fixed) / max(1, len(tex.strip())) < 2 and not unknown_commands(fixed, defined))


def _clean(reply: str) -> str:
    r"""모델 답에서 수식 본문만 꺼낸다 (``` · $$ · \[ 로 감싸 보내기도 한다)."""
    text = reply.strip()
    text = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", text).strip()
    for left, right in (("$$", "$$"), ("\\[", "\\]"), ("\\(", "\\)"), ("$", "$")):
        if text.startswith(left) and text.endswith(right) and len(text) > len(left) + len(right):
            return text[len(left):-len(right)].strip()
    return text


async def fix_math(client: httpx.AsyncClient, model: str, answer: str) -> str:
    """답변의 틀린 수식을 고친다.

    Args:
        client: Ollama 를 부를 HTTP 클라이언트.
        model: 고쳐 쓸 모델.
        answer: 답변 전체.

    Returns:
        수식을 고친 답변. 고칠 것이 없으면 그대로.
    """
    if "\\" not in answer and "%" not in answer:
        return answer
    answer = fix_aliases(answer)
    defined = defined_names(answer)
    bad = [(start, end) for start, end in _math_spans(answer) if unknown_commands(answer[start:end], defined)]
    if not bad:
        return answer
    fixes: dict[tuple[int, int], str] = {}
    for start, end in bad[:MAX_FIXES]:
        tex = answer[start:end]
        names = ", ".join("\\" + n for n in unknown_commands(tex, defined))
        try:
            reply = await ollama.ask(client, model, [{"role": "system", "content": FIX_PROMPT},
                                                     {"role": "user", "content": f"없는 명령: {names}\n수식: {tex.strip()}"}])
        except (httpx.HTTPError, ValueError) as e:
            log(f"[수식] 고치기 실패: {e!r}")
            break
        fixed = _clean(reply)
        if _usable(fixed, tex, defined):
            lead, tail = tex[:len(tex) - len(tex.lstrip())], tex[len(tex.rstrip()):]   # 앞뒤 공백 · 줄바꿈은 그대로
            fixes[(start, end)] = lead + fixed + tail
    log(f"[수식] 모르는 명령 {sum(len(unknown_commands(answer[s:e], defined)) for s, e in bad)}개 · 수식 {len(bad)}개 중 {len(fixes)}개 고침")
    spans = sorted(fixes)
    it = iter(spans)
    return _replace_spans(answer, spans, lambda _tex: fixes[next(it)])
