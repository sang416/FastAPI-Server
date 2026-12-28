"""pptx · xlsx → 글 + 그림 (mcp_servers/docs.py 가 쓴다).

  글 · 표        글로. 표는 '| a | b |' 줄
  차트           파일에 저장된 수치를 표로 (그림으로 그리지 않으므로 숫자가 정확하다)
  SmartArt       안에 적힌 글
  그림           글에는 '[그림 N]' 자리표시를 남기고, 원본 바이트는 pictures[N-1] 에 담는다

PowerPoint 의 도형 · 선으로 직접 그린 도식은 글만 읽는다 (모양과 연결 관계는 화면에 그려야 알 수 있다).
python-pptx · openpyxl · Pillow 는 함수 안에서 import 한다 (없어도 서버는 켜지고, 그 형식만 오류).
"""

import hashlib
import io
import posixpath
import zipfile
from collections.abc import Callable, Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from lxml import etree

MAX_UNZIPPED = 300 * 1024 * 1024    # 압축을 풀었을 때의 크기 한도 (작게 압축한 거대 파일 방지)
MAX_ROWS = 2000                     # 시트 하나에서 읽는 행 수
MAX_COLS = 100                      # 행 하나에서 읽는 열 수
MAX_POINTS = 200                    # 차트 하나에서 보여 줄 항목 수
MIN_PICTURE = 48                    # 가로 · 세로가 모두 이보다 작으면 아이콘으로 보고 뺀다
MAX_SIDE = 1280                     # 모델에 넘길 그림의 긴 변 (화면 첨부는 더 크다 : attachments.js)

NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "cx": "http://schemas.microsoft.com/office/drawing/2014/chartex",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
}
R_ID, R_EMBED = f"{{{NS['r']}}}id", f"{{{NS['r']}}}embed"
BLIP, CHART, CHARTEX = f"{{{NS['a']}}}blip", f"{{{NS['c']}}}chart", f"{{{NS['cx']}}}chart"


def parse_xml(data: bytes) -> etree._Element:
    """XML 을 읽는다. 외부 파일을 끌어오는 XML 선언은 따르지 않는다."""
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))


def check_size(p: Path) -> None:
    with zipfile.ZipFile(p) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
            raise ValueError(f"압축을 풀면 {MAX_UNZIPPED // 1024 // 1024}MB 를 넘는 파일은 읽지 않습니다.")


def cell_text(value: object) -> str:
    """표 한 칸에 넣을 글을 만든다. 줄바꿈과 '|' 는 표를 깨므로 바꾼다."""
    if value is None:
        return ""
    if isinstance(value, float):
        value = f"{value:.10g}"
    elif isinstance(value, datetime):
        value = value.date().isoformat() if value.time().isoformat() == "00:00:00" else value.isoformat(" ")
    elif isinstance(value, date):
        value = value.isoformat()
    return str(value).strip().replace("\r", "").replace("\n", " ").replace("\v", " ").replace("|", "\\|")


def table_line(cells: Iterable[object]) -> str:
    return "| " + " | ".join(cell_text(c) for c in cells) + " |"


# ──────────────────────────────────────────────────────────────
# 그림
# ──────────────────────────────────────────────────────────────
class Pictures:
    """문서에 나온 그림을 번호순으로 모은다.

    같은 그림(쪽마다 반복되는 로고 등)은 한 번만 담는다.
    """

    def __init__(self) -> None:
        self.blobs: list[bytes] = []
        self.seen: dict[str, int] = {}

    def add(self, blob: bytes) -> str:
        """그림을 담는다.

        Args:
            blob: 그림 파일 내용.

        Returns:
            글에 남길 자리표시. 아이콘처럼 작은 그림이면 빈 문자열.
        """
        from PIL import Image               # pip install Pillow

        digest = hashlib.sha256(blob).hexdigest()
        if digest in self.seen:
            return f"(그림 {self.seen[digest]}번과 같은 그림)"
        try:
            with Image.open(io.BytesIO(blob)) as img:      # 머리 부분만 읽는다
                if max(img.size) < MIN_PICTURE:
                    return ""
                if img.format in ("WMF", "EMF"):
                    return "(읽을 수 없는 형식의 그림: WMF/EMF)"
        except Exception:
            return "(읽을 수 없는 형식의 그림)"
        self.blobs.append(blob)
        self.seen[digest] = len(self.blobs)
        return f"[그림 {len(self.blobs)}]"


