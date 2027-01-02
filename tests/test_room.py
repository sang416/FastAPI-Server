"""chatbot/room.py · room_worker.py : 가짜 방송으로 온도 · 습도를 읽는다."""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from chatbot import room as module
from chatbot.room import Room
from chatbot.room_worker import parse, parse_battery
from config import RoomConfig

MAC = bytes.fromhex("AABBCCDDEEFF")
SAY = "import json, sys, time; print(json.dumps({'temp': 22.3, 'humidity': 32, 'battery': 100, 'mac': sys.argv[1]}), flush=True); "


class Parse(unittest.TestCase):
    def test_values(self):
        for tail, values in (("4103039620", {"temp": 22.3, "humidity": 32}),        # 실제 센서가 보낸 것
                             ("4103050382", {"temp": -3.5, "humidity": 2}),         # 영하. 습도의 맨 윗자리는 화씨 표시
                             ("4103008000", None)):                                 # 잰 값이 없다
            self.assertEqual(parse(MAC + bytes.fromhex(tail), MAC), values)

    def test_battery(self):
        for data, level in (("69006406961f", 100), ("690094", 20), ("6900", None), ("", None)):     # 첫 번째는 실제 센서가 보낸 것
            self.assertEqual(parse_battery(bytes.fromhex(data)), level)

    def test_other_broadcasts(self):
        for data in (b"", MAC, MAC + b"\x41\x03", bytes(6) + bytes.fromhex("4103039620")):
            self.assertIsNone(parse(data, MAC))


class RoomTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.device, self.logs, self.csv = "AA:BB:CC:DD:EE:FF", [], Path(folder.name) / "logs" / "room.csv"
        for name, value in (("read_env", lambda _: self.device), ("log", lambda text, **_: self.logs.append(text)), ("RETRY_SEC", 0.01),
                            ("LOG_FILE", self.csv), ("ROOM", RoomConfig())):
            patcher = patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def run_with(self, code, until):
        """듣는 프로세스 대신 code 를 돌리고, until 이 참이 될 때까지 기다린다."""
        room = Room()
        self.addAsyncCleanup(room.stop)
        with patch.object(module, "COMMAND", [sys.executable, "-c", code]):
            self.assertEqual(room.read(), {"available": True, "temp": None, "humidity": None, "battery": None})      # 첫 방송 전
            async with asyncio.timeout(10):
                while not until(room):
                    await asyncio.sleep(0.02)
        return room

    async def test_last_value_and_stop(self):
        room = await self.run_with(SAY + "time.sleep(60)", lambda r: r.values["temp"])
        self.assertEqual(room.read(), {"available": True, "temp": 22.3, "humidity": 32, "battery": 100, "mac": "aabbccddeeff"})
        room.heard_at -= module.STALE_SEC + 1
        self.assertIsNone(room.read()["battery"])
        self.assertIsNone(room.read()["temp"])                        # 오래된 값은 보여 주지 않는다
        await room.stop()
        self.assertIsNone(room.task)

    async def test_values_change_every_read_sec(self):
        code = ("import itertools, json, time\n"
                "for n in itertools.count(1): print(json.dumps({'temp': n, 'humidity': 32}), flush=True); time.sleep(0.02)")
        for read_sec, few in ((86400, True), (0.01, False)):
            with self.subTest(read_sec), patch.object(module, "ROOM", RoomConfig.model_construct(read_sec=read_sec)):
                room = await self.run_with(code, lambda r: r.values["temp"])
                first, heard_at = room.values["temp"], room.heard_at
                await asyncio.sleep(0.5)
                self.assertEqual(room.values["temp"] == first, few)
                self.assertGreater(room.heard_at, heard_at)           # 값을 바꾸지 않아도 센서가 살아 있는 것은 안다
                await room.stop()

    async def test_failures_are_retried_and_logged_once(self):
        for code, words in (("print('{\"error\": \"블루투스가 꺼짐\"}')", "블루투스가 꺼짐"), ("import os; os.abort()", "블루투스 권한")):
            with self.subTest(words), patch.object(Room, "listen", autospec=True, side_effect=Room.listen) as listen:
                self.logs.clear()
                room = await self.run_with(code, lambda _: listen.call_count >= 3)
                await room.stop()
                self.assertEqual(len(self.logs), 1)
                self.assertIn(words, self.logs[0])

    async def test_silence_restarts(self):
        with patch.object(module, "STALE_SEC", 0.3):
            await self.run_with("import time; time.sleep(60)", lambda _: self.logs)
        self.assertIn("방송이 없음", self.logs[0])

    def rows(self):
        return self.csv.read_text(encoding="utf-8").splitlines()[1:] if self.csv.exists() else []

    async def test_values_are_recorded(self):
        with patch.object(module, "ROOM", RoomConfig.model_construct(log_sec=0.1)):
            room = await self.run_with(SAY + "time.sleep(60)", lambda _: any("22.3" in row for row in self.rows()))
            room.heard_at -= module.STALE_SEC + 1
            async with asyncio.timeout(5):
                while not self.rows()[-1].endswith(",,,"):            # 값이 없으면 빈칸
                    await asyncio.sleep(0.02)
            await room.stop()
            count = len(self.rows())
            await asyncio.sleep(0.3)
        self.assertEqual(len(self.rows()), count)                     # 멈추면 더 남기지 않는다
        self.assertEqual(self.csv.read_text(encoding="utf-8").splitlines()[0], "\ufeff날짜,시각,방온도(°C),방습도(%),방조도(Lux)")
        for row in self.rows():
            self.assertRegex(row, r"^\d{4}-\d\d-\d\d,\d\d:\d\d:\d\d,(22\.3,32|,),$")

    async def test_record_failure_keeps_listening(self):
        self.csv.parent.write_text("폴더가 아니다")
        with patch.object(module, "ROOM", RoomConfig.model_construct(log_sec=0.05)):
            room = await self.run_with(SAY + "time.sleep(60)", lambda r: self.logs and r.values["temp"])
            await asyncio.sleep(0.2)
        self.assertEqual((len(self.logs), room.read()["temp"]), (1, 22.3))

    async def test_without_device(self):
        for self.device in ("", "AA:BB", "틀린 글"):
            self.assertFalse(Room().read()["available"])
