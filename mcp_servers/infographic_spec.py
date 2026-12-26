"""인포그래픽의 내용 : 모델이 보낸 값을 읽고 검사한다 → Spec (그리는 것은 infographic_draw.py).

모델은 도구 설명과 조금 다른 모양을 자주 보낸다 (칸 이름 · 따옴표 · LaTeX, 실측 10건에 1건). 그래서
  ① 뜻이 분명한 다른 모양은 알아서 맞춘다                  tidy_section
  ② 그래도 틀린 곳이 있으면 고칠 방법을 모델에게 알려 준다    read_spec 의 ValueError (칸 이름을 정확히 말해야 고칠 수 있다)
  ③ 다시 불렀을 때(skip_broken)는 틀린 블록만 빼고 그린다    블록 하나 때문에 그림 전체를 버리지 않는다
"""

import ast
import html
import json
import math
import re
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, PrivateAttr, ValidationError, field_validator, model_validator

from chatbot.latex import fix_aliases, unknown_commands
from mcp_servers.files import take_out_math
from mcp_servers.infographic_plot import compute, split_curve

MAX_SECTIONS, MAX_ITEMS, MAX_ROWS, MAX_CHARS = 10, 14, 16, 12_000

ITEM_TYPES = ("timeline", "steps", "cycle", "layers", "tree", "compare", "cards", "stats")       # items 를 쓰는 블록
TYPES = (*ITEM_TYPES, "table", "chart", "plot", "formula", "code", "quote", "callout")
SAME_TYPE = {"flow": "steps", "flowchart": "steps", "process": "steps", "step": "steps", "comparison": "compare", "card": "cards", "list": "cards",
             "grid": "cards", "points": "cards", "bullets": "cards", "stat": "stats", "metrics": "stats", "hierarchy": "tree", "layer": "layers",
             "stack": "layers", "graph": "plot", "function": "plot", "equation": "formula", "math": "formula", "latex": "formula",
             "text": "callout", "summary": "callout", "conclusion": "callout", "note": "callout", "paragraph": "callout"}
KINDS = {"column": "bar", "columns": "bar", "histogram": "bar", "donut": "pie", "doughnut": "pie", "area": "line"}
EXAMPLES = {                                     # 틀렸을 때 모델에게 보여 줄 바른 모양
    "table": '{"type":"table","header":["구분","A"],"rows":[["속도","빠름"]]}',
    "chart": '{"type":"chart","kind":"bar","labels":["1월","2월"],"values":[3,5]}',
    "plot": '{"type":"plot","plot":{"curves":["y = x^2 - 1"],"x":[-3,3]}}',
    "formula": '{"type":"formula","latex":"E = mc^2","text":"뜻"}',
    "code": '{"type":"code","code":"print(1)"}',
    "quote": '{"type":"quote","text":"인용한 글","source":"출처"}',
    "callout": '{"type":"callout","text":"결론 한 문장"}',
    **{name: f'{{"type":"{name}","items":[{{"title":"가","text":"설명"}},{{"title":"나","text":"설명"}}]}}' for name in ITEM_TYPES},
}


# ── ① 다른 모양 맞추기 ─────────────────────────────────────────
def parse_sections(value: Any) -> Any:
    """모델이 sections 를 글로 보내면 목록으로 바꾼다.

    전체를 읽을 수 없으면 블록마다 따로 읽고, 못 읽는 블록만 {"unreadable": 글} 로 둔다.

    Args:
        value: 모델이 보낸 sections.

    Returns:
        블록 목록. 블록이 하나도 없으면 글 그대로 (read_spec 이 알려 준다).
    """
    if not isinstance(value, str):
        return value
    if (whole := _read_json(value)) is not None:
        return whole
    return [_read_json(b) or {"unreadable": b} for b in _split_blocks(value)] or value


def _split_blocks(text: str) -> list[str]:
    """맨 바깥 { … } 들을 찾는다. 따옴표 안의 괄호는 세지 않는다."""
    blocks, depth, start, quoted, skip = [], 0, 0, False, False
    for n, ch in enumerate(text):
        if skip:
            skip = False
        elif ch == "\\":
            skip = True
        elif ch == '"':
            quoted = not quoted
        elif ch == "{" and not quoted:
            start = start if depth else n
            depth += 1
        elif ch == "}" and not quoted and depth:
            depth -= 1
            if not depth:
                blocks.append(text[start:n + 1])
    return blocks


