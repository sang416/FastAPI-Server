"""MCP 서버 'web' : 웹 전체 검색 (화면의 '웹 검색' 스위치를 켰을 때만 모델에게 보임).

도구
  search(query, max_results)   상위 결과의 제목 · 주소 · 요약 + 앞의 몇 개는 본문에서 검색어와 가까운 부분 (mcp_servers/excerpts.py)
  read_page(url, offset)       페이지 하나의 본문 글 (내부망 주소는 막는다. 읽기는 mcp_servers/webpage.py)

- ddgs 로 여러 검색 엔진을 API 키 없이 쓴다. 같은 요청도 가끔 '결과 없음'이 나므로
  config.json 의 tools.web.attempts 에 적힌 (엔진, 지역)을 차례로 바꿔 가며 시도한다.
- 어떤 엔진(2026-12 의 Brave)은 결과의 진짜 주소를 감추고 '/go/v1/…' 를 준다. 열 수 없어 출처로 쓸 수 없으므로 버리고,
  남은 결과가 적으면 다른 조합으로 조금 더 찾는다.
- 한 답변에서 부를 수 있는 횟수는 config.json 의 agent.tool_limits 가 정한다.
"""

import re
import sys
import time

from mcp.server.mcpserver import MCPServer

from config import CONFIG
from mcp_servers import excerpts, webpage
from mcp_servers.common import ToolError, quiet_loggers

WEB = CONFIG.tools.web
ENOUGH = 5            # 열 수 없는 주소를 버려 결과가 이보다 적으면 다른 엔진으로 더 찾는다
MORE_TRIES = 3        # 그때 더 해 볼 최대 횟수
quiet_loggers("primp", "ddgs", "httpx")

mcp = MCPServer("web")


def _failure(error: Exception) -> str:
    """검색이 실패한 까닭을 한 줄로 적는다.

    주소에는 검색어가 들어 있어 뺀다 (기록에 남지 않게).

    Args:
        error: 검색 라이브러리가 낸 오류.

    Returns:
        실패한 까닭. '결과 없음'이면 빈 글.
    """
    if "No results found" in str(error):
        return ""
    return re.sub(r"https?://\S+", "…", f"{type(error).__name__}: {error}")[:200]


def _search_with_retry(query: str, n: int) -> tuple[list[dict], int, list[str]]:
    """(엔진, 지역)을 차례로 시도해 처음으로 결과가 나온 목록을 돌려준다.

    주소를 열 수 없는 결과는 버린다.

    Args:
        query: 검색어.
        n: 받을 결과 수.

    Returns:
        (결과 목록, 시도 횟수, 오류로 실패한 까닭들). time_budget 안에 못 받으면 빈 목록.
    """
    from ddgs import DDGS                    # pip install "ddgs>=9.16"

    started = time.monotonic()
    tried, failures = 0, []
    kept: dict[str, dict] = {}               # 주소 → 결과 (여러 엔진에서 모을 때 같은 페이지는 한 번만)
    more = MORE_TRIES                        # 결과가 모자랄 때 더 해 볼 횟수
    for backend, region in WEB.attempts:
        if time.monotonic() - started > WEB.time_budget:
            break
        tried += 1
        try:
            kwargs = {"region": region} if region else {}
            results = DDGS(timeout=WEB.request_timeout).text(query, max_results=n, backend=backend, **kwargs)
        except Exception as e:               # 'No results found' 등 → 다음 조합으로
            results = []
            if why := _failure(e):
                failures.append(f"{backend} {why}")
        usable = [r for r in results if (r.get("href") or "").startswith(("http://", "https://"))]
        for r in usable:
            kept.setdefault(r["href"], r)
        # 버린 것이 없으면 결과가 적어도 그것으로 끝낸다 (원래 적은 것이다)
        if len(kept) >= min(n, ENOUGH) or (usable and len(usable) == len(results)):
            break
        if kept:
            more -= 1
            if more < 0:
                break
        time.sleep(WEB.retry_pause)
    if failures:
        print(f"[웹 검색] {tried}번 가운데 {len(failures)}번 오류. 마지막: {failures[-1]}", file=sys.stderr)
    return list(kept.values()), tried, failures


