"""MCP 서버 'notes' : 현재 시각 · 학습 노트 (notes/ 폴더).

도구
  now()                     현재 한국 시각
  list_notes()              notes/ 폴더의 파일 목록
  read_note(name, offset)   notes/ 안의 파일 하나 읽기 (긴 노트는 나눠서)
  save_note(name, content)  notes/ 에 저장 (같은 이름이면 덮어씀)

사용자마다 폴더가 따로 있다 (config.py 의 user_folder). 아래 도구의 ctx 는 모델에게 보이지 않는다.
안전장치 : 그 폴더 바로 아래, config.json 의 tools.notes.ext 확장자만 읽고 쓴다.
긴 노트 : 도구 결과는 agent.max_tool_chars 에서 잘리므로 (chatbot/tool_result.py) 그보다 짧게 나눠 주고 이어 읽을 offset 을 알려 준다.
"""

from datetime import datetime

from mcp.server.mcpserver import Context, MCPServer

from config import CONFIG, user_folder
from mcp_servers.common import KST, ToolError, caller_id, list_files, safe_path

NOTES = CONFIG.tools.notes
CHUNK_CHARS = max(CONFIG.agent.max_tool_chars - 500, 1)      # 한 번에 돌려줄 글자 수 (500 = 앞뒤 안내 글 몫)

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
def read_note(name: str, ctx: Context, offset: int = 0) -> str:
    """notes 폴더 안의 파일 하나를 읽어 내용을 돌려준다.

    긴 노트는 일정 길이씩 나뉘어 나온다. 결과 끝에 '다음 offset' 이 있으면
    같은 name 에 그 offset 을 넣어 다시 호출해 나머지를 읽는다.

    Args:
        name: 파일 이름. 예: 'rag-basics.md'.
        offset: 읽기 시작할 자리.
    """
    p = safe_path(name, user_folder(NOTES.path, caller_id(ctx)), NOTES.ext)
    if not p.exists():
        raise ToolError(f"'{name}' 파일이 없습니다.")
    text = p.read_text(encoding="utf-8")
    if len(text) <= CHUNK_CHARS and offset <= 0:
        return text
    offset = max(0, offset)
    if offset >= len(text):
        raise ToolError(f"offset 이 노트 길이({len(text)}자)를 넘었습니다. 이미 끝까지 읽었습니다.")
    end = min(offset + CHUNK_CHARS, len(text))
    header = f"[{p.name}] 전체 {len(text)}자 중 {offset}~{end}자\n\n"
    if end == len(text):
        return header + text[offset:] + "\n\n(노트 끝)"
    return (header + text[offset:end] + f"\n\n…(계속) 다음 offset={end} 으로 다시 호출하세요. "
            "이 노트를 고쳐 저장하려면 끝까지 읽은 뒤 전체 내용을 저장하세요 (읽지 않은 부분은 지워집니다).")


@mcp.tool()
def save_note(name: str, content: str, ctx: Context) -> str:
    """학습 노트를 notes 폴더에 저장한다(같은 이름이면 덮어씀).

    Args:
        name: 파일 이름. 'vector-db-intro.md' 처럼 .md / .html / .txt 확장자를 붙인다.
        content: 노트의 내용.
    """
    p = safe_path(name, user_folder(NOTES.path, caller_id(ctx)), NOTES.ext)
    p.write_text(content, encoding="utf-8")
    return f"저장 완료: {NOTES.dir}/{p.name} ({len(content.encode('utf-8'))} bytes)"


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