def _read_json(text: str) -> Any:
    r"""조금 틀린 JSON 도 읽는다. 읽을 수 없으면 None.

    잘못 쓴 \ · 뒤에 남는 괄호 · Math.sqrt(5) · 작은따옴표를 받아 준다.
    """
    text = re.sub(r"(?<![\w\"'])Math\.(\w+)\(([\d.]+)\)", lambda m: _calculate(m[1] + f"({m[2]})", m[0]), text.strip())
    for candidate in (text, re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", text)):
        try:
            return json.JSONDecoder(strict=False).raw_decode(candidate)[0]
        except json.JSONDecodeError:
            pass
    try:
        return ast.literal_eval(text)            # 글 · 숫자 · 목록만 읽는다 (코드를 실행하지 않는다)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None


def _calculate(text: str, otherwise: str = "") -> str:
    try:
        return repr(float(compute(text)))
    except ValueError:
        return otherwise


def repair_text(value: Any) -> Any:
    r"""JSON 에서 LaTeX 명령의 앞부분이 제어 문자로 읽힌 것을 되돌린다.

    \frac · \beta · \times 의 \f · \b · \t 가 그렇게 된다.
    """
    if isinstance(value, dict):
        return {k: v if k == "code" else repair_text(v) for k, v in value.items()}
    if isinstance(value, list):
        return [repair_text(v) for v in value]
    if isinstance(value, str):
        return re.sub(r"[\f\b\t\r](?=[a-z])", lambda m: {"\f": "\\f", "\b": "\\b", "\t": "\\t", "\r": "\\r"}[m.group(0)], value)
    return value


def _first(data: dict, *names: str) -> Any:
    """names 가운데 처음으로 내용이 있는 칸의 값을 돌려준다."""
    return next((data[n] for n in names if data.get(n) not in (None, "", [], {})), None)


def _put(data: dict, name: str, *others: str) -> None:
    """name 칸이 비었으면 비슷한 이름의 칸에서 가져온다."""
    if _first(data, name) is None and (value := _first(data, *others)) is not None:
        data[name] = value


def tidy_section(data: Any) -> dict:
    """블록 하나를 정해진 모양으로 바꾼다.

    예) {"compare": {...}} · 수식을 formula 칸에 쓴 것 · items 대신 columns 나 left/right.

    Args:
        data: 모델이 보낸 블록.

    Returns:
        정해진 칸 이름을 쓰는 블록.

    Raises:
        ValueError: 블록으로 읽을 수 없을 때.
    """
    if isinstance(data, str):
        return {"type": "callout", "text": data}
    if not isinstance(data, dict):
        raise ValueError("블록은 {\"type\": ...} 모양이어야 합니다")
    if "unreadable" in data:
        raise ValueError("JSON 으로 읽을 수 없습니다. 따옴표와 괄호를 확인하고, 숫자 칸에는 계산식 대신 2.24 처럼 값을 쓰세요")
    data = {k: v for k, v in data.items() if v is not None}
    if "type" not in data and (name := next((k for k in data if k in TYPES), None)):
        inner = data.pop(name)
        data |= inner if isinstance(inner, dict) else {"items": inner} if isinstance(inner, list) else {"text": inner}
        data["type"] = name
    kind = str(data.get("type", "")).strip().lower()
    kind = data["type"] = SAME_TYPE.get(kind, kind)
    if kind not in TYPES and (guess := "cards" if _first(data, "items") else "callout" if _first(data, "text") else None):
        kind = data["type"] = guess
    _put(data, "heading", "title")
    if kind in ITEM_TYPES:
        _tidy_items(data)
    elif kind == "table":
        _tidy_table(data)
    elif kind == "chart":
        _tidy_chart(data)
    elif kind == "plot":
        if not isinstance(data.get("plot"), dict):
            _put(data, "curves", "plot", "functions", "equations", "function", "equation", "expression", "latex")
            data["plot"] = {k: data[k] for k in ("curves", "x", "y", "points") if k in data}
    elif kind == "formula":
        _put(data, "latex", "formula", "equation", "tex", "math", "expression", "content", "value", "code")
        if not data.get("latex") and data.get("items"):       # 수식 여러 개 → 수식이 든 카드들
            data["type"] = "cards"
        elif not data.get("latex") and data.get("text"):
            if re.search(r"[\\=^]", str(data["text"])) and not re.search(r"[가-힣]", str(data["text"])):
                data["latex"] = data.pop("text")
            else:
                data["type"] = "callout"
    elif kind == "code":
        _put(data, "code", "content", "text", "snippet", "value")
        if data.get("code") == data.get("text"):
            data.pop("text", None)
    else:                                        # quote · callout
        _put(data, "text", "content", "quote", "callout", "body", "message", "heading")
        if data.get("heading") == data.get("text"):
            data.pop("heading", None)
    return data


def _tidy_items(data: dict) -> None:
    if not data.get("items"):
        found = next((v for k, v in data.items() if isinstance(v, list) and v and k != "rows"), None)
        sides = [v for v in data.values() if isinstance(v, dict)]
        data["items"] = found or (sides if len(sides) > 1 else [])
    if isinstance(data["items"], dict):          # {"가": "설명"} · {"a": {"title": …}}
        data["items"] = [v if isinstance(v, dict) else {"title": k, "text": v} for k, v in data["items"].items()]


def _tidy_table(data: dict) -> None:
    _put(data, "header", "headers", "columns")
    _put(data, "rows", "data", "items", "body")
    rows = data.get("rows")
    if isinstance(rows, list) and rows and all(isinstance(r, dict) for r in rows):     # [{"구분": "속도", "A": "빠름"}]
        keys = list(dict.fromkeys(k for r in rows for k in r))
        data["rows"] = [[r.get(k, "") for k in keys] for r in rows]
        data.setdefault("header", keys)


def _tidy_chart(data: dict) -> None:
    _put(data, "kind", "chart_type", "chartType", "style")
    kind = str(data.get("kind", "bar")).lower()
    data["kind"] = KINDS.get(kind, kind)
    pairs = _first(data, "data", "items")
    if not _first(data, "values", "series") and isinstance(pairs, list) and all(isinstance(p, dict) for p in pairs):
        data["labels"] = [_first(p, "label", "name", "title", "x") for p in pairs]
        data["values"] = [_first(p, "value", "y", "count") or 0 for p in pairs]
    if isinstance(data.get("values"), list):
        data["values"] = [_number(v) for v in data["values"]]


def _number(value: Any) -> Any:
    """'1,200건' · '12.5%' 같은 글을 숫자로 바꾼다."""
    m = re.search(r"-?\d[\d,]*\.?\d*", value) if isinstance(value, str) else None
    return float(m[0].replace(",", "")) if m else value


# ── 내용의 모양 ───────────────────────────────────────────────
class _Loose(BaseModel):
    """모르는 키는 무시하고 숫자는 글로 받는다 (모델이 조금 다르게 써도 그릴 수 있게)."""
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)

    @model_validator(mode="before")
    @classmethod
    def _drop_nulls(cls, data: Any) -> Any:
        return {k: v for k, v in data.items() if v is not None} if isinstance(data, dict) else data


