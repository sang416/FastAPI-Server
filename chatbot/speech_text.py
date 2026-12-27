r"""소리 내어 읽을 글 만들기 : 답변의 마크다운 · 수식 · 주소를 말로 바꾼다.

  '**약 3배** 빠릅니다 [2]'  →  '약 3배 빠릅니다'
  '$\frac{1}{2}$'            →  '2분의 1'
화면(static/js/voice.js)이 답변을 문장으로 나눠 하나씩 보내고, 코드 상자와 출처 목록은 보내지 않는다.
"""

import re
import unicodedata

from chatbot.latex import MATH      # 화면에서 수식으로 보이는 것만 수식으로 읽는다

LONG_MATH = 60                     # 이보다 긴 수식은 들어도 알기 어렵다
NESTED = [                         # 안쪽 괄호부터 여러 번 바꾼다 (\frac{\sqrt{2}}{2})
    (r"\\(?:text|mathrm|mathbf|mathbb|mathcal|operatorname)\s*\{([^{}]*)\}", r"\1"),
    (r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"\2분의 \1"),
    (r"\\sqrt\s*\{([^{}]*)\}", r"루트 \1"),
    (r"\\pmod\s*\{([^{}]*)\}", r" 모드 \1 "),
    (r"_\s*\{([^{}]*)\}", r" \1 "),
    (r"\^\s*(?:\{\s*(?:\\circ|°)\s*\}|\\circ(?![A-Za-z])|°)", "도 "),
    (r"\^\s*(?:\{\s*2\s*\}|2)", " 제곱 "), (r"\^\s*(?:\{\s*3\s*\}|3)", " 세제곱 "),
    (r"\^\s*(?:\{([^{}]*)\}|(\w))", lambda m: f"의 {m[1] or m[2]}제곱 "),
]
COMMANDS = {                       # 명령 이름 → 읽는 말.  없는 것은 이름 그대로 읽는다
    "times": "곱하기", "cdot": "곱하기", "div": "나누기", "pm": "플러스 마이너스",
    "le": "이하", "leq": "이하", "ge": "이상", "geq": "이상", "ne": "같지 않다", "neq": "같지 않다", "approx": "약",
    "to": "에서", "rightarrow": "에서", "mod": "모드", "bmod": "모드", "circ": "도", "infty": "무한대",
    "cdots": "점점점", "ldots": "점점점", "dots": "점점점",
    "sin": "사인", "cos": "코사인", "tan": "탄젠트", "log": "로그", "ln": "자연로그", "lim": "리미트", "sum": "시그마", "int": "적분",
    "pi": "파이", "theta": "세타", "alpha": "알파", "beta": "베타", "gamma": "감마", "delta": "델타", "Delta": "델타",
    "lambda": "람다", "mu": "뮤", "sigma": "시그마", "omega": "오메가",
    **dict.fromkeys(("left", "right", "big", "Big", "bigl", "bigr", "Bigl", "Bigr", "quad", "qquad", "displaystyle"), ""),   # 모양만 바꾸는 것
}
SIGNS = [
    (r"×", " 곱하기 "), (r"÷", " 나누기 "), (r"≤", " 이하 "), (r"≥", " 이상 "), (r"≠", " 같지 않다 "), (r"≈", " 약 "),
    (r"=", " 는 "), (r"\+", " 더하기 "), (r"(?<=[\w)}])\s*-\s*(?=[\w({\\])", " 빼기 "), (r"-", " 마이너스 "),
    (r"\\[,;:!]|[{}\\_^]", " "),
]
WORDS = [
    (r"```.*?(?:```|\Z)", " "),
    (r"!\[[^\]]*\]\([^)]*\)", " "), (r"\[([^\]]+)\]\([^)]*\)", r"\1"),      # 그림은 빼고, 링크는 글만
    (r"https?://\S+", " "), (r"\[\d{1,3}(?:\s*,\s*\d{1,3})*\]", ""), (r"</?[A-Za-z][^>]*>", " "),
    (r"(?m)^\s*\|?[\s:|-]*-{3,}[\s:|-]*$", " "),                            # 표의 구분선 · 가로줄
    (r"(?m)^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+)+", ""),
    (r"\*\*|__|~~|`|(?<!\w)[*_]|[*_](?!\w)", ""),
    (r"\s*\|\s*", ", "), (r"\s*(?:→|⇒|·)\s*", ", "),
    (r"°\s*C(?![A-Za-z])|℃|°(?!\s*F)", "도"), (r"\$((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s?[천만억조]+)?)", r"\1달러"),
    (r"(?<=[\d러])\s*[~〜–]\s*(?=\d)", "에서 "),
]


def _math(m: re.Match) -> str:
    text = next(g for g in m.groups() if g is not None).strip()
    if len(text) > LONG_MATH:
        return " 화면에 있는 수식 "
    before = None
    while text != before:                      # 바꿀 때마다 중괄호나 ^ 가 줄어들어 반드시 끝난다
        before = text
        for pattern, word in NESTED:
            text = re.sub(pattern, word, text)
    text = re.sub(r"\\([A-Za-z]+)", lambda c: f" {COMMANDS.get(c[1], c[1])} ", text)
    for pattern, word in SIGNS:
        text = re.sub(pattern, word, text)
    return text


def speakable(text: str) -> str:
    """답변을 소리 내어 읽을 글로 바꾼다. 읽을 것이 없으면 빈 글."""
    text = MATH.sub(_math, text)
    for pattern, word in WORDS:
        text = re.sub(pattern, word, text, flags=re.DOTALL)
    text = "".join(c for c in text if unicodedata.category(c) not in ("So", "Sk", "Cf", "Cs", "Co") and c != "\ufe0f")   # 그림 글자 등
    text = re.sub(r"\s+([,.!?)])", r"\1", " ".join(text.split())).strip(" ,")
    return text if re.search(r"[^\W_]", text) else ""
