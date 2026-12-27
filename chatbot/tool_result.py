"""MCP 도구 결과 → 모델이 받을 수 있는 모양(ToolOutput : 글 · 이미지 · 파일).

MCP 도구 결과는 여러 조각(content block)으로 온다. 조각마다 이렇게 처리한다.
  TextContent                 글 → 그대로
  ImageContent                이미지 → role="tool" 메시지의 images 로 모델에 보여 준다
  EmbeddedResource            결과 안에 담긴 리소스 → 아래 '리소스 내용' 규칙
  ResourceLink                리소스 주소만 온 것 → 그 서버에서 read_resource 로 읽어 와 같은 규칙
                              (download:/// 주소는 읽지 않고 화면의 '내려받기' 버튼으로 만든다)
  AudioContent                모델이 들을 수 없으므로 '오디오가 있었다'는 안내 글만
리소스 내용(TextResourceContents / BlobResourceContents)
  글                          짧으면 그대로, max_tool_chars 보다 길면 문서로 저장 (read_document 로 나눠 읽게)
  이미지(blob)                이미지와 같게
  문서(blob, doc_ext 확장자)  uploads/ 에 저장하고 첨부 목록으로 알린다 → 모델이 read_document 로 읽는다
  그 밖의 blob                종류 · 크기만 안내 글로
"""

import base64
import binascii
import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from mcp import Client
from mcp_types import (
    AudioContent, BlobResourceContents, CallToolResult, ContentBlock, EmbeddedResource, ImageContent,
    ResourceLink, TextContent, TextResourceContents,
)

try:                                            # 선택: Ollama 가 못 읽는 이미지 형식(BMP 등)을 PNG 로 바꿀 때만 쓴다
    from PIL import Image as PILImage
except ImportError:
    PILImage = None

from chatbot.uploads import save_upload
from config import CONFIG, DOWNLOAD_SCHEME

AGENT = CONFIG.agent
UPLOAD = CONFIG.upload

OLLAMA_IMAGE_MIME = {"image/png", "image/jpeg", "image/webp", "image/gif"}   # Ollama 가 읽는 이미지 형식
# 확장자를 MIME 으로 알아내지 못할 때 쓰는 표 (doc_ext 에 있는 것만 쓰인다)
DOC_EXT_BY_MIME = {"application/pdf": ".pdf", "text/plain": ".txt", "text/markdown": ".md",
                   "application/json": ".json",
                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
                   "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
                   "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx"}


@dataclass
class ToolOutput:
    """도구 실행 결과 하나."""
    text: str = ""                                       # 모델에 넘길 글 (role="tool" 메시지의 content)
    error: bool = False
    images: list[tuple[str, str]] = field(default_factory=list)   # (MIME, base64) → 메시지의 images
    files: list[dict] = field(default_factory=list)      # uploads/ 에 저장한 파일 {name, original, size}
    downloads: list[str] = field(default_factory=list)   # 사용자가 내려받을 파일 이름


def resource_name(uri: str, mime: str | None) -> tuple[str, str]:
    """리소스 주소에서 파일 이름을 만든다.

    Args:
        uri: 리소스 주소.
        mime: 내용의 종류. 주소로 확장자를 모르면 이것으로 짐작한다.

    Returns:
        (원래 파일 이름, 확장자).
    """
    name = Path(urlparse(uri).path).name or "resource"
    ext = Path(name).suffix.lower()
    if ext not in UPLOAD.doc_ext:
        ext = DOC_EXT_BY_MIME.get((mime or "").split(";")[0].strip(), "")
        name = Path(name).stem + ext
    return name, ext


def add_image(out: ToolOutput, data_b64: str, mime: str | None, label: str) -> str:
    """이미지를 out.images 에 넣는다.

    Ollama 가 못 읽는 형식(BMP · TIFF 등)은 Pillow 가 있으면 PNG 로 바꾼다.

    Args:
        out: 이미지를 담을 결과.
        data_b64: 이미지 (base64).
        mime: 이미지의 종류.
        label: 안내 글에 쓸 이름.

    Returns:
        모델에 넘길 짧은 안내 글.
    """
    mime = (mime or "").lower()
    if len(out.images) >= AGENT.max_tool_images:
        return f"[{label}: 이미지가 {AGENT.max_tool_images}장을 넘어 생략]"
    try:
        raw = base64.b64decode(data_b64, validate=True)
    except (binascii.Error, ValueError):
        return f"[{label}: 이미지 데이터가 올바른 base64 가 아님]"
    if len(raw) > UPLOAD.max_bytes:
        return f"[{label}: 이미지가 {UPLOAD.max_mb}MB 를 넘어 생략]"
    if mime not in OLLAMA_IMAGE_MIME:
        if PILImage is None:
            return f"[{label}: 모델이 읽을 수 없는 이미지 형식 {mime or '알 수 없음'} (Pillow 를 설치하면 PNG 로 바꿔 넘김)]"
        try:
            buf = io.BytesIO()
            PILImage.open(io.BytesIO(raw)).save(buf, format="PNG")
        except Exception:
            return f"[{label}: 이미지 형식 {mime or '알 수 없음'} 을 읽지 못함]"
        data_b64, mime = base64.b64encode(buf.getvalue()).decode(), "image/png"
    out.images.append((mime, data_b64))
    return f"[{label}: 이미지 {len(out.images)}번째 — 이 메시지에 첨부됨]"


