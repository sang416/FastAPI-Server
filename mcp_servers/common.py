"""MCP 도구 서버들이 함께 쓰는 도우미."""

import logging
from datetime import timedelta, timezone
from pathlib import Path

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError   # 모델에게 보여 줄 오류 메시지

from config import USER_META_KEY

KST = timezone(timedelta(hours=9))


def caller_id(ctx: Context) -> str:
    """이 도구를 부른 사용자의 id 를 돌려준다.

    chatbot/mcp_hub.py 가 로그인 정보에서 꺼내 실어 보낸다.

    Args:
        ctx: MCP 가 넘겨주는 요청 정보.

    Returns:
        사용자 id.

    Raises:
        ToolError: id 가 없을 때. 다른 사람의 자료를 보여 줄 수 있으므로 멈춘다.
    """
    user_id = (ctx.request_context.meta or {}).get(USER_META_KEY)
    if not user_id:
        raise ToolError("누구의 요청인지 알 수 없어 실행하지 않았습니다.")
    return user_id


def safe_path(name: str, folder: Path, allowed_ext: set[str] | list[str]) -> Path:
    """파일 이름을 folder 바로 아래의 경로로 바꾼다.

    Args:
        name: 모델이 준 파일 이름.
        folder: 파일이 있어야 할 폴더.
        allowed_ext: 받아 주는 확장자들.

    Returns:
        파일의 경로.

    Raises:
        ToolError: 폴더 밖을 가리키거나(../, 하위 폴더, 절대 경로) 확장자가 allowed_ext 에 없을 때.
    """
    p = (folder / name).resolve()
    if p.parent != folder.resolve():
        raise ToolError("폴더 없이 파일 이름만 쓸 수 있습니다.")
    if p.suffix.lower() not in allowed_ext:
        raise ToolError(f"확장자는 {sorted(allowed_ext)} 중 하나여야 합니다.")
    return p


def list_files(folder: Path, newest_first: bool = False) -> str:
    """폴더 안 파일의 '이름 (크기 bytes)' 목록을 만든다. 비어 있으면 빈 문자열."""
    files = [f for f in folder.iterdir() if f.is_file() and not f.name.startswith(".")]
    if newest_first:
        files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    else:
        files.sort()
    return "\n".join(f"{f.name} ({f.stat().st_size} bytes)" for f in files)


def like(word: str) -> str:
    """ILIKE 패턴을 만든다. 낱말 안의 %, _ 는 글자 그대로 찾게 한다."""
    return "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def quiet_loggers(*names: str) -> None:
    """라이브러리가 요청마다 남기는 INFO 로그가 서버 콘솔을 덮지 않게 WARNING 이상만 남긴다."""
    for name in names:
        logging.getLogger(name).setLevel(logging.WARNING)
