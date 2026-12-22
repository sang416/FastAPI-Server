"""
인포그래픽의 모양 : 모델이 보낸 내용(블록 목록) → 검사 → HTML 한 장

모델은 '무엇을 쓸지'만 정하고, 자리 · 색 · 그래프 · 수식은 모두 여기서 그린다.
그래서 그림이 깨지지 않고, 어떤 주제든 블록을 골라 쌓으면 한 장이 된다.

  블록을 새로 만들려면 : ① Section.type 에 이름  ② draw_이름 함수  ③ infographic.py 의 도구 설명에 한 줄
"""

import html
import json
import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from chatbot.latex import fix_aliases, unknown_commands
from mcp_servers.files import DRAW_MATH, KATEX, script_policy, take_out_math
from mcp_servers.infographic_plot import chart_html, compute, plot_svg, split_curve

WIDTH = 1080                                     # 그림의 가로 크기 (CSS px. PNG 는 두 배로 찍는다)
MAX_SECTIONS, MAX_ITEMS, MAX_CHARS = 10, 14, 12_000
THEMES = {"navy": ("#14204a", "#0f7f78"), "teal": ("#0b4f4a", "#d9601a"), "purple": ("#3b1d6e", "#db2777"),
          "green": ("#14532d", "#b45309"), "red": ("#7f1d1d", "#0f7f78"), "orange": ("#7c2d12", "#0f7f78")}
ACCENTS = ("#0f7f78", "#c2540f", "#4f46e5", "#be185d")
SMALL = {"plot", "formula", "quote", "chart"}    # 연달아 오면 두 칸으로 나란히 놓는 블록
LONG_LATEX = 70                                  # 이보다 긴 수식은 한 줄을 다 쓴다
# 수식을 그린 뒤, 칸보다 넓은 수식은 들어갈 만큼 줄인다
SCRIPT = DRAW_MATH + """
document.querySelectorAll('.math.display').forEach(function (e) {
  var drawn = e.querySelector('.katex-html'), size = parseFloat(getComputedStyle(e).fontSize);
  if (!drawn) return;
  drawn.style.display = 'inline-block'; drawn.style.whiteSpace = 'nowrap';
  var wide = drawn.getBoundingClientRect().width;
  if (wide > e.clientWidth) e.style.fontSize = size * e.clientWidth / wide * 0.98 + 'px';
});"""


# ── 모델이 보내는 내용 ─────────────────────────────────────────
class _Loose(BaseModel):
    """모르는 키는 무시하고 숫자는 글로 받는다 (모델이 조금 다르게 써도 그릴 수 있게)."""
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)

    @model_validator(mode="before")
    @classmethod
    def _drop_nulls(cls, data):
        return {k: v for k, v in data.items() if v is not None} if isinstance(data, dict) else data


class Plot(_Loose):
    curves: list[str]
    x: tuple[float, float] = (-5, 5)
    y: tuple[float, float] | None = None
    points: list[tuple[float, float, str]] = []

    @field_validator("points", mode="before")
    @classmethod
    def _points(cls, value):
        """[1, 0] · [1, 0, "이름"] · {"x": 1, "y": 0, "label": "이름"} 을 모두 받는다."""
        rows = [[p.get("x"), p.get("y"), p.get("label", "")] if isinstance(p, dict) else list(p) for p in value or []]
        return [(*r[:2], str(r[2]) if len(r) > 2 else "") for r in rows]

    @model_validator(mode="after")
    def _check(self):
        if not 1 <= len(self.curves) <= 5:
            raise ValueError("curves 는 1~5개여야 합니다")
        for name, span in (("x", self.x), ("y", self.y)):
            if span and not (all(map(math.isfinite, span)) and 1e-6 < span[1] - span[0] < 1e6):
                raise ValueError(f"{name} 범위는 [작은 수, 큰 수] 여야 합니다")
        for curve in self.curves:                # 식을 읽을 수 있는지 미리 본다
            left, right = split_curve(curve)
            for side in (left, right):
                if side is not None:
                    compute(side, x=1.0, **({"y": 1.0} if left is not None else {}))
        return self