def to_model_image(blob: bytes) -> tuple[bytes, str]:
    """그림을 모델에 넘길 모양으로 바꾼다 : 긴 변 MAX_SIDE 이하, 투명 배경은 흰색.

    Args:
        blob: 그림 파일 내용.

    Returns:
        (바이트, 'png' 또는 'jpeg').
    """
    from PIL import Image

    with Image.open(io.BytesIO(blob)) as img:
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        rgba = img.convert("RGBA")
    flat = Image.new("RGB", rgba.size, "white")
    flat.paste(rgba, mask=rgba.getchannel("A"))
    buf = io.BytesIO()
    flat.save(buf, format="PNG")
    if buf.tell() <= 1024 * 1024:
        return buf.getvalue(), "png"
    buf = io.BytesIO()
    flat.save(buf, format="JPEG", quality=90)
    return buf.getvalue(), "jpeg"


# ──────────────────────────────────────────────────────────────
# 차트  (pptx · xlsx 가 같은 XML 모양을 쓴다)
# ──────────────────────────────────────────────────────────────
def _points(node: etree._Element | None, lookup: Callable[[str], list] | None) -> list:
    """차트의 항목 이름 또는 값 목록을 읽는다.

    Args:
        node: 차트 XML 의 항목 또는 값 칸.
        lookup: 셀 범위를 받아 시트에서 값을 읽는 함수. 파일에 저장된 사본이 없을 때 쓴다.

    Returns:
        이름 또는 값들.
    """
    if node is None:
        return []
    cached = node.xpath(".//c:lvl[1]/c:pt | .//c:strCache/c:pt | .//c:numCache/c:pt"
                        " | .//c:strLit/c:pt | .//c:numLit/c:pt", namespaces=NS)
    if cached:
        values = {int(pt.get("idx")): pt.findtext("c:v", namespaces=NS) for pt in cached}
        return [values.get(i) for i in range(min(max(values) + 1, MAX_POINTS))]
    ref = node.findtext(".//c:f", namespaces=NS)
    if ref and lookup:
        return lookup(ref)[:MAX_POINTS]
    literal = node.findtext("c:v", namespaces=NS)        # 계열 이름을 직접 적은 경우
    return [literal] if literal else []


def chart_text(xml: bytes, lookup: Callable[[str], list] | None = None) -> str:
    """차트 XML 을 '[차트: 종류, 제목]' 머리말과 '항목 | 계열…' 표로 바꾼다."""
    root = parse_xml(xml)
    title = "".join(root.xpath(".//c:chart/c:title//a:t/text()", namespaces=NS)).strip()
    kinds = [etree.QName(e).localname.removesuffix("Chart")
             for e in root.xpath(".//c:plotArea/*", namespaces=NS) if etree.QName(e).localname.endswith("Chart")]

    names, columns, categories = [], [], []
    for i, ser in enumerate(root.xpath(".//c:plotArea/*/c:ser", namespaces=NS), 1):
        name = _points(ser.find("c:tx", NS), lookup)
        names.append(str(name[0]) if name and name[0] else f"계열 {i}")
        x = ser.find("c:cat", NS)
        y = ser.find("c:val", NS)
        cats = _points(x if x is not None else ser.find("c:xVal", NS), lookup)
        columns.append(_points(y if y is not None else ser.find("c:yVal", NS), lookup))
        categories = categories if len(categories) >= len(cats) else cats

    if not columns:                                      # 새 형식 차트 (폭포 · 트리맵 등)
        title = " ".join(root.xpath(".//cx:title//a:t/text()", namespaces=NS)).strip()
        lines = [f"[차트{': ' + title if title else ''}]"]
        for level in root.xpath(".//cx:chartData/cx:data/*/cx:lvl", namespaces=NS):
            lines.append(table_line(level.xpath("cx:pt/text()", namespaces=NS)[:MAX_POINTS]))
        return "\n".join(lines)

    def pick(values: list, i: int) -> object:
        return values[i] if i < len(values) else None

    rows = max(len(categories), *(len(c) for c in columns))
    lines = [f"[차트: {', '.join(kinds) or '종류 모름'}{', 제목 ' + title if title else ''}]",
             table_line(["항목", *names])]
    lines += [table_line([pick(categories, i) if categories else i + 1, *(pick(c, i) for c in columns)])
              for i in range(rows)]
    return "\n".join(lines)


