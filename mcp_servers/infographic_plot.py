"""인포그래픽의 그래프 : 함수 그래프(plot) · 막대 · 선 · 원 차트(chart) → SVG / HTML.

함수 식은 모델이 글로 보낸다 (예: "y = x^2 - 1", "y^2 = x^3 - x"). 파이썬 코드로 실행하지 않고,
숫자 · 사칙연산 · 정해진 함수만 아는 작은 계산기(evaluate)로 값을 구한다.
"""

import ast
import html
import math
import re
from collections.abc import Iterable

import numpy as np

COLORS = ("#0f7f78", "#d9601a", "#4f46e5", "#be185d", "#64748b", "#a16207")
W = 460                                          # 함수 그래프 · 선 차트의 가로 크기 (SVG 좌표. 화면에는 칸 너비에 맞춰 커진다)
PAD = 34                                         # 축 숫자가 들어갈 가장자리

FUNCS = {
    "sin": np.sin, "cos": np.cos, "tan": np.tan, "asin": np.arcsin, "acos": np.arccos, "atan": np.arctan,
    "sinh": np.sinh, "cosh": np.cosh, "tanh": np.tanh, "exp": np.exp, "log": np.log, "ln": np.log, "log10": np.log10,
    "log2": np.log2, "sqrt": np.sqrt, "abs": np.abs, "floor": np.floor, "ceil": np.ceil, "sign": np.sign,
    "sigmoid": lambda v: 1 / (1 + np.exp(-v)), "relu": lambda v: np.maximum(v, 0), "max": np.maximum, "min": np.minimum,
}
OPS = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide, ast.Pow: np.power}
HELP = "식은 'y = x^2 - 1' 이나 'x^2 + y^2 = 1' 처럼 쓰고, 함수는 " + " · ".join(FUNCS) + " 만 쓸 수 있습니다"


def number(v: float) -> str:
    """숫자를 읽기 좋게 적는다. 예) 1234.50 → '1,234.5'."""
    return f"{v:,.2f}".rstrip("0").rstrip(".") if abs(v) >= 0.01 or v == 0 else f"{v:.3g}"


def formula_text(curve: str) -> str:
    """범례에 쓸 식을 만든다. 예) x^3 - 3*x → x³ - 3x.

    LaTeX 로 쓴 식은 수식으로 그린다.
    """
    if "\\" in curve or "{" in curve:
        return f'<span class="math">{html.escape(curve.strip().strip("$"))}</span>'
    text = re.sub(r"(?:\^|\*\*)(-?[0-9.]+|[a-z]|\([^()]*\))", r"<sup>\1</sup>", html.escape(curve))
    return re.sub(r"(?<=\d)\s*\*\s*(?=[a-z(])", "", text).replace("*", "·")


# ── 식 계산 ───────────────────────────────────────────────────
NAMES = "|".join(sorted(FUNCS, key=len, reverse=True))


def _plain(text: str) -> str:
    r"""LaTeX 나 손글씨처럼 쓴 식을 계산기가 아는 모양으로 바꾼다.

    예) \frac{1}{x} → ((1)/(x)), \log_2 x → log2(x), |x| → abs(x)
    """
    s = re.sub(r"\\(left|right|displaystyle|,|;|!|:| )", " ", text.replace("$", ""))
    s = s.replace("\\cdot", "*").replace("\\times", "*").replace("\\pi", "(pi)").replace("\\lvert", "|").replace("\\rvert", "|")
    s = re.sub(r"log_\{?(2|10)\}?", r"log\1 ", s)
    while "{" in s:                               # 안쪽 중괄호부터 푼다 (분수 안의 분수도 되게)
        done = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"((\1)/(\2))", s)
        done = re.sub(r"(?<!\})(\\sqrt|\^|\\[a-z]+(?<!frac))\s*\{([^{}]*)\}", r"\1(\2)", done)
        if done == s:
            done = s.replace("{", "(").replace("}", ")")
        s = done
    s = re.sub(r"\|([^|]+)\|", r"abs(\1)", s.replace("\\", ""))
    s = re.sub(rf"(?<![A-Za-z])({NAMES})\s*(?:\^|\*\*)\s*\(?(\d)\)?\s*(?:\(([^()]*)\)|(\d*x))", lambda m: f"({m[1]}({m[3] or m[4]}))^{m[2]}", s)   # sin^2 x
    s = re.sub(rf"(?<![A-Za-z])({NAMES})\s*(\d*\.?\d*x)(?![A-Za-z(])", r"\1(\2)", s)           # sin x · log2 x · cos2x
    s = re.sub(rf"(?<![A-Za-z])({NAMES})\s+(?=\()", r"\1", s)
    s = re.sub(rf"(?<![A-Za-z])([xy])(?=(?:{NAMES})\()", r"\1*", s)                              # xsin(x)
    return re.sub(r"(?<=[A-Za-z0-9)])\s+(?=[A-Za-z0-9(])", "*", s)                               # x e^x


