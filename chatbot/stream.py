"""화면으로 보내는 NDJSON 스트림 : 한 줄에 JSON 하나. 조용한 동안에는 빈 줄을 보내 연결을 지킨다.

(어떤 이벤트를 보내는지는 agent_main.py 맨 위)
"""

import asyncio
import json
from collections.abc import AsyncIterator

from chatbot.log import log


def to_ndjson(data: dict) -> str:
    """이벤트(dict)를 NDJSON 한 줄로 바꾼다."""
    return json.dumps(data, ensure_ascii=False) + "\n"


HEARTBEAT_SEC = 5   # 이만큼 보낼 것이 없으면 빈 줄을 보낸다


async def with_heartbeat(stream: AsyncIterator[str], interval: float = HEARTBEAT_SEC) -> AsyncIterator[str]:
    r"""stream 이 한동안 아무것도 내지 않으면 빈 줄("\n")을 끼워 보낸다.

    모델이 긴 프롬프트를 읽거나 도구 · 점검이 오래 걸리는 동안 연결이 조용하면
    공유기 포트포워딩 · 모바일망 · 모바일 브라우저가 연결을 끊는다 → 화면에 'network error'.
    화면(readNdjson)은 빈 줄을 건너뛰므로 다른 처리는 필요 없다.
    asyncio.wait 로 기다린다. wait_for 는 시간이 지나면 진행 중인 단계를 취소해 버린다.

    Args:
        stream: 원래 이벤트 줄들.
        interval: 빈 줄을 보낼 때까지 조용한 시간(초).

    Yields:
        stream 의 줄, 또는 빈 줄.
    """
    it = stream.__aiter__()
    pending: asyncio.Task | None = None
    started, sent, finished = asyncio.get_running_loop().time(), 0, False
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(it.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=interval)
            if not done:
                yield "\n"
                continue
            task, pending = pending, None
            try:
                chunk = task.result()
            except StopAsyncIteration:
                finished = True
                return
            sent += len(chunk.encode())
            yield chunk
    finally:
        if not finished:   # 끝까지 보내기 전에 연결이 끊김 → 언제 · 얼마나 보냈는지 남긴다 (원인 찾기용)
            elapsed = asyncio.get_running_loop().time() - started
            log(f"[chat] 연결 끊김: {elapsed:.0f}초 뒤, {sent:,} bytes 보낸 상태 (답변은 계속 만듭니다)", flush=True)
        # 브라우저가 연결을 끊은 경우 : 기다리던 단계를 취소하고 생성기를 닫는다 (stream = 답변 작업을 따라 읽는 쪽)
        if pending is not None and not pending.done():
            pending.cancel()
            try:
                await pending
            except (asyncio.CancelledError, StopAsyncIteration):
                pass
        await stream.aclose()
