r"""소리 내어 읽을 글 만들기 : 답변의 마크다운 · 수식 · 주소를 말로 바꾼다.

  '**약 3배** 빠릅니다 [2]'  →  '약 3배 빠릅니다'
  '$\frac{1}{2}$'            →  '2분의 1'
화면(static/js/voice.js)이 답변을 문장으로 나눠 하나씩 보내고, 코드 상자와 출처 목록은 보내지 않는다.
"""

import re
import unicodedata

LONG_MATH = 60                     # 이보다 긴 수식은 들어도 알기 어렵다
MATH = re.compile(r"\$\$(.+?)\$\$|\$([^$\n]+?)\$|\\\[(.+?)\\\]|\\\((.+?)\\\)", re.DOTALL)
MATH_WORDS = [
    (r"\\(?:text|mathrm|mathbf|mathbb|mathcal|operatorname)\s*\{([^{}]*)\}", r"\1"),
    (r"\\d?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"\2분의 \1"),
    (r"\\sqrt\s*\{([^{}]*)\}", r"루트 \1"),
    (r"\^\s*\{?\s*2\s*\}?(?!\d)", " 제곱 "), (r"\^\s*\{?\s*3\s*\}?(?!\d)", " 세제곱 "),
    (r"\^\s*(?:\{([^{}]*)\}|(\w))", lambda m: f"의 {m[1] or m[2]}제곱 "),
    (r"\\times|\\cdot|×", " 곱하기 "), (r"\\div|÷", " 나누기 "), (r"\\pm", " 플러스 마이너스 "),
    (r"\\leq?(?![a-z])|≤", " 이하 "), (r"\\geq?(?![a-z])|≥", " 이상 "), (r"\\neq?(?![a-z])|≠", " 같지 않다 "),
    (r"\\approx|≈", " 약 "), (r"\\pi(?![a-z])", "파이"), (r"\\infty", "무한대"),
    (r"=", " 는 "), (r"\+", " 더하기 "), (r"(?<=[\w)}])\s*-\s*(?=[\w({\\])", " 빼기 "), (r"-", " 마이너스 "),
    (r"\\([A-Za-z]+)", r" \1 "), (r"[{}\\_]", " "),
]
WORDS = [
    (r"```.*?(?:```|\Z)", " "),
    (r"!\[[^\]]*\]\([^)]*\)", " "), (r"\[([^\]]+)\]\([^)]*\)", r"\1"),      # 그림은 빼고, 링크는 글만
    (r"https?://\S+", " "), (r"\[\d{1,3}(?:\s*,\s*\d{1,3})*\]", ""), (r"</?[A-Za-z][^>]*>", " "),
    (r"(?m)^\s*\|?[\s:|-]*-{3,}[\s:|-]*$", " "),                            # 표의 구분선 · 가로줄
    (r"(?m)^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+)+", ""),
    (r"\*\*|__|~~|`|(?<!\w)[*_]|[*_](?!\w)", ""),
    (r"\s*\|\s*", ", "), (r"\s*(?:→|⇒|·)\s*", ", "),
    (r"°\s*C\b|℃", "도"), (r"(?<=\d)\s*[~〜–]\s*(?=\d)", "에서 "),
]


def _math(m: re.Match) -> str:
    text = next(g for g in m.groups() if g is not None).strip()
    if len(text) > LONG_MATH:
        return " 화면에 있는 수식 "
    for pattern, word in MATH_WORDS:
        text = re.sub(pattern, word, text)
    return text


def speakable(text: str) -> str:
    """답변을 소리 내어 읽을 글로 바꾼다. 읽을 것이 없으면 빈 글."""
    text = MATH.sub(_math, text)
    for pattern, word in WORDS:
        text = re.sub(pattern, word, text, flags=re.DOTALL)
    text = "".join(c for c in text if unicodedata.category(c) not in ("So", "Sk", "Cf", "Cs", "Co") and c != "\ufe0f")   # 그림 글자 등
    text = re.sub(r"\s+([,.!?])", r"\1", " ".join(text.split())).strip(" ,")
    return text if re.search(r"[^\W_]", text) else ""