def _parse(text: str) -> ast.expr:
    """식 글을 구문 나무로 바꾼다.

    2x · 3(x+1) · (x+1)(x-1) 처럼 생략한 곱셈을 채운다.
    """
    s = re.sub(r"\s+", "", _plain(text)).replace("^", "**").replace("−", "-").replace("·", "*").replace("×", "*").replace("π", "pi")
    s = re.sub(r"(?<![A-Za-z\d.])(\d+\.?\d*)(?=[A-Za-z(])", r"\1*", s)
    s = re.sub(r"\)(?=[A-Za-z\d(])", ")*", s)
    s = re.sub(r"\b([xy])(?=\()", r"\1*", s)
    if len(s) > 200:
        raise ValueError("식이 너무 깁니다")
    return ast.parse(s, mode="eval").body


def evaluate(node: ast.expr, env: dict) -> float | np.ndarray:
    """구문 나무를 계산한다.

    Args:
        node: 계산할 가지.
        env: 이름마다의 값 (x · y · pi · e).

    Returns:
        계산한 값. env 에 배열이 있으면 배열.

    Raises:
        ValueError: 모르는 것이 있을 때.
    """
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return np.float64(node.value)            # 파이썬 정수면 9^9^9 같은 식이 끝나지 않는다
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        return OPS[type(node.op)](evaluate(node.left, env), evaluate(node.right, env))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = evaluate(node.operand, env)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCS and not node.keywords:
        if len(node.args) == (2 if node.func.id in ("max", "min") else 1):
            return FUNCS[node.func.id](*(evaluate(a, env) for a in node.args))
    raise ValueError("모르는 기호가 있습니다")


def compute(text: str, **variables: float | np.ndarray) -> float | np.ndarray:
    try:
        with np.errstate(all="ignore"):
            return evaluate(_parse(text), {"pi": np.pi, "e": np.e, **variables})
    except (SyntaxError, ValueError, RecursionError, MemoryError) as err:
        raise ValueError(f"그래프 식 '{text}' 을 읽을 수 없습니다. {HELP}") from err


def split_curve(curve: str) -> tuple[str | None, str]:
    """식을 등호의 왼쪽과 오른쪽으로 나눈다.

    예) 'y = f(x)' → (None, 'f(x)'), 'f(x,y) = g(x,y)' → ('f(x,y)', 'g(x,y)')

    Args:
        curve: 모델이 보낸 식. 'f(x)' 만 쓴 것도 y = f(x) 로 본다.

    Returns:
        (왼쪽, 오른쪽). y = f(x) 꼴이면 왼쪽은 None.
    """
    left, sep, right = curve.partition("=")
    if not sep:
        return None, left
    if re.fullmatch(r"\s*(y|[A-Za-z]\w*\s*\(\s*x\s*\))\s*", left) and not re.search(r"(?<![A-Za-z])y(?![A-Za-z])", right):
        return None, right
    return left, right