class Item(_Loose):
    label: str = ""
    title: str = ""
    text: str = ""
    points: list[str] = []
    icon: str = ""
    value: str = ""
    latex: str = ""
    plot: Plot | None = None
    source: str = ""
    parent: str = ""

    @model_validator(mode="before")
    @classmethod
    def _plain_text(cls, data):
        return {"title": data} if isinstance(data, str) else data


class Section(_Loose):
    type: Literal["timeline", "steps", "cycle", "layers", "tree", "compare", "cards", "stats",
                  "table", "chart", "plot", "formula", "code", "quote", "callout"]
    heading: str = ""
    text: str = ""
    items: list[Item] = []
    header: list[str] = []                       # table
    rows: list[list[str]] = []
    kind: Literal["bar", "line", "pie"] = "bar"  # chart
    labels: list[str] = []
    values: list[float] = []
    series: list[dict] = []
    unit: str = ""
    plot: Plot | None = None
    latex: str = ""
    language: str = ""
    code: str = ""
    source: str = ""

    @model_validator(mode="before")
    @classmethod
    def _other_shapes(cls, data):
        """모델이 가끔 쓰는 다른 모양도 받는다 : {"compare": {...}} · items 대신 columns 나 left/right (실측)."""
        if not isinstance(data, dict):
            return data
        if "type" not in data and (name := next((k for k in data if k in ITEM_TYPES or k in ("table", "chart", "quote", "callout")), None)):
            inner = data[name]
            more = inner if isinstance(inner, dict) else {"items": inner} if isinstance(inner, list) else {"text": inner}
            data = {**{k: v for k, v in data.items() if k != name}, **more, "type": name}
        if data.get("type") in ITEM_TYPES and not data.get("items"):
            found = next((v for k, v in data.items() if isinstance(v, list) and v and k != "rows"), None)
            sides = [v for v in data.values() if isinstance(v, dict)]
            if found or len(sides) > 1:
                data = {**data, "items": found or sides}
        return data

    @model_validator(mode="after")
    def _filled(self):
        """종류마다 꼭 있어야 하는 것."""
        if self.type in ITEM_TYPES:
            if not 1 <= len(self.items) <= MAX_ITEMS:
                raise ValueError(f'{self.type} 에는 items 가 1~{MAX_ITEMS}개 있어야 합니다. 예: '
                                 f'{{"type":"{self.type}","items":[{{"title":"가","text":"설명"}},{{"title":"나","text":"설명"}}]}}')
        elif self.type == "table":
            if not self.rows or len(self.rows) > 16:
                raise ValueError("table 에는 rows 가 1~16줄 있어야 합니다")
        elif self.type == "chart":
            self._check_chart()
        elif self.type in ("quote", "callout"):
            if not (self.text or self.source):
                raise ValueError(f"{self.type} 에는 text 가 있어야 합니다")
        elif not getattr(self, self.type):       # plot · formula(latex) · code
            raise ValueError(f"{self.type} 에는 {self.type} 이 있어야 합니다")
        return self

    @property
    def formula(self) -> str:
        return self.latex

    def _check_chart(self):
        rows = self.chart_series()
        if not self.labels or len(self.labels) > 24 or any(len(v) != len(self.labels) for _, v in rows):
            raise ValueError("chart 는 labels(1~24개)와 values 의 개수가 같아야 합니다")
        if not all(math.isfinite(v) for _, vs in rows for v in vs):
            raise ValueError("chart 의 값은 숫자여야 합니다")
        if self.kind == "pie" and (min(rows[0][1]) < 0 or sum(rows[0][1]) <= 0):
            raise ValueError("pie 의 값은 0 이상이고 합이 0 보다 커야 합니다")

    def chart_series(self) -> list[tuple[str, list[float]]]:
        if self.series:
            return [(str(s.get("name", "")), [float(v) for v in s.get("values", [])]) for s in self.series[:6]]
        return [("", self.values)]