def convert_resource(contents: TextResourceContents | BlobResourceContents, out: ToolOutput, user_id: str) -> str:
    """리소스 내용 하나(글 또는 blob)를 안내 글로 바꾼다.

    Args:
        contents: 리소스 내용.
        out: 이미지 · 파일이면 담을 결과.
        user_id: 파일을 저장할 사용자.

    Returns:
        모델에 넘길 글.
    """
    uri, mime = str(contents.uri), contents.mime_type
    label = f"리소스 {uri}"
    if isinstance(contents, TextResourceContents):
        text = contents.text
        if len(text) <= AGENT.max_tool_chars:
            return f"[{label}" + (f" ({mime})" if mime else "") + f"]\n{text}"
        # 길면 문서로 저장 → 모델이 read_document 로 offset 을 옮겨 가며 끝까지 읽을 수 있다
        original, ext = resource_name(uri, mime)
        ext = ext if ext in (".md", ".json", ".txt") else ".txt"
        out.files.append(save_upload(user_id, text.encode("utf-8"), Path(original).stem + ext, ext))
        return f"[{label}: 글이 {len(text):,}자로 길어 파일로 저장함 — 아래 첨부 목록 참고]"

    if isinstance(contents, BlobResourceContents):
        if (mime or "").startswith("image/"):
            return add_image(out, contents.blob, mime, label)
        try:
            data = base64.b64decode(contents.blob, validate=True)
        except (binascii.Error, ValueError):
            return f"[{label}: 데이터가 올바른 base64 가 아님]"
        original, ext = resource_name(uri, mime)
        if ext in UPLOAD.doc_ext and len(data) <= UPLOAD.max_bytes:
            out.files.append(save_upload(user_id, data, original, ext))
            return f"[{label}: 파일 {original} ({len(data):,}바이트) 을 저장함 — 아래 첨부 목록 참고]"
        return f"[{label}: 읽을 수 없는 파일 ({mime or '종류 모름'}, {len(data):,}바이트)]"

    return f"[{label}: 알 수 없는 리소스 형식]"


async def convert_block(client: Client, block: ContentBlock, out: ToolOutput, user_id: str) -> str:
    """도구 결과 조각 하나를 안내 글로 바꾼다 (위 표 참고).

    Args:
        client: 리소스 링크를 읽어 올 MCP 클라이언트.
        block: 결과 조각.
        out: 이미지 · 파일이면 담을 결과.
        user_id: 파일을 저장할 사용자.

    Returns:
        모델에 넘길 글.
    """
    if isinstance(block, TextContent):
        return block.text
    if isinstance(block, ImageContent):
        return add_image(out, block.data, block.mime_type, "이미지")
    if isinstance(block, EmbeddedResource):
        return convert_resource(block.resource, out, user_id)
    if isinstance(block, ResourceLink):
        if str(block.uri).startswith(DOWNLOAD_SCHEME):
            out.downloads.append(block.name)
            return ""
        title = block.title or block.name
        try:
            read = await client.read_resource(str(block.uri))
        except Exception as e:
            return f"[리소스 링크 {title} ({block.uri}): 읽지 못함 — {e!r}]"
        parts = [convert_resource(c, out, user_id) for c in read.contents]
        head = f"[리소스 링크 {title}" + (f": {block.description}" if block.description else "") + "]"
        return "\n".join([head, *parts])
    if isinstance(block, AudioContent):
        return f"[오디오 ({block.mime_type}): 이 모델은 소리를 들을 수 없어 생략]"
    return f"[알 수 없는 결과 조각: {type(block).__name__}]"


async def convert_result(client: Client, result: CallToolResult, user_id: str) -> ToolOutput:
    """도구 결과 전체를 ToolOutput 으로 바꾼다.

    Args:
        client: 리소스 링크를 읽어 올 MCP 클라이언트.
        result: MCP 도구 결과.
        user_id: 파일을 저장할 사용자.

    Returns:
        모델이 받을 수 있는 모양의 결과.
    """
    out = ToolOutput(error=bool(result.is_error))
    parts: list[str] = []
    for block in result.content:
        parts.append(await convert_block(client, block, out, user_id))
    text = "\n".join(p for p in parts if p)
    if not text and result.structured_content is not None:
        text = json.dumps(result.structured_content, ensure_ascii=False)
    if len(text) > AGENT.max_tool_chars:
        text = text[:AGENT.max_tool_chars] + f"\n…(이하 {len(text) - AGENT.max_tool_chars}자 생략)"
    if out.files:                              # 저장한 파일은 사용자 첨부와 같은 목록 모양으로 알려 준다 (글을 자른 뒤에 붙여야 이름이 남는다)
        text += ("\n\n" if text else "") + UPLOAD.attach_mark + "\n" + "\n".join(
            f"- {f['name']}  (원래 이름: {f['original']})" for f in out.files)
    if not text:
        text = f"(이미지 {len(out.images)}장)" if out.images else "(결과 없음)"
    out.text = text
    return out