# ── 함수 그래프 ───────────────────────────────────────────────
def _ticks(low: float, high: float, count: int = 6) -> list[float]:
    raw = (high - low) / count
    base = 10 ** math.floor(math.log10(raw))
    step = next(base * m for m in (1, 2, 5, 10) if base * m >= raw)
    return [round(k * step, 10) for k in range(math.ceil(low / step), math.floor(high / step) + 1)]


def _pieces(xs: np.ndarray, ys: np.ndarray, low: float, high: float) -> list:
    """곡선을 이어 그릴 조각들로 나눈다.

    값이 없는 곳(√ 음수 등)과 튀는 곳(tan 의 끊긴 자리)에서 나눈다.
    """
    span = high - low
    keep = np.isfinite(ys) & (ys > low - span) & (ys < high + span)
    pieces, now = [], []
    for i in range(len(xs)):
        if not keep[i] or (now and abs(ys[i] - now[-1][1]) > span * 0.8):
            pieces.append(now)
            now = []
        if keep[i]:
            now.append((xs[i], ys[i]))
    return [p for p in [*pieces, now] if len(p) > 1]


def plot_svg(curves: list[str], x: tuple[float, float], y: tuple[float, float] | None,
             points: list[tuple[float, float, str]]) -> str:
    """식들을 실제로 계산해 그래프를 그린다."""
    sides = [split_curve(c) for c in curves]
    (x0, x1), implicit = x, any(left is not None for left, _ in sides)
    xs = np.linspace(x0, x1, 1201)
    explicit = {i: np.broadcast_to(compute(right, x=xs), xs.shape) for i, (left, right) in enumerate(sides) if left is None}
    if y is None:
        if implicit:
            y = x
        else:
            values = np.concatenate([v[np.isfinite(v)] for v in explicit.values()] or [np.zeros(1)])
            values = values if values.size else np.zeros(1)
            low, high = np.percentile(values, 3), np.percentile(values, 97)
            low, high = min(low, *(p[1] for p in points), 0), max(high, *(p[1] for p in points), 0)
            gap = (high - low) * 0.12 or 1
            y = (float(low - gap), float(high + gap))
    y0, y1 = y
    height = 300.0
    if implicit:                                 # 원이 타원으로 보이지 않게 가로 · 세로 눈금 간격을 같게 한다
        height = min(max((W - 2 * PAD) * (y1 - y0) / (x1 - x0), 220), 400) + 2 * PAD
        scale = min((W - 2 * PAD) / (x1 - x0), (height - 2 * PAD) / (y1 - y0))
        more_x, more_y = (W - 2 * PAD) / scale - (x1 - x0), (height - 2 * PAD) / scale - (y1 - y0)
        x0, x1, y0, y1 = x0 - more_x / 2, x1 + more_x / 2, y0 - more_y / 2, y1 + more_y / 2

    def sx(v: float) -> float:
        return PAD + (v - x0) / (x1 - x0) * (W - 2 * PAD)

    def sy(v: float) -> float:
        return height - PAD - (v - y0) / (y1 - y0) * (height - 2 * PAD)

    def path(piece: Iterable[tuple[float, float]]) -> str:
        return "M" + "L".join(f"{sx(a):.1f} {sy(b):.1f}" for a, b in piece)

    clip = f"c{abs(hash((*curves, x, y)))}"       # 한 그림에 그래프가 여럿이어도 겹치지 않는 이름
    out = [f'<svg class="plot" viewBox="0 0 {W} {height:.0f}"><defs><clipPath id="{clip}">'
           f'<rect x="{PAD}" y="{PAD}" width="{W - 2 * PAD}" height="{height - 2 * PAD:.0f}"/></clipPath></defs>']
    axis_x, axis_y = min(max(0, y0), y1), min(max(0, x0), x1)          # 축은 0 의 자리에, 0 이 화면 밖이면 가장자리에
    for v in _ticks(x0, x1):
        out.append(f'<path class="grid" d="M{sx(v):.1f} {PAD}V{height - PAD:.1f}"/>')
        if v or axis_x:
            out.append(f'<text class="tick" x="{sx(v):.1f}" y="{sy(axis_x) + 15:.1f}" text-anchor="middle">{number(v)}</text>')
    for v in _ticks(y0, y1):
        out.append(f'<path class="grid" d="M{PAD} {sy(v):.1f}H{W - PAD}"/>')
        if v or axis_y:
            out.append(f'<text class="tick" x="{sx(axis_y) - 6:.1f}" y="{sy(v) + 4:.1f}" text-anchor="end">{number(v)}</text>')
    out.append(f'<path class="axis" d="M{PAD - 8} {sy(axis_x):.1f}H{W - PAD + 8}M{sx(axis_y):.1f} {height - PAD + 8:.1f}V{PAD - 8}"/>'
               f'<text class="name" x="{W - PAD + 12}" y="{sy(axis_x) + 5:.1f}">x</text>'
               f'<text class="name" x="{sx(axis_y):.1f}" y="{PAD - 13}" text-anchor="middle">y</text>')
    out.append(f'<g clip-path="url(#{clip})">')
    for i, (left, right) in enumerate(sides):
        if left is None:
            wide = np.linspace(x0, x1, 1201)
            pieces = _pieces(wide, np.broadcast_to(compute(right, x=wide), wide.shape), y0, y1)
        else:
            pieces = _implicit(left, right, (x0, x1), (y0, y1))
        out += [f'<path fill="none" stroke="{COLORS[i % len(COLORS)]}" stroke-width="2.6" d="{path(p)}"/>' for p in pieces]
    out.append("</g>")
    for px, py, label in points:
        if x0 <= px <= x1 and y0 <= py <= y1:
            left_side = sx(px) > W * 0.72
            out.append(f'<circle cx="{sx(px):.1f}" cy="{sy(py):.1f}" r="4.5" fill="#14204a"/>'
                       f'<text class="point" x="{sx(px) + (-8 if left_side else 8):.1f}" y="{sy(py) - 9:.1f}" '
                       f'text-anchor="{"end" if left_side else "start"}">{html.escape(label)}</text>')
    legend = "".join(f'<span><i style="background:{COLORS[i % len(COLORS)]}"></i>{formula_text(c)}</span>' for i, c in enumerate(curves))
    return "".join(out) + f'</svg><div class="legend">{legend}</div>'