ITEM_TYPES = {"timeline", "steps", "cycle", "layers", "tree", "compare", "cards", "stats"}


class Spec(_Loose):
    title: str
    subtitle: str = ""
    theme: str = "navy"
    note: str = ""
    sections: list[Section]


def read_spec(**data) -> Spec:
    """모델이 보낸 값 → Spec. 틀린 곳이 있으면 모델이 읽고 고칠 수 있는 말로 ValueError."""
    data["sections"] = _repair(data["sections"])
    if not data["sections"] or len(data["sections"]) > MAX_SECTIONS:
        raise ValueError(f"sections 는 1~{MAX_SECTIONS}개여야 합니다. 핵심만 골라 주세요")
    if (size := len(str(data))) > MAX_CHARS:
        raise ValueError(f"내용이 너무 많습니다 ({size:,}자). 한 장에 들어가게 {MAX_CHARS:,}자 안으로 줄이세요")
    try:
        spec = Spec.model_validate(data)
    except ValidationError as e:
        raise ValueError("\n".join(f"- {'.'.join(map(str, err['loc']))}: {err['msg'].removeprefix('Value error, ')}"
                                   for err in e.errors()[:6])) from e
    if all(s.type in ("callout", "quote") for s in spec.sections):
        raise ValueError("내용이 너무 적습니다. steps · cards · compare · table 처럼 내용을 담는 블록을 2개 이상 넣으세요")
    wrong = sorted({n for tex in _all_latex(spec) for n in unknown_commands(tex)})
    if wrong:
        raise ValueError("KaTeX 가 모르는 수식 명령이 있습니다: " + ", ".join("\\" + n for n in wrong))
    return spec