def _format_results(query: str, results: list[dict], bodies: dict[str, str] | None = None) -> str:
    """검색 결과를 모델이 출처 번호([1], [2] …)로 인용하기 쉬운 글로 만든다.

    Args:
        query: 검색어.
        results: 검색 결과들.
        bodies: {주소: 본문에서 고른 글}.

    Returns:
        모델에 넘길 글.
    """
    lines = [f"웹 검색 '{query}' 상위 {len(results)}개 결과 "
             "(이 결과로 쓴 문장 끝에는 아래 번호를 그대로 [번호] 로 다세요)"]
    for i, r in enumerate(results, 1):
        lines.append(
            f"\n[{i}] {r.get('title', '').strip()}"
            f"\n주소: {r.get('href', '')}"
            f"\n{r.get('body', '').strip()}"
            + (f"\n본문 일부: {bodies[r['href']]}" if bodies and r.get("href") in bodies else "")
        )
    return "\n".join(lines)


@mcp.tool()
def search(query: str, max_results: int = 10) -> str:
    """웹 전체를 검색해 상위 결과의 제목 · 주소 · 요약을 돌려준다.

    대화 · 첨부 문서 · 이전 대화 기록에 근거가 없거나 최신 정보가 필요할 때 사용한다.

    Args:
        query: 핵심 단어 위주로 짧게 쓴다 (예: '2026 노벨 물리학상 수상자').
        max_results: 받을 결과 수.
    """
    n = max(1, min(int(max_results), WEB.max_results))
    results, tried, failures = _search_with_retry(query, n)
    if failures and len(failures) == tried:           # 한 번도 제대로 찾아보지 못했다 → 검색어를 바꿔도 소용없다
        raise ToolError(f"검색 서비스에 연결하지 못해 찾아보지 못했습니다 ({tried}번 시도). 검색어 문제가 아닙니다. "
                        "'결과가 없다'고 하지 말고, 지금 웹 검색이 되지 않는다고 사용자에게 알리세요.")
    if not results:
        raise ToolError(f"'{query}' 웹 검색 결과를 받지 못했습니다 ({tried}번 시도). "
                        "검색어를 더 짧게 바꾸거나 영어로 다시 검색해 보세요.")
    results = results[:n]
    # 도구 결과가 max_tool_chars 를 넘으면 문서로 바뀌어 모델이 바로 읽지 못한다 → 남는 만큼만 붙인다
    room = CONFIG.agent.max_tool_chars - len(_format_results(query, results)) - 300
    limit = min(WEB.excerpt_chars, room // max(WEB.excerpt_pages, 1))
    bodies = excerpts.collect([r["href"] for r in results[:WEB.excerpt_pages + 2]], query, WEB.excerpt_pages, limit,
                              WEB.excerpt_seconds) if limit >= excerpts.PIECE else {}
    return _format_results(query, results, bodies)


@mcp.tool()
def read_page(url: str, offset: int = 0) -> str:
    """웹 페이지 하나를 열어 본문 글을 돌려준다.

    사용자가 주소(URL)를 주고 그 내용을 묻거나, 검색 결과의 요약만으로 부족해 본문을 확인할 때 쓴다.
    긴 페이지는 일정 길이씩 나뉜다. 결과 끝에 '다음 offset' 이 있으면 같은 url 에 그 offset 을 넣어 이어 읽는다.

    Args:
        url: 페이지 주소.
        offset: 읽기 시작할 자리.
    """
    final, title, text = webpage.read(url)
    if not text:
        raise ToolError("읽을 수 있는 글이 없습니다 (화면에서 만들어지는 페이지이거나 로그인이 필요할 수 있습니다).")
    offset = max(0, int(offset))
    if offset >= len(text):
        raise ToolError(f"offset 이 글 길이({len(text)}자)를 넘었습니다. 이미 끝까지 읽었습니다.")
    end = min(offset + WEB.page_chars, len(text))
    head = f"[웹 페이지] {title or '(제목 없음)'}\n주소: {final}\n전체 {len(text)}자 중 {offset}~{end}자\n\n"
    return head + text[offset:end] + (f"\n\n…(계속) 다음 offset={end}" if end < len(text) else "\n\n(글 끝)")


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
