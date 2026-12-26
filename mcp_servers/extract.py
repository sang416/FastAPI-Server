"""첨부 문서 → (글, 그림 목록). 확장자별로 어떤 함수가 읽는지는 맨 아래 READERS 에 있다.

pptx · xlsx 는 office.py 가 읽는다. 그림이 없는 형식은 빈 목록을 돌려준다.
pypdf · python-docx 는 함수 안에서 import 한다 (없어도 서버는 켜지고, 그 형식만 오류).
"""

import json
from collections.abc import Callable
from pathlib import Path

from mcp_servers.office import pptx_content, xlsx_content


def _pdf_text(p: Path) -> str:
    """페이지마다 '[페이지 N]' 머리말을 붙여 글을 뽑는다. 스캔 PDF 는 글자가 없다."""
    from pypdf import PdfReader        # pip install pypdf

    pages = []
    for i, page in enumerate(PdfReader(p).pages, 1):
        text = (page.extract_text() or "").strip()
        pages.append(f"[페이지 {i}]\n{text or '(글자 없음: 스캔 이미지일 수 있음)'}")
    return "\n\n".join(pages)


def _docx_text(p: Path) -> str:
    """문단은 그대로, 제목 스타일은 마크다운 '#', 표는 '| a | b |' 줄로 바꾼다."""
    import docx                        # pip install python-docx

    d = docx.Document(p)
    parts = []
    for para in d.paragraphs:
        if not para.text.strip():
            continue
        style = (para.style.name or "").lower() if para.style else ""
        if style.startswith("heading"):                 # 'Heading 2' → '## 제목'
            level = int("".join(c for c in style if c.isdigit()) or "1")
            parts.append("#" * min(level, 6) + " " + para.text)
        else:
            parts.append(para.text)
    for ti, table in enumerate(d.tables, 1):
        parts.append(f"\n[표 {ti}]")
        for row in table.rows:
            parts.append("| " + " | ".join(c.text.strip() for c in row.cells) + " |")
    return "\n".join(parts)


def _plain_text(p: Path) -> str:
    """글 파일을 UTF-8 → cp949(윈도우 한글) 순서로 읽어 본다.

    둘 다 아니면 깨진 글자를 � 로 바꿔 읽는다.
    """
    raw = p.read_bytes()
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _json_text(p: Path) -> str:
    """JSON 을 보기 좋게 들여쓰기한다. 깨져 있으면 원문 그대로."""
    text = _plain_text(p)
    try:
        return json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except json.JSONDecodeError:
        return text


def _text_only(reader: Callable[[Path], str]) -> Callable[[Path], tuple[str, list[bytes]]]:
    """글만 읽는 함수를 (글, 그림 없음) 모양으로 맞춘다."""
    return lambda p: (reader(p), [])


# 확장자 → 읽는 함수.  형식을 더하려면 여기와 config.json 의 upload.doc_ext 에 넣는다
READERS = {
    ".pdf": _text_only(_pdf_text), ".docx": _text_only(_docx_text), ".json": _text_only(_json_text),
    ".txt": _text_only(_plain_text), ".md": _text_only(_plain_text),
    ".pptx": pptx_content, ".xlsx": xlsx_content,
}