def parse_sections(value):
    """모델이 sections 를 JSON 글로 보내면 목록으로 바꾼다 (글 안의 LaTeX 처럼 \\ 를 잘못 쓴 곳은 고쳐 읽는다)."""
    if not isinstance(value, str):
        return value
    for text in (value, re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", value)):
        try:
            return json.JSONDecoder(strict=False).raw_decode(text.strip())[0]        # 목록 뒤에 남는 괄호 등은 버린다
        except json.JSONDecodeError:
            pass
    return value


def _repair(value):
    r"""JSON 에서 \frac · \beta · \times 의 \f · \b · \t 가 제어 문자로 읽힌 것을 되돌린다."""
    if isinstance(value, dict):
        return {k: v if k == "code" else _repair(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_repair(v) for v in value]
    if isinstance(value, str):
        return re.sub(r"[\f\b\t\r](?=[a-z])", lambda m: {"\f": "\\f", "\b": "\\b", "\t": "\\t", "\r": "\\r"}[m.group(0)], value)
    return value


def _all_latex(spec: Spec) -> list[str]:
    """그림에 들어가는 수식 본문들."""
    found = []
    for s in spec.sections:
        texts = [spec.title, spec.subtitle, spec.note, s.heading, s.text, *(c for row in s.rows for c in row)]
        found.append(fix_latex(s.latex))
        for i in s.items:
            found.append(fix_latex(i.latex))
            texts += [i.title, i.text, i.label, *i.points]
        found += [html.unescape(m) for t in texts for m in re.findall(r'<span class="math[^>]*>(.*?)</span>', "".join(take_out_math(fix_aliases(t))[1]), re.DOTALL)]
    return [f for f in found if f]


# ── 글 · 수식 ─────────────────────────────────────────────────
def fix_latex(tex: str) -> str:
    """latex 칸의 수식 본문 (앞뒤 $ 는 떼고, 자주 나오는 오타는 고친다)."""
    tex = re.sub(r"^\s*(\$\$?|\\\[|\\\()|(\$\$?|\\\]|\\\))\s*$", "", tex).strip()
    return fix_aliases(f"$${tex}$$")[2:-2] if tex else ""


def _small_marks(text: str) -> str:
    """$ 없이 쓴 첨자 : c_p · log_2 x · log_{0.5} x · a^y · x^{10}  (snake_case 이름은 건드리지 않는다)"""
    text = re.sub(r"(?<![\w])(log|lim|[A-Za-zΑ-Ωα-ω])_(?:\{([^{}\n]{1,12})\}|([A-Za-z0-9])(?!\w))",
                  lambda m: f"{m[1]}<sub>{m[2] or m[3]}</sub>", text)
    return re.sub(r"(?<=[A-Za-z0-9)>])\^(?:\{([^{}\n]{1,12})\}|(-?\d+|[A-Za-z])(?!\w))", lambda m: f"<sup>{m[1] or m[2]}</sup>", text)


def rich(text: str) -> str:
    """글 → HTML. $수식$ · **굵게** · `코드` · 줄바꿈만 알아듣고, 나머지는 모두 글자로 보인다."""
    text, maths = take_out_math(fix_aliases(text.strip()))
    out = html.escape(text)
    parts = re.split(r"`([^`\n]+)`", out)         # 홀수 번째가 `코드`
    out = "".join(f"<code>{p}</code>" if k % 2 else _small_marks(p) for k, p in enumerate(parts))
    out = re.sub(r"\*\*(?!\s)([^*\n]+?)(?<!\s)\*\*", r"<b>\1</b>", out).replace("\n", "<br>")
    return re.sub(r"MATHPH(\d+)X", lambda m: maths[int(m.group(1))].replace(" display", ""), out)


def formula(tex: str) -> str:
    return f'<div class="math display">{html.escape(fix_latex(tex))}</div>' if tex.strip() else ""


def tag(name: str, text: str, css: str = "") -> str:
    """글이 있을 때만 만드는 칸."""
    return f"<{name}{f' class={css!r}' if css else ''}>{rich(text)}</{name}>" if text.strip() else ""


def draw_plot(plot: Plot | None) -> str:
    return plot_svg(plot.curves, plot.x, plot.y, plot.points) if plot else ""


def body(item: Item) -> str:
    """블록 안의 항목 하나 : 값 · 제목 · 수식 · 그래프 · 글 · 목록 · 출처 (있는 것만)."""
    points = "".join(f"<li>{rich(p)}</li>" for p in item.points if p.strip())
    title = tag("h3", f"{item.icon} {item.title}".strip())
    return (title + tag("div", item.value, "value") + formula(item.latex) + draw_plot(item.plot) + tag("p", item.text)
            + (f"<ul>{points}</ul>" if points else "") + tag("div", item.source, "source"))


# ── 블록 ──────────────────────────────────────────────────────
def draw_timeline(s: Section) -> str:
    return '<div class="timeline">' + "".join(
        f'<div class="when">{rich(i.label)}</div><div class="dot"></div><div class="card">{body(i)}</div>' for i in s.items) + "</div>"


def columns(count: int) -> int:
    """항목 수 → 한 줄에 놓을 개수 (마지막 줄이 휑하지 않게)."""
    return count if count <= 4 else 3 if count in (5, 6, 9) else 4


def draw_steps(s: Section) -> str:
    for i in s.items:                            # 번호는 여기서 붙이므로 모델이 붙인 번호는 뺀다
        i.label = re.sub(r"^\s*([①-⑳]|\d+[.)]|\d+\s*(단계)?$)\s*", "", i.label)
    return f'<div class="grid steps" style="--n:{columns(len(s.items))}">' + "".join(
        f'<div class="card"><div class="no">{n}</div>{tag("div", i.label, "label")}{body(i)}</div>' for n, i in enumerate(s.items, 1)) + "</div>"


def draw_cycle(s: Section) -> str:
    n = len(s.items)
    if not 3 <= n <= 6 or any(len(i.text) + sum(map(len, i.points)) > 70 or i.latex or i.plot for i in s.items):
        return draw_steps(s) + '<div class="again">↻ 처음으로 돌아가 되풀이</div>'      # 둥글게 놓으면 겹친다
    w, h, rx, ry = 984, 560, 340, 205

    def spot(k): return w / 2 + rx * math.sin(2 * math.pi * k / n), h / 2 - ry * math.cos(2 * math.pi * k / n)
    arrows = []
    for k in range(n):                           # 화살표는 이웃한 두 항목의 가운데에
        (ax, ay), (bx, by), (cx, cy) = spot(k + .47), spot(k + .53), spot(k + .5)
        arrows.append(f'<path d="M-9 -9L9 0L-9 9Z" transform="translate({cx:.0f} {cy:.0f}) rotate({math.degrees(math.atan2(by - ay, bx - ax)):.0f})"/>')
    cards = "".join('<div class="card" style="left:{:.0f}px;top:{:.0f}px"><div class="no">{}</div>{}</div>'.format(*spot(k), k + 1, body(i))
                    for k, i in enumerate(s.items))
    return (f'<div class="cycle"><svg viewBox="0 0 {w} {h}"><ellipse cx="{w / 2}" cy="{h / 2}" rx="{rx}" ry="{ry}"/>{"".join(arrows)}</svg>{cards}'
            + (f'<div class="center">{rich(s.text)}</div>' if s.text else "") + "</div>")


def draw_layers(s: Section) -> str:
    return '<div class="layers">' + "".join(
        f'<div class="card">{body(i)}{tag("div", i.label, "label")}</div>' for i in s.items) + "</div>"


def draw_tree(s: Section) -> str:
    """parent(위 항목의 title)로 이어 붙인다. 부모가 없거나 서로 물고 있는 항목은 맨 위에 놓는다."""
    def name(title): return title.split("(")[0].strip()              # '이삭 (사라의 아들)' 도 parent "이삭" 으로 찾는다
    names = {name(i.title) for i in s.items}
    children: dict[str, list[Item]] = {}
    for i in s.items:
        parent = name(i.parent)
        children.setdefault(parent if parent in names and parent != name(i.title) else "", []).append(i)
    seen: set[int] = set()

    def branch(items):
        rows = ""
        for i in items:
            if id(i) not in seen:
                seen.add(id(i))
                inner = branch(children.get(name(i.title), []))
                rows += f'<li><div class="card">{body(i)}{tag("div", i.label, "label")}</div>{f"<ul>{inner}</ul>" if inner else ""}</li>'
        return rows
    return f'<ul class="tree">{branch(children.get("", []))}{branch(s.items)}</ul>'


def draw_compare(s: Section) -> str:
    n = len(s.items)
    return f'<div class="grid compare" style="--n:{2 if n == 4 else min(n, 3)}">' + "".join(
        f'<div class="card" style="--c:{ACCENTS[k % 4]}"><h3 class="cap">{rich(f"{i.icon} {i.title}")}</h3>'
        f'{body(i.model_copy(update={"title": "", "icon": ""}))}</div>' for k, i in enumerate(s.items)) + "</div>"


def draw_cards(s: Section) -> str:
    n = len(s.items)
    return f'<div class="grid cards" style="--n:{2 if n in (2, 4) else min(n, 3)}">' + "".join(
        f'<div class="card" style="--c:{ACCENTS[k % 4]}">{tag("div", i.label, "label")}{body(i)}</div>' for k, i in enumerate(s.items)) + "</div>"


def draw_stats(s: Section) -> str:
    return f'<div class="grid stats" style="--n:{columns(len(s.items))}">' + "".join(
        f'<div class="card" style="--c:{ACCENTS[k % 4]}"><div class="value">{rich(i.value or i.title)}</div>'
        f'{tag("h3", i.label or (i.title if i.value else ""))}{tag("p", i.text)}{tag("div", i.source, "source")}</div>'
        for k, i in enumerate(s.items)) + "</div>"


def draw_table(s: Section) -> str:
    wide = max(len(s.header), *map(len, s.rows))
    head = "".join(f"<th>{rich(c)}</th>" for c in s.header + [""] * (wide - len(s.header))) if s.header else ""
    rows = "".join("<tr>" + "".join(f"<td>{rich(c)}</td>" for c in row + [""] * (wide - len(row))) + "</tr>" for row in s.rows)
    return f"<table>{f'<tr>{head}</tr>' if head else ''}{rows}</table>"


def draw_code(s: Section) -> str:
    return f'<pre>{html.escape(s.code.strip(chr(10)))}</pre>'


def draw_section(s: Section) -> str:
    inner = {
        "chart": lambda: f'<div class="card">{chart_html(s.kind, s.labels, s.chart_series(), s.unit)}</div>',
        "plot": lambda: f'<div class="card">{draw_plot(s.plot)}</div>',
        "formula": lambda: f'<div class="card big">{formula(s.latex)}</div>',
        "quote": lambda: f'<blockquote>{rich(s.text)}{tag("div", s.source, "source")}</blockquote>',
        "callout": lambda: f'<div class="callout">{rich(s.text)}{tag("div", s.source, "source")}</div>',
    }.get(s.type) or (lambda: globals()[f"draw_{s.type}"](s))
    lead = tag("p", s.text, "lead") if s.type not in ("quote", "callout", "cycle") else ""
    under = s.type in SMALL                      # 그래프 · 수식의 설명은 아래에, 나머지는 위에
    return f'<section>{tag("h2", s.heading)}{"" if under else lead}{inner()}{lead if under else ""}</section>'


def rows_of(sections: list[Section]) -> list[list[Section]]:
    """작은 블록이 둘 잇따르면 한 줄에 나란히."""
    rows, rest = [], list(sections)
    while rest:
        pair = len(rest) > 1 and all(s.type in SMALL and len(s.latex) <= LONG_LATEX for s in rest[:2])
        rows.append([rest.pop(0) for _ in range(2 if pair else 1)])
    return rows


def render(spec: Spec, footer: str) -> str:
    main, second = THEMES.get(spec.theme, THEMES["navy"])
    inner = "".join(f'<div class="pair">{"".join(map(draw_section, row))}</div>' if len(row) > 1 else draw_section(row[0])
                    for row in rows_of(spec.sections))
    return (PAGE.replace("__POLICY__", script_policy(SCRIPT)).replace("__KATEX__", KATEX).replace("__MAIN__", main).replace("__SECOND__", second)
            .replace("__SCRIPT__", SCRIPT)
            .replace("__BODY__", f"<header><h1>{rich(spec.title)}</h1>{tag('p', spec.subtitle)}</header>{inner}"
                                 f"<footer>{tag('div', spec.note)}{html.escape(footer)}</footer>"))


BACKGROUND = (253, 251, 246)                     # 바탕색 #fdfbf6 (infographic.py 가 아래쪽 빈 곳을 잘라 낼 때 쓴다)
PAGE = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline' https://cdn.jsdelivr.net__POLICY__">
<link rel="stylesheet" href="__KATEX__.css">
<style>
:root { --main: __MAIN__; --second: __SECOND__; --line: #dfe3ea; --sub: #56607a; }
* { box-sizing: border-box; margin: 0; }
body { width: 1080px; padding: 46px 48px 30px; background: #fdfbf6; color: #1b2440; font: 20px/1.5 "Apple SD Gothic Neo", "Noto Sans CJK KR", "Noto Sans KR", "Malgun Gothic", sans-serif;
       word-break: keep-all; overflow-wrap: anywhere; }
header { text-align: center; margin-bottom: 34px; }
h1 { font-size: 54px; line-height: 1.22; color: var(--main); letter-spacing: -.02em; text-wrap: balance; }
header p { font-size: 24px; color: var(--sub); margin-top: 10px; text-wrap: balance; }
section { margin-bottom: 30px; min-width: 0; }
h2 { font-size: 28px; line-height: 1.3; color: var(--main); margin-bottom: 14px; padding-left: 14px; border-left: 7px solid var(--second); }
h3 { font-size: 23px; line-height: 1.35; }
.lead { color: var(--sub); margin-bottom: 12px; } .card + .lead { margin: 10px 4px 0; }
.card { background: #fff; border: 2px solid var(--line); border-radius: 16px; padding: 16px 20px; min-width: 0; }
.card p { margin-top: 5px; } .card ul { margin-top: 6px; padding-left: 22px; } .card li { margin-top: 3px; }
.grid { display: grid; gap: 18px; grid-template-columns: repeat(var(--n), minmax(0, 1fr)); }
.pair { display: grid; gap: 22px; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.pair section { display: flex; flex-direction: column; } .pair section > .card, .pair blockquote { flex: 1; display: flex; flex-direction: column; justify-content: center; }
.label { display: inline-block; font-size: 17px; font-weight: 700; color: var(--second); }
.source { margin-top: 8px; font-size: 17px; line-height: 1.5; color: var(--sub); border-left: 4px solid #e9b48f; padding-left: 11px; }
code { font: .9em ui-monospace, Menlo, monospace; background: #eef1f6; border-radius: 6px; padding: 1px 6px; }
.math.display { text-align: center; margin: 10px 0; font-size: 1.1em; } .katex-display { margin: 0; }
.big { display: flex; flex-direction: column; justify-content: center; border-color: var(--main); } .big .math { font-size: 1.45em; }

.timeline { display: grid; grid-template-columns: minmax(70px, max-content) 40px minmax(0, 1fr); }
.when { max-width: 190px; padding-top: 17px; text-align: right; font-size: 23px; line-height: 1.25; font-weight: 800; color: #b8470f; }
.dot { position: relative; }
.dot::before { content: ""; position: absolute; left: 18px; top: 0; bottom: 0; width: 4px; background: var(--second); }
.dot::after { content: ""; position: absolute; left: 9px; top: 20px; width: 22px; height: 22px; border-radius: 50%; background: #fff; border: 5px solid var(--second); }
.dot:nth-child(2)::before { top: 30px; } .dot:nth-last-child(2)::before { bottom: calc(100% - 30px); }
.timeline .card { margin: 0 0 14px 10px; }

.no { width: 34px; height: 34px; line-height: 34px; margin-bottom: 8px; border-radius: 50%; text-align: center; font-size: 19px; font-weight: 800; color: #fff; background: var(--second); }
.steps { gap: 18px 34px; } .steps .card { position: relative; } .steps .label { margin-bottom: 2px; }
.steps .card + .card::before { content: "➜"; position: absolute; left: -31px; top: 50%; transform: translateY(-50%); font-size: 25px; color: var(--second); }
.again { text-align: center; margin-top: 10px; font-weight: 700; color: var(--second); }

.cycle { position: relative; height: 640px; padding-top: 40px; } .cycle svg { display: block; width: 984px; height: 560px; }
.cycle ellipse { fill: none; stroke: var(--second); stroke-width: 4; stroke-dasharray: 10 8; } .cycle path { fill: var(--second); }
.cycle .card { position: absolute; width: 262px; margin-top: 40px; transform: translate(-50%, -50%); text-align: center; } .cycle .no { margin: 0 auto 6px; }
.cycle .center { position: absolute; left: 50%; top: 50%; width: 300px; transform: translate(-50%, -50%); text-align: center; font-size: 24px; font-weight: 700; color: var(--main); }

.layers .card { position: relative; display: grid; grid-template-columns: minmax(0, 1fr) auto; column-gap: 20px; border-left: 9px solid var(--second); }
.layers .card > * { grid-column: 1; } .layers .label { grid-column: 2; grid-row: 1 / span 6; align-self: center; text-align: right; max-width: 280px; }
.layers .card + .card { margin-top: 32px; }
.layers .card + .card::before { content: "▼"; position: absolute; left: 50%; top: -31px; font-size: 19px; color: var(--second); }

.tree, .tree ul { list-style: none; padding: 0; } .tree ul { margin-left: 26px; border-left: 3px solid var(--second); }
.tree li { position: relative; padding-top: 10px; } .tree ul > li { padding-left: 28px; }
.tree ul > li::before { content: ""; position: absolute; left: 0; top: 36px; width: 26px; height: 3px; background: var(--second); }
.tree ul > li:last-child::after { content: ""; position: absolute; left: -3px; top: 39px; bottom: 0; width: 3px; background: #fdfbf6; }
.tree .card { width: fit-content; padding: 10px 18px; } .tree .card ul { margin-left: 0; border: 0; list-style: disc; padding-left: 22px; }
.tree .card li { padding: 0; } .tree .card li::before, .tree .card li::after { display: none; }

.compare .card { border-color: var(--c); padding-top: 0; } .cap { margin: 0 -20px 12px; padding: 10px 18px; text-align: center; color: #fff; background: var(--c); border-radius: 13px 13px 0 0; font-size: 25px; }
.cards .card { border-top: 7px solid var(--c); } .cards .label { color: var(--c); }
.stats .card { text-align: center; } .value { font-size: 42px; line-height: 1.2; font-weight: 800; color: var(--c, var(--second)); }
.stats h3 { margin-top: 4px; font-size: 20px; } .stats .source { border: 0; padding: 0; }

table { width: 100%; border-collapse: separate; border-spacing: 0; background: #fff; border: 2px solid var(--line); border-radius: 16px; overflow: hidden; }
th { background: var(--main); color: #fff; text-align: left; } th, td { padding: 11px 16px; vertical-align: top; } td { border-top: 1px solid var(--line); }
td:first-child { font-weight: 700; } tr:nth-child(odd) td { background: #f8f9fb; }
pre { padding: 20px 24px; border-radius: 16px; background: #1a2238; color: #e6eaf5; font: 18px/1.6 ui-monospace, Menlo, "D2Coding", monospace; white-space: pre-wrap; }
blockquote { padding: 18px 24px; border-radius: 16px; background: #fff6ec; border: 2px solid #f3d2b3; font-size: 21px; }
blockquote .source { border: 0; padding: 0; text-align: right; font-weight: 700; color: #b8470f; }
.callout { padding: 22px 28px; border-radius: 18px; background: var(--main); color: #fff; font-size: 24px; font-weight: 600; text-align: center; text-wrap: balance; }
.callout .source { border: 0; padding: 0; color: #ffd9bd; } .callout code { background: rgba(255, 255, 255, .16); }

.plot { display: block; width: 100%; max-height: 430px; } .plot .grid { stroke: #e8ebf1; stroke-width: 1; display: inline; } .plot .axis { stroke: #39425c; stroke-width: 1.5; }
.plot text { fill: #56607a; font-size: 11.5px; } .plot .name { font-style: italic; font-size: 14px; } .plot .point { fill: #14204a; font-weight: 700; font-size: 12.5px; paint-order: stroke; stroke: #fff; stroke-width: 3px; }
.legend { text-align: center; font-size: 17px; color: var(--sub); } .legend span { margin: 0 10px; } .legend i, .pie i { display: inline-block; width: 13px; height: 13px; border-radius: 4px; margin-right: 7px; }
.bars { display: grid; grid-template-columns: minmax(60px, max-content) minmax(0, 1fr); gap: 10px 16px; align-items: center; } .bars > span { max-width: 260px; text-align: right; font-weight: 600; }
.bar { display: flex; align-items: center; gap: 10px; margin: 2px 0; } .bar i { height: 26px; min-width: 3px; border-radius: 0 8px 8px 0; } .bar b { font-size: 18px; }
.pie { display: flex; align-items: center; justify-content: center; gap: 28px; } .pie svg { width: 210px; flex: none; } .pie small { color: var(--sub); }
footer { padding-top: 6px; text-align: center; font-size: 16px; line-height: 1.6; color: #8188a0; }
</style></head>
<body>__BODY__
<script src="__KATEX__.js"></script><script>__SCRIPT__</script></body></html>
"""