def _implicit(left: str, right: str, xr: tuple, yr: tuple) -> list:
    """f(x,y) = g(x,y) 를 만족하는 곡선을 구한다 (f - g = 0 인 등고선)."""
    from contourpy import contour_generator      # pip install contourpy
    xs, ys = np.linspace(*xr, 500), np.linspace(*yr, 500)
    gx, gy = np.meshgrid(xs, ys)
    diff = np.broadcast_to(compute(left, x=gx, y=gy) - compute(right, x=gx, y=gy), gx.shape)
    return [line for line in contour_generator(xs, ys, np.ma.masked_invalid(diff)).lines(0) if len(line) > 1]


# ── 차트 ──────────────────────────────────────────────────────
def chart_html(kind: str, labels: list[str], series: list[tuple[str, list[float]]], unit: str) -> str:
    draw = {"bar": _bars, "line": _lines, "pie": _pie}[kind]
    legend = "".join(f'<span><i style="background:{COLORS[i % len(COLORS)]}"></i>{html.escape(name)}</span>'
                     for i, (name, _) in enumerate(series) if name) if kind != "pie" else ""
    return draw(labels, series, html.escape(unit)) + (f'<div class="legend">{legend}</div>' if legend else "")


def _bars(labels: list[str], series: list[tuple[str, list[float]]], unit: str) -> str:
    top = max((abs(v) for _, values in series for v in values), default=0) or 1
    rows = []
    for i, label in enumerate(labels):
        bars = "".join(f'<div class="bar"><i style="width:{abs(values[i]) / top * 78:.1f}%;background:{COLORS[k % len(COLORS)]}'
                       f'{";opacity:.45" if values[i] < 0 else ""}"></i><b>{number(values[i])}{unit}</b></div>'
                       for k, (_, values) in enumerate(series))
        rows.append(f"<span>{html.escape(label)}</span><div>{bars}</div>")
    return f'<div class="bars">{"".join(rows)}</div>'