def smartart_text(xml: bytes) -> str:
    words = [t.strip() for t in parse_xml(xml).xpath(".//a:t/text()", namespaces=NS) if t.strip()]
    return "[도식(SmartArt)] " + " / ".join(words) if words else ""


# ──────────────────────────────────────────────────────────────
# PowerPoint
# ──────────────────────────────────────────────────────────────
def _shape_lines(shapes: Iterable[Any], lines: list[str]) -> None:
    """도형을 위→아래, 왼쪽→오른쪽 순서로 읽는다. 묶음(그룹)은 안으로 들어간다."""
    for shape in sorted(shapes, key=lambda s: (s.top or 0, s.left or 0)):
        if hasattr(shape, "shapes"):
            _shape_lines(shape.shapes, lines)
        elif getattr(shape, "has_table", False):
            lines.append("[표]")
            lines += [table_line(c.text for c in row.cells) for row in shape.table.rows]
        elif getattr(shape, "has_chart", False):
            lines.append(chart_text(shape.chart.part.blob))
        elif shape.has_text_frame and shape.text_frame.text.strip():
            lines.append(shape.text_frame.text.replace("\v", "\n").strip())


def pptx_content(p: Path) -> tuple[str, list[bytes]]:
    """pptx 를 읽는다.

    슬라이드마다 '[슬라이드 N]' 머리말 → 글 · 표 · 차트 → SmartArt → 그림 → 발표자 노트.

    Args:
        p: 파일 경로.

    Returns:
        (글, 그림들).
    """
    from pptx import Presentation               # pip install python-pptx

    check_size(p)
    pictures = Pictures()
    slides = []
    for number, slide in enumerate(Presentation(str(p)).slides, 1):
        lines = [f"[슬라이드 {number}]"]
        _shape_lines(slide.shapes, lines)
        rels = slide.part.rels
        for rel in rels.values():
            if rel.is_external:
                continue
            if rel.reltype.endswith("/chartEx"):
                lines.append(chart_text(rel.target_part.blob))
            elif rel.reltype.endswith("/diagramData"):
                lines.append(smartart_text(rel.target_part.blob))
        # 그림 · 도형 채우기 · 배경에 쓰인 이미지를 XML 에 나온 순서대로
        for blip in slide._element.iter(BLIP):
            rid = blip.get(R_EMBED)
            if rid in rels and not rels[rid].is_external:
                lines.append(pictures.add(rels[rid].target_part.blob))
        if slide.has_notes_slide and (frame := slide.notes_slide.notes_text_frame) and frame.text.strip():
            lines.append("[발표자 노트] " + frame.text.strip())
        slides.append("\n".join(line for line in lines if line))
    return "\n\n".join(slides), pictures.blobs


