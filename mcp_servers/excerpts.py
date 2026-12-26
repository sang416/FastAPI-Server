"""검색 결과의 페이지를 열어, 검색어와 가까운 문단을 골라 온다 (mcp_servers/web.py 의 search 가 쓴다).

검색 엔진이 주는 요약은 200자 안팎이고 중간에 잘린다. 모델은 본문을 읽으라고 해도 잘 읽지 않으므로 앞의 몇 개는 미리 읽어 붙인다.
  · 여러 페이지를 동시에 열고, 정한 시간이 지나면 늦는 페이지는 버린다 (검색이 느려지지 않게)
  · 주소 검사(내부망 막기)는 read_page 와 똑같이 webpage.read 가 한다
  · 읽지 못했거나 검색어와 가까운 문단이 없으면 다음 결과의 것을 쓴다
"""

import re
import time
from concurrent.futures import ThreadPoolExecutor, wait

from mcp_servers import webpage

PIECE = 200           # 글을 나누는 토막의 길이(글자). 이만큼씩 옮겨 가며 견준다
NOTES = {"각주", "주해", "참고 문헌", "참고문헌", "외부 링크", "references", "notes", "external links", "bibliography"}    # 이 제목부터는 본문이 아니다
MIN_SHARE = 0.5       # 검색어의 낱말 가운데 이만큼은 들어 있어야 가까운 글로 본다


def words_of(query: str) -> list[str]:
    """검색어를 낱말들로 나눈다.

    한글은 조사가 붙어도 찾도록 '들어 있는지'로 견주므로 그대로 쓴다.
    """
    return list(dict.fromkeys(w for w in re.findall(r"\w+", query.lower()) if len(w) > 1))


def body_of(text: str) -> str:
    """본문만 남긴다.

    끝에 붙은 참고 문헌은 제목에 검색어가 많아 본문 대신 뽑히기 쉽다.
    """
    lines, passed = text.split("\n"), 0
    for i, line in enumerate(lines):
        if passed > len(text) / 2 and line.strip().lower() in NOTES:      # 앞쪽 절반의 같은 말은 차례일 수 있다
            lines = lines[:i]
            break
        passed += len(line) + 1
    # 위키백과의 주석 번호 [3] 도 지운다 (모델이 우리가 붙인 출처 번호와 헷갈리지 않게)
    return re.sub(r"\[\d+\]", "", "\n".join(line for line in lines if not line.startswith(("↑", "^"))))


def pieces_of(text: str) -> list[str]:
    """줄을 이어 PIECE 글자쯤의 토막으로 나눈다. 아주 긴 줄은 자른다."""
    pieces, current = [], ""
    for line in text.split("\n"):
        for part in (line[i:i + PIECE] for i in range(0, len(line), PIECE)):
            if current and len(current) + len(part) > PIECE:
                pieces.append(current)
                current = ""
            current += (" / " if current else "") + part
    return pieces + [current] if current else pieces


def pick(text: str, query: str, limit: int) -> str:
    """검색어의 낱말이 가장 많이 든, 이어진 부분 하나를 고른다.

    띄엄띄엄 고르면 앞뒤가 끊기고 참고 문헌 같은 곳이 섞여서, 이어진 한 덩어리를 고른다.

    Args:
        text: 페이지의 본문.
        query: 검색어.
        limit: 최대 글자 수.

    Returns:
        고른 글. 가까운 곳이 없으면 빈 글.
    """
    words, pieces = words_of(query), pieces_of(body_of(text))
    # 드문 낱말일수록 무겁게 센다 (어디에나 나오는 낱말만 든 곳이 뽑히지 않게)
    weight = {w: 1 / (1 + sum(w in p.lower() for p in pieces)) for w in words}
    best, best_score = "", 0.0
    for start in range(len(pieces)):
        end, part = start + 1, pieces[start]
        while end < len(pieces) and len(part) + len(pieces[end]) + 3 <= limit:
            part += " / " + pieces[end]
            end += 1
        low = part.lower()
        inside = [w for w in words if w in low]
        score = sum(weight[w] * (1 + min(low.count(w), 3) / 3) for w in inside)
        if score > best_score and len(inside) >= MIN_SHARE * len(words):
            best, best_score = part, score
        if end == len(pieces):
            break                                             # 뒤로 갈수록 이 덩어리의 일부일 뿐이다
    return best


def collect(urls: list[str], query: str, count: int, limit: int, seconds: float) -> dict[str, str]:
    """페이지들을 동시에 열어 검색어와 가까운 글을 모은다.

    Args:
        urls: 열 주소들. 앞의 것부터 쓴다.
        query: 검색어.
        count: 모을 페이지 수.
        limit: 페이지마다 고를 최대 글자 수.
        seconds: 기다리는 시간(초).

    Returns:
        {주소: 고른 글}. 읽지 못한 것은 넣지 않는다.
    """
    if not urls or count < 1:
        return {}
    deadline = time.monotonic() + seconds
    pool = ThreadPoolExecutor(len(urls))
    jobs = {url: pool.submit(lambda u: pick(webpage.read(u)[2], query, limit), url) for url in urls}
    found: dict[str, str] = {}
    for url, job in jobs.items():
        wait([job], timeout=max(0, deadline - time.monotonic()))
        if job.done() and not job.exception() and job.result() and job.result() not in found.values():      # 주소만 다른 같은 페이지는 한 번만
            found[url] = job.result()
            if len(found) == count:
                break
    pool.shutdown(wait=False, cancel_futures=True)      # 늦는 페이지를 기다리지 않는다
    return found
