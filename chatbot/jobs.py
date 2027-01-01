"""답변 작업 : 답변 만들기를 브라우저 연결과 떼어 놓는다.

휴대폰은 화면을 떠나거나 다른 앱을 띄우면 연결을 끊는다. 연결에 답변 만들기가 묶여 있으면 그때 함께 취소된다.
→ 질문마다 서버 안에서 따로 도는 작업(Job)이 이벤트를 모아 두고, 브라우저는 그것을 '따라 읽는다'.
  끊겼다가 다시 오면 받은 개수(after)를 알려 주고 그 뒤부터 이어 받는다.
작업은 '중지'나 '새 대화'(cancel)를 누르거나, 그 대화를 지우거나, 서버가 꺼질 때만 멈춘다. 끝까지 만든 답은 화면이 없어도 DB 에 저장된다.
작업은 메모리에만 있으므로 서버가 다시 뜨면 사라진다.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable

from chatbot.log import log

KEEP_SEC = 30 * 60      # 끝난 답변을 다시 받아 갈 수 있게 두는 시간
KEEP_MAX = 50           # 끝난 답변을 이보다 많이 두지 않는다 (도구 결과의 이미지가 커서 메모리를 아낀다)
MAX_RUNNING = 3         # 한 사용자가 동시에 만들 수 있는 답변 수


class Job:
    """답변 하나를 만드는 작업과, 지금까지 나온 이벤트(NDJSON 줄)."""

    def __init__(self, source: AsyncIterator[str], session_id: str | None = None) -> None:
        self.session_id = session_id                # 어느 대화의 답변인지
        self.events: list[str] = []
        self.finished_at: float | None = None       # 끝난 시각 (None = 만드는 중)
        self._changed = asyncio.Event()             # 새 이벤트가 생기거나 끝나면 켜진다
        self.task = asyncio.create_task(self._run(source))
        self.task.add_done_callback(self._close)    # 시작하기 전에 취소돼도 불린다

    async def _run(self, source: AsyncIterator[str]) -> None:
        async for line in source:
            self.events.append(line)
            self._wake()

    def _close(self, task: asyncio.Task) -> None:
        if not task.cancelled() and (error := task.exception()):
            log(f"[chat] 답변 작업 오류: {error!r}")
        self.finished_at = time.monotonic()
        self._wake()

    def _wake(self) -> None:
        """기다리는 쪽을 모두 깨우고, 다음 소식을 위한 새 Event 를 둔다."""
        self._changed.set()
        self._changed = asyncio.Event()

    async def follow(self, after: int = 0) -> AsyncIterator[str]:
        """이벤트를 끝날 때까지 따라 읽는다. 읽기를 그만둬도 작업은 계속된다.

        Args:
            after: 건너뛸 이벤트 수 (이미 받은 것).

        Yields:
            이벤트(NDJSON 줄).
        """
        i = max(after, 0)
        while True:
            while i < len(self.events):
                yield self.events[i]
                i += 1
            if self.finished_at is not None:
                return
            await self._changed.wait()


class Jobs:
    def __init__(self) -> None:
        self.jobs: dict[tuple[str, str], Job] = {}   # (사용자 id, 요청 id) → 작업. 남의 작업은 찾을 수 없다

    def get(self, user_id: str, request_id: str) -> Job | None:
        return self.jobs.get((user_id, request_id))

    def start(self, user_id: str, request_id: str, make_source: Callable[[], AsyncIterator[str]],
              session_id: str | None = None) -> Job | None:
        """작업을 시작한다. 같은 요청이 다시 오면 새로 만들지 않고 있던 것을 돌려준다.

        Args:
            user_id: 사용자 id.
            request_id: 질문의 요청 id.
            make_source: 이벤트 줄을 내는 비동기 생성기를 만드는 함수.
            session_id: 어느 대화의 답변인지.

        Returns:
            작업. 이 사용자가 이미 MAX_RUNNING 개를 만드는 중이면 None.
        """
        if job := self.get(user_id, request_id):
            return job
        self._forget_old()
        if sum(1 for (uid, _), job in self.jobs.items() if uid == user_id and job.finished_at is None) >= MAX_RUNNING:
            return None
        job = self.jobs[(user_id, request_id)] = Job(make_source(), session_id)
        return job

    def cancel(self, user_id: str, request_id: str) -> None:
        if job := self.get(user_id, request_id):
            job.task.cancel()

    async def cancel_conversation(self, user_id: str, *session_ids: str) -> None:
        """이 대화들의 답변을 만드는 중이면 멈춘다 (대화를 지우기 전에).

        정말 멈출 때까지 기다린다.
        """
        running = [job.task for (uid, _), job in self.jobs.items()
                   if uid == user_id and job.session_id in session_ids and job.finished_at is None]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    def _forget_old(self) -> None:
        done = sorted((key for key, job in self.jobs.items() if job.finished_at is not None),
                      key=lambda key: self.jobs[key].finished_at)
        now = time.monotonic()
        for n, key in enumerate(done):
            if now - self.jobs[key].finished_at > KEEP_SEC or len(done) - n > KEEP_MAX:
                del self.jobs[key]

    async def shutdown(self, wait_sec: float) -> None:
        """서버가 꺼질 때 만드는 중인 답을 정리한다.

        Args:
            wait_sec: 끝나기를 기다리는 시간(초). 그래도 남으면 취소한다.
        """
        running = [job.task for job in self.jobs.values() if job.finished_at is None]
        if running:
            _, pending = await asyncio.wait(running, timeout=wait_sec)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        self.jobs.clear()


jobs = Jobs()