# ──────────────────────────────────────────────────────────────
# Excel
# ──────────────────────────────────────────────────────────────
def _rels(z: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    """part 가 가리키는 파일들을 찾는다.

    Returns:
        {관계 id: (종류, zip 안의 경로)}.
    """
    folder, name = posixpath.split(part)
    path = posixpath.join(folder, "_rels", name + ".rels")
    if path not in z.namelist():
        return {}
    out = {}
    for rel in parse_xml(z.read(path)):
        if rel.get("TargetMode") == "External":
            continue
        target = rel.get("Target")
        target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
        out[rel.get("Id")] = (rel.get("Type").rsplit("/", 1)[-1], target)
    return out


def _sheet_objects(z: zipfile.ZipFile, sheet_part: str, pictures: Pictures,
                   lookup: Callable[[str], list]) -> list[str]:
    """시트 위에 올려 둔 차트 · 그림을 읽는다 (sheet → drawing → chart · image)."""
    lines = []
    for kind, drawing in _rels(z, sheet_part).values():
        if kind != "drawing" or drawing not in z.namelist():
            continue
        targets = _rels(z, drawing)
        done = set()                              # 호환용 사본(AlternateContent)이 같은 대상을 또 가리킨다
        for element in parse_xml(z.read(drawing)).iter(BLIP, CHART, CHARTEX):
            rid = element.get(R_EMBED) if element.tag == BLIP else element.get(R_ID)
            if rid not in targets or targets[rid][1] not in z.namelist():
                continue
            target = targets[rid][1]
            if element.tag == BLIP:
                lines.append(pictures.add(z.read(target)))
            elif target not in done:
                lines.append(chart_text(z.read(target), lookup))
            done.add(target)
    return lines


def xlsx_content(p: Path) -> tuple[str, list[bytes]]:
    """xlsx 를 읽는다.

    시트마다 '[시트 이름]' 머리말 → 칸의 값(행 번호를 앞에 붙인 표) → 차트 · 그림.
    수식은 저장된 계산 결과를 보여 주고, 결과가 저장돼 있지 않으면 수식을 그대로 보여 준다.

    Args:
        p: 파일 경로.

    Returns:
        (글, 그림들).
    """
    import openpyxl                             # pip install openpyxl
    from openpyxl.utils.cell import range_boundaries

    check_size(p)
    values = openpyxl.load_workbook(p, read_only=True, data_only=True)
    formulas = openpyxl.load_workbook(p, read_only=True, data_only=False)

    def lookup(ref: str) -> list:
        """셀 범위의 값 목록을 읽는다. 예) "'시트 1'!$B$2:$B$5"."""
        name, _, area = ref.rpartition("!")
        name = name.strip("'").replace("''", "'")
        if name not in values.sheetnames:
            return []
        try:
            left, top, right, bottom = range_boundaries(area.replace("$", ""))
        except (ValueError, TypeError):
            return []
        rows = values[name].iter_rows(min_row=top, max_row=min(bottom, top + MAX_POINTS),
                                      min_col=left, max_col=right, values_only=True)
        return [v for row in rows for v in row]

    pictures = Pictures()
    sheets = []
    try:
        with zipfile.ZipFile(p) as z:
            workbook = next(t for k, t in _rels(z, "").values() if k == "officeDocument")
            parts = _rels(z, workbook)
            for sheet in parse_xml(z.read(workbook)).iterfind("main:sheets/main:sheet", NS):
                name = sheet.get("name")
                lines = [f"[시트 {name}]" + (" (숨김)" if sheet.get("state", "visible") != "visible" else "")]
                if name in values.sheetnames and hasattr(values[name], "iter_rows"):    # 차트 전용 시트는 칸이 없다
                    ws = values[name]
                    pairs = zip(ws.iter_rows(max_col=MAX_COLS, values_only=True),
                                formulas[name].iter_rows(max_col=MAX_COLS, values_only=True))
                    for number, (row, raw) in enumerate(pairs, 1):
                        if number > MAX_ROWS:
                            lines.append(f"…({MAX_ROWS}행을 넘는 부분은 생략)")
                            break
                        cells = [v if v is not None else f if isinstance(f, str) else None for v, f in zip(row, raw)]
                        while cells and cells[-1] in (None, ""):
                            cells.pop()
                        if cells:
                            lines.append(table_line([number, *cells]))
                if (rid := sheet.get(R_ID)) in parts:
                    lines += _sheet_objects(z, parts[rid][1], pictures, lookup)
                sheets.append("\n".join(line for line in lines if line))
    finally:
        values.close()
        formulas.close()
    return "\n\n".join(sheets), pictures.blobs