class Plot(_Loose):
    curves: list[str] = []
    x: tuple[float, float] = (-5, 5)
    y: tuple[float, float] | None = None
    points: list[tuple[float, float, str]] = []

    @model_validator(mode="before")
    @classmethod
    def _tidy(cls, data: Any) -> Any:
        if isinstance(data, (str, list)):
            data = {"curves": data}
        data = dict(data)
        _put(data, "curves", "functions", "equations", "curve", "function", "equation", "expression")
        curves = data.get("curves", [])
        curves = curves if isinstance(curves, list) else [curves]
        data["curves"] = [str(_first(c, "expression", "equation", "expr", "curve", "function", "latex", "formula", "y") or "") if isinstance(c, dict) else c for c in curves]
        return data

    @field_validator("points", mode="before")
    @classmethod
    def _points(cls, value: Any) -> list:
        """점을 (x, y, 이름) 으로 맞춘다.

        [1, 0] · [1, 0, "이름"] · {"x": 1, "y": 0, "label": "이름"} 을 모두 받는다.
        """
        rows = [[p.get("x"), p.get("y"), p.get("label", "")] if isinstance(p, dict) else list(p) for p in value or []]
        return [(*(float(compute(v)) if isinstance(v, str) else v for v in r[:2]), str(r[2]) if len(r) > 2 else "") for r in rows]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len(self.curves) > 5 or not (self.curves or self.points):
            raise ValueError(f"plot 의 curves 에 식을 1~5개 넣어야 합니다. 예: {EXAMPLES['plot']}")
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
    def _tidy(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return {"title": data}
        data = dict(data)
        _put(data, "title", "name", "heading")
        _put(data, "text", "description", "desc", "content", "detail")
        _put(data, "latex", "formula", "equation")
        _put(data, "points", "items", "bullets", "list")
        if isinstance(data.get("text"), list):
            data["points"] = data.pop("text")
        points = data.get("points", [])
        data["points"] = [" ".join(map(str, p.values())) if isinstance(p, dict) else p for p in (points if isinstance(points, list) else [points])]
        return data


class Section(_Loose):
    type: str
    heading: str = ""
    text: str = ""
    items: list[Item] = []
    header: list[str] = []                       # table
    rows: list[list[str]] = []
    kind: str = "bar"                            # chart : bar · line · pie
    labels: list[str] = []
    values: list[float] = []
    series: list[dict] = []
    unit: str = ""
    plot: Plot | None = None
    latex: str = ""                              # formula
    code: str = ""
    source: str = ""

    @model_validator(mode="before")
    @classmethod
    def _tidy(cls, data: Any) -> Any:
        return tidy_section(data)

    @model_validator(mode="after")
    def _filled(self) -> Self:
        """종류마다 꼭 있어야 하는 것을 확인한다. 틀리면 바른 모양을 함께 보여 준다."""
        if self.type not in TYPES:
            raise ValueError(f"type 은 {' · '.join(TYPES)} 가운데 하나여야 합니다")
        need = {"table": ("rows", self.rows), "plot": ("plot", self.plot), "formula": ("latex", self.latex.strip()), "code": ("code", self.code.strip()),
                "chart": ("labels 와 values", self.labels), "quote": ("text", self.text or self.source), "callout": ("text", self.text or self.source)}
        name, value = need.get(self.type, ("items", self.items))
        if not value:
            raise ValueError(f"{self.type} 블록의 '{name}' 칸이 비었습니다. 예: {EXAMPLES[self.type]}")
        if len(self.items) > MAX_ITEMS or len(self.rows) > MAX_ROWS:
            raise ValueError(f"항목이 너무 많습니다. items 는 {MAX_ITEMS}개, rows 는 {MAX_ROWS}줄까지입니다")
        if self.type == "chart":
            self._check_chart()
        if wrong := sorted({n for tex in all_latex(self) for n in unknown_commands(tex)}):
            raise ValueError("KaTeX 가 모르는 수식 명령이 있습니다: " + ", ".join("\\" + n for n in wrong))
        return self

    def _check_chart(self) -> None:
        rows = self.chart_series()
        if self.kind not in ("bar", "line", "pie"):
            raise ValueError("chart 의 kind 는 bar · line · pie 가운데 하나여야 합니다")
        if len(self.labels) > 24 or any(len(v) != len(self.labels) for _, v in rows):
            raise ValueError(f"chart 는 labels(1~24개)와 values 의 개수가 같아야 합니다. 예: {EXAMPLES['chart']}")
        if not all(math.isfinite(v) for _, vs in rows for v in vs):
            raise ValueError("chart 의 값은 숫자여야 합니다")
        if self.kind == "pie" and (min(rows[0][1]) < 0 or sum(rows[0][1]) <= 0):
            raise ValueError("pie 의 값은 0 이상이고 합이 0 보다 커야 합니다")

    def chart_series(self) -> list[tuple[str, list[float]]]:
        if self.series:
            return [(str(s.get("name", "")), [float(_number(v)) for v in s.get("values") or s.get("data") or []]) for s in self.series[:6]]
        return [("", self.values)]


class Spec(_Loose):
    title: str
    subtitle: str = ""
    theme: str = "navy"
    note: str = ""
    sections: list[Section]
    _dropped: list[str] = PrivateAttr(default_factory=list)      # 틀려서 뺀 블록들 (skip_broken)


# ── ②③ 검사 ──────────────────────────────────────────────────
def read_spec(skip_broken: bool = False, **data: Any) -> Spec:
    """모델이 보낸 값을 읽고 검사한다.

    Args:
        skip_broken: 틀린 블록 · 넘치는 항목을 빼고 남은 것으로 그린다.
        **data: 모델이 보낸 값 (title · sections 등).

    Returns:
        검사를 마친 내용.

    Raises:
        ValueError: 틀린 곳이 있을 때 (모델이 읽고 고칠 수 있는 말로). skip_broken 이면 남은 것이 없을 때만.
    """
    raw = data.pop("sections")
    if not isinstance(raw, list):
        raw = [raw] if isinstance(raw, dict) else None
    if not raw:
        raise ValueError(f"sections 를 읽을 수 없습니다. 블록의 목록(JSON 배열)으로 보내세요. 예: [{EXAMPLES['cards']}]")
    if not skip_broken and len(raw) > MAX_SECTIONS:
        raise ValueError(f"블록이 {len(raw)}개로 너무 많습니다. 핵심만 골라 {MAX_SECTIONS}개 안으로 줄이세요")
    if not skip_broken and (size := len(str(raw))) > MAX_CHARS:
        raise ValueError(f"내용이 너무 많습니다 ({size:,}자). 한 장에 들어가게 {MAX_CHARS:,}자 안으로 줄이세요")

    sections, problems, size = [], [], 0
    for n, block in enumerate(repair_text(raw), 1):
        size += len(str(block))
        if skip_broken and (len(sections) == MAX_SECTIONS or (sections and size > MAX_CHARS)):
            problems.append(f"{n}번째 블록부터: 자리가 모자람")
            break
        try:
            sections.append(_read_section(block, skip_broken))
        except ValueError as e:
            problems.append(f"{n}번째 블록: {_reasons(e)}")
    if problems and not skip_broken:
        raise ValueError("\n".join("- " + p for p in problems[:6]))
    if all(s.type in ("callout", "quote") for s in sections) and not (skip_broken and sections):
        raise ValueError("\n".join(problems) or "내용이 너무 적습니다. steps · cards · compare · table 처럼 내용을 담는 블록을 2개 이상 넣으세요")
    spec = Spec(sections=sections, **{k: _safe_line(v) for k, v in data.items()})
    spec._dropped = problems
    return spec


def _validate(block: Any) -> Section:
    try:
        return Section.model_validate(block)
    except (TypeError, AttributeError, KeyError, IndexError) as e:      # 목록 자리에 숫자가 온 것 등
        kind = str(block.get("type")) if isinstance(block, dict) else ""
        raise ValueError(f"값의 모양이 맞지 않습니다. 예: {EXAMPLES.get(kind, EXAMPLES['cards'])}") from e


def _read_section(block: Any, skip_broken: bool) -> Section:
    try:
        return _validate(block)
    except ValueError:
        if not skip_broken or not isinstance(block, dict):
            raise
    block = tidy_section(block)                  # 넘치는 항목과 틀린 그래프만 빼면 되는지 한 번 더 본다
    items = block.get("items")
    if isinstance(items, list):
        block["items"] = [{k: v for k, v in i.items() if k != "plot"} if isinstance(i, dict) else i for i in items[:MAX_ITEMS]]
    if isinstance(block.get("rows"), list):
        block["rows"] = block["rows"][:MAX_ROWS]
    return _validate(block)


def _reasons(error: ValueError) -> str:
    if not isinstance(error, ValidationError):
        return str(error)
    return " / ".join((f"{'.'.join(map(str, e['loc']))}: " if e["loc"] else "") + e["msg"].removeprefix("Value error, ") for e in error.errors()[:3])


def _safe_line(text: object) -> str:
    """제목 · 부제목 · 맨 아래 글을 다듬는다.

    KaTeX 가 모르는 명령이 있으면 $ 를 떼어 글자로 보이게 한다.
    """
    text = str(text or "")
    return text.replace("$", "") if any(map(unknown_commands, math_in(text))) else text


# ── 수식 ──────────────────────────────────────────────────────
def fix_latex(tex: str) -> str:
    """latex 칸의 수식 본문을 다듬는다 (앞뒤 $ 는 떼고, 자주 나오는 오타는 고친다)."""
    tex = re.sub(r"^\s*(\$\$?|\\\[|\\\()|(\$\$?|\\\]|\\\))\s*$", "", tex).strip()
    return fix_aliases(f"$${tex}$$")[2:-2] if tex else ""


def math_in(text: str) -> list[str]:
    """글 안의 $수식$ 본문들을 찾는다."""
    return [html.unescape(re.sub(r"<[^>]*>", "", m)) for m in take_out_math(fix_aliases(text))[1]]


def all_latex(section: Section) -> list[str]:
    """블록에 들어가는 수식 본문들을 모은다."""
    texts = [section.heading, section.text, *(c for row in section.rows for c in row)]
    for i in section.items:
        texts += [i.title, i.text, i.label, *i.points]
    return [f for f in (fix_latex(section.latex), *(fix_latex(i.latex) for i in section.items), *(m for t in texts for m in math_in(t))) if f]
