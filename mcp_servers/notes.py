"""
MCP 서버 'notes' : 현재 시각 · 학습 노트 (notes/ 폴더)
=====================================================

도구
  now()                     현재 한국 시각
  list_notes()              notes/ 폴더의 파일 목록
  read_note(name)           notes/ 안의 파일 하나 읽기
  save_note(name, content)  notes/ 에 저장 (같은 이름이면 덮어씀)

사용자마다 폴더가 따로 있다 (config.py 의 user_folder). 아래 도구의 ctx 는 모델에게 보이지 않는다.
안전장치 : 그 폴더 바로 아래, config.json 의 tools.notes.ext 확장자만 읽고 쓴다.
"""

from datetime import datetime

from mcp.server.mcpserver import Context, MCPServer

from config import CONFIG, user_folder
from mcp_servers.common import KST, ToolError, caller_id, list_files, safe_path

NOTES = CONFIG.tools.notes

mcp = MCPServer("notes")


@mcp.tool()
def now() -> str:
    """현재 한국 시각(KST)을 'YYYY-MM-DD HH:MM (요일)' 형식으로 돌려준다."""
    t = datetime.now(KST)
    return t.strftime("%Y-%m-%d %H:%M ") + "월화수목금토일"[t.weekday()] + "요일"


@mcp.tool()
def list_notes(ctx: Context) -> str:
    """notes 폴더에 저장된 학습 노트 파일 이름과 크기(바이트)를 나열한다."""
    return list_files(user_folder(NOTES.path, caller_id(ctx))) or "저장된 노트가 없습니다."


@mcp.tool()
def read_note(name: str, ctx: Context) -> str:
    """notes 폴더 안의 파일 하나를 읽어 내용을 돌려준다. name 예: 'rag-basics.md'"""
    p = safe_path(name, user_folder(NOTES.path, caller_id(ctx)), NOTES.ext)
    if not p.exists():
        raise ToolError(f"'{name}' 파일이 없습니다.")
    return p.read_text(encoding="utf-8")


@mcp.tool()
def save_note(name: str, content: str, ctx: Context) -> str:
    """학습 노트를 notes 폴더에 저장한다(같은 이름이면 덮어씀).
    name 은 'vector-db-intro.md' 처럼 .md / .html / .txt 확장자를 붙인다."""
    p = safe_path(name, user_folder(NOTES.path, caller_id(ctx)), NOTES.ext)
    p.write_text(content, encoding="utf-8")
    return f"저장 완료: {NOTES.dir}/{p.name} ({len(content.encode('utf-8'))} bytes)"


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
