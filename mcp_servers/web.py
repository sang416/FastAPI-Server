"""
MCP 서버 'web' : 웹 전체 검색  (화면의 '웹 검색' 스위치를 켰을 때만 모델에게 보임)
==============================================================================

도구
  search(query, max_results)   상위 결과의 제목 · 주소 · 요약

- ddgs 로 여러 검색 엔진을 API 키 없이 쓴다. 같은 요청도 가끔 '결과 없음'이 나므로
  config.json 의 tools.web.attempts 에 적힌 (엔진, 지역)을 차례로 바꿔 가며 시도한다.
- 한 답변에서 부를 수 있는 횟수는 config.json 의 agent.tool_limits 가 정한다.
"""

import time

from mcp.server.mcpserver import MCPServer

from config import CONFIG
from mcp_servers.common import ToolError, quiet_loggers

WEB = CONFIG.tools.web
quiet_loggers("primp", "ddgs")

mcp = MCPServer("web")


def _search_with_retry(query: str, n: int) -> tuple[list[dict], int]:
    """(엔진, 지역)을 차례로 시도해 처음으로 결과가 나온 목록을 돌려준다.
    돌려주는 값: (결과 목록, 시도 횟수).  time_budget 안에 못 받으면 빈 목록."""
    from ddgs import DDGS                    # pip install "ddgs>=9.16"

    started = time.monotonic()
    tried = 0
    for backend, region in WEB.attempts:
        if time.monotonic() - started > WEB.time_budget:
            break
        tried += 1
        try:
            kwargs = {"region": region} if region else {}
            results = DDGS(timeout=WEB.request_timeout).text(query, max_results=n, backend=backend, **kwargs)
        except Exception:                    # 'No results found' 등 → 다음 조합으로
            results = []
        if results:
            return results, tried
        time.sleep(WEB.retry_pause)
    return [], tried


def _format_results(query: str, results: list[dict]) -> str:
    """모델이 출처 번호([1], [2] …)로 인용하기 쉬운 글로 만든다."""
    lines = [f"웹 검색 '{query}' 상위 {len(results)}개 결과 "
             "(답변에 [번호] 로 출처를 표시하고, 출처 목록에는 각 결과의 '주소'를 전체 URL 그대로 링크로 넣으세요)"]
    for i, r in enumerate(results, 1):
        lines.append(
            f"\n[{i}] {r.get('title', '').strip()}"
            f"\n주소: {r.get('href', '')}"
            f"\n{r.get('body', '').strip()}"
        )
    return "\n".join(lines)


@mcp.tool()
def search(query: str, max_results: int = 10) -> str:
    """웹 전체를 검색해 상위 결과의 제목 · 주소 · 요약을 돌려준다.
    대화 · 첨부 문서 · 이전 대화 기록에 근거가 없거나 최신 정보가 필요할 때 사용한다.
    query 는 핵심 단어 위주로 짧게 쓴다 (예: '2026 노벨 물리학상 수상자')."""
    n = max(1, min(int(max_results), WEB.max_results))
    results, tried = _search_with_retry(query, n)
    if not results:
        raise ToolError(f"'{query}' 웹 검색 결과를 받지 못했습니다 ({tried}번 시도). "
                        "검색어를 더 짧게 바꾸거나 영어로 다시 검색해 보세요.")
    return _format_results(query, results[:n])


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
