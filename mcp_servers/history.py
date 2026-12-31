"""MCP 서버 'history' : 이전 대화 검색 (DB 에 연결돼 있으면 늘 켜짐).

도구
  search(query, limit)   PostgreSQL 에 저장된 이전 대화에서 단어가 모두 들어간 메시지 찾기

- 부른 사용자의 대화만 찾는다. '/file' · '/remote' 의 기록은 찾지 않는다 (chatbot/database.py 의 LOCAL_META)
- SELECT 만 한다. 저장은 chatbot/database.py 가 한다 (같은 config.database 설정을 쓴다)
- 도구 호출이 드물어서 연결 풀 없이 호출마다 연결한다
"""

from typing import TYPE_CHECKING

from mcp.server.mcpserver import Context, MCPServer

from config import CONFIG
from mcp_servers.common import KST, ToolError, caller_id, like

if TYPE_CHECKING:
    import asyncpg

HIST = CONFIG.tools.history
DATABASE_URL = CONFIG.database.url

mcp = MCPServer("history")


def _format_row(row: "asyncpg.Record") -> str:
    """DB 메시지 한 줄을 '[날짜 · 대화 제목 · 누가]' 머리말과 내용으로 바꾼다."""
    when = row["created_at"].astimezone(KST).strftime("%Y-%m-%d %H:%M")
    who = "사용자" if row["role"] == "user" else "어시스턴트"
    text = row["content"]
    if len(text) > HIST.msg_chars:
        text = text[:HIST.msg_chars] + "…"
    return f"\n[{when} · 대화 '{row['title']}' · {who}]\n{text}"


@mcp.tool()
async def search(query: str, ctx: Context, limit: int = 10) -> str:
    """PostgreSQL 에 저장된 '이전 대화'에서 query 의 단어가 들어간 메시지를 찾아 돌려준다.

    사용자가 예전에 했던 이야기, 지난번 답변, 저장한 정보 등을 물을 때 사용한다.

    Args:
        query: 찾을 단어. 공백으로 나눈 단어가 모두 들어간 메시지를 찾는다 (예: '프로젝트 마감일').
        limit: 찾을 메시지 수.
    """
    import asyncpg                           # pip install asyncpg

    # ① 단어마다 'content ILIKE %단어%' 조건을 AND 로 잇는다.
    #    단어 값은 $1, $2 … 자리표시자로 넘기므로 ($1 은 사용자 id) SQL 주입이 생기지 않는다.
    #    (SQL 문자열에 직접 들어가는 limit 은 int 로 바꾼 숫자라 안전하다)
    user_id = caller_id(ctx)
    words = query.split()[:HIST.max_words]
    if not words:
        raise ToolError("찾을 단어를 적어 주세요.")
    limit = max(1, min(int(limit), HIST.max_limit))
    where = " AND ".join(f"m.content ILIKE ${i}" for i in range(2, len(words) + 2))
    sql = f"""
        SELECT m.role, m.content, m.created_at, s.title
          FROM chat_messages m
          JOIN chat_sessions s ON s.id = m.session_id
         WHERE s.user_id = $1 AND NOT m.meta ? 'local' AND {where}
         ORDER BY m.created_at DESC, m.id DESC
         LIMIT {limit}"""

    # ② 실행
    try:
        conn = await asyncpg.connect(DATABASE_URL, timeout=5)
    except Exception as e:
        raise ToolError(f"대화 기록 DB 에 연결할 수 없습니다: {e!r}")
    try:
        rows = await conn.fetch(sql, user_id, *map(like, words))
    finally:
        await conn.close()

    # ③ 결과 글
    if not rows:
        return f"이전 대화에서 '{query}' 를 찾지 못했습니다."
    header = f"이전 대화 검색 '{query}' : {len(rows)}건 (최근 순)"
    return "\n".join([header] + [_format_row(r) for r in rows])


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
