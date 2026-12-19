"""chatbot/jobs.py : 연결이 끊겨도 답변을 계속 만들고, 이어 받을 수 있는지."""

import asyncio
import unittest

from chatbot.jobs import MAX_RUNNING, Jobs


class JobsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.jobs = Jobs()
        self.gate = asyncio.Event()      # 켜기 전까지 답변이 끝나지 않는다
        self.made = 0

    async def answer(self):
        self.made += 1
        yield "1"
        await self.gate.wait()
        yield "2"
        yield "3"

    async def test_keeps_going_after_reader_leaves_and_resumes(self):
        job = self.jobs.start("u", "r", self.answer)
        reader = job.follow()
        self.assertEqual(await anext(reader), "1")
        await reader.aclose()                                    # 화면을 떠남
        self.gate.set()
        await job.task
        self.assertEqual([e async for e in job.follow(after=1)], ["2", "3"])

    async def test_waiting_reader_gets_later_events(self):
        job = self.jobs.start("u", "r", self.answer)
        reading = asyncio.create_task(self.collect(job))
        await asyncio.sleep(0.01)
        self.gate.set()
        self.assertEqual(await reading, ["1", "2", "3"])

    async def collect(self, job):
        return [e async for e in job.follow()]

    async def test_same_request_is_not_answered_twice(self):
        self.assertIs(self.jobs.start("u", "r", self.answer), self.jobs.start("u", "r", self.answer))
        self.gate.set()
        await self.jobs.get("u", "r").task
        self.assertEqual(self.made, 1)

    async def test_other_user_cannot_reach_it(self):
        job = self.jobs.start("u", "r", self.answer)
        self.assertIsNone(self.jobs.get("other", "r"))
        self.jobs.cancel("other", "r")
        self.gate.set()
        await job.task

    async def test_cancel_ends_the_readers(self):
        job = self.jobs.start("u", "r", self.answer)
        await asyncio.sleep(0.01)
        self.jobs.cancel("u", "r")
        self.assertEqual(await asyncio.wait_for(self.collect(job), 1), ["1"])

    async def test_running_answers_are_limited_per_user(self):
        for i in range(MAX_RUNNING):
            self.assertIsNotNone(self.jobs.start("u", str(i), self.answer))
        self.assertIsNone(self.jobs.start("u", "more", self.answer))
        self.assertIsNotNone(self.jobs.start("other", "r", self.answer))
        await self.jobs.shutdown(0)

    async def test_shutdown_waits_then_cancels(self):
        job = self.jobs.start("u", "r", self.answer)
        await self.jobs.shutdown(0.05)
        self.assertTrue(job.task.cancelled())


if __name__ == "__main__":
    unittest.main()