def _places(labels: list[str]) -> list[float]:
    """선 차트의 가로 자리를 정한다.

    이름이 모두 연도 · 숫자면 그 간격대로 놓는다 (1970 · 2010 · 2011 을 같은 간격으로 두면 모양이 달라 보인다).
    """
    numbers = [re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*년?\s*", label) for label in labels]
    if len(labels) > 1 and all(numbers):
        values = [float(m[1]) for m in numbers]
        if all(a < b for a, b in zip(values, values[1:])):
            return [(v - values[0]) / (values[-1] - values[0]) for v in values]
    return [i / max(len(labels) - 1, 1) for i in range(len(labels))]


def _lines(labels: list[str], series: list[tuple[str, list[float]]], unit: str) -> str:
    values = [v for _, vs in series for v in vs]
    low, high = min(*values, 0), max(*values, 0)
    high = high if high > low else low + 1
    height, left = 280, 56
    at = _places(labels)                         # 이름마다 가로 자리 (0 ~ 1)

    def sx(i: int) -> float:
        return left + at[i] * (W - left - 24)

    def sy(v: float) -> float:
        return height - 40 - (v - low) / (high - low) * (height - 70)

    out = [f'<svg class="plot" viewBox="0 0 {W} {height}">']
    for v in _ticks(low, high, 4):
        out.append(f'<path class="grid" d="M{left} {sy(v):.1f}H{W - 14}"/><text class="tick" x="{left - 8}" y="{sy(v) + 4:.1f}" text-anchor="end">{number(v)}</text>')
    last = float("-inf")
    for i, label in enumerate(labels):           # 이름이 겹치면 띄엄띄엄 적는다
        if sx(i) - last >= 48:
            last = sx(i)
            out.append(f'<text class="tick" x="{last:.1f}" y="{height - 16}" text-anchor="middle">{html.escape(label)}</text>')
    for k, (_, vs) in enumerate(series):
        spots = [(sx(i), sy(v)) for i, v in enumerate(vs)]
        color = COLORS[k % len(COLORS)]
        out.append(f'<path fill="none" stroke="{color}" stroke-width="3" d="M{"L".join(f"{a:.1f} {b:.1f}" for a, b in spots)}"/>')
        out += [f'<circle cx="{a:.1f}" cy="{b:.1f}" r="4" fill="{color}"/>' for a, b in spots]
        if len(series) == 1 and len(vs) <= 8:
            out += [f'<text class="point" x="{a:.1f}" y="{b - 10:.1f}" text-anchor="middle">{number(v)}{unit}</text>' for (a, b), v in zip(spots, vs)]
    return "".join(out) + "</svg>"


def _pie(labels: list[str], series: list[tuple[str, list[float]]], unit: str) -> str:
    values = series[0][1]
    total, turn, r = sum(values), 0.0, 70
    around = 2 * math.pi * r
    arcs, names = [], []
    for i, (label, v) in enumerate(zip(labels, values)):
        color = COLORS[i % len(COLORS)] if i < len(COLORS) else "#94a3b8"
        arcs.append(f'<circle cx="110" cy="110" r="{r}" fill="none" stroke="{color}" stroke-width="44" '
                    f'stroke-dasharray="{v / total * around:.2f} {around:.2f}" stroke-dashoffset="{-turn * around:.2f}" transform="rotate(-90 110 110)"/>')
        names.append(f'<div><i style="background:{color}"></i>{html.escape(label)} <b>{number(v)}{unit}</b>{"" if unit == "%" else f" <small>{v / total:.0%}</small>"}</div>')
        turn += v / total
    return f'<div class="pie"><svg viewBox="0 0 220 220">{"".join(arcs)}</svg><div>{"".join(names)}</div></div>'
