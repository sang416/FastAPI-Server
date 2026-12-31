import asyncio
import time
import unittest
from unittest.mock import patch

from chatbot import room as module
from chatbot.room import Room, parse, settings

DEVICE = {"dev_id": "id", "address": "192.0.2.1", "local_key": "k", "version": 3.5}
ENV = {"TUYA_DEVICE_ID": "id", "TUYA_ADDRESS": "192.0.2.1", "TUYA_LOCAL_KEY": "k"}


class RoomTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for p in (patch.object(module, "settings", lambda: DEVICE), patch.object(module, "log")):
            self.addCleanup(p.stop)
            self.log = p.start()

    def test_parse(self):
        self.assertEqual(parse({"dps": {"7": 212, "8": 43}}), (21.2, 43))
        self.assertEqual(parse({"dps": {"7": 0, "8": 0}}), (0, 0))           # 0 은 '모름'이 아니다
        self.assertEqual(parse({"dps": {"7": -35}}), (-3.5, None))
        for bad in (None, {}, {"Error": "x", "Err": "905", "Payload": None}, {"dps": None}, {"dps": {"7": "a", "8": True}}):
            self.assertEqual(parse(bad), (None, None))

    async def test_values_are_shared_for_a_moment(self):
        calls = []

        def sensor(_device):
            time.sleep(0.05)
            calls.append(1)
            return {"dps": {"7": 212, "8": 43}}

        r = Room()
        with patch.object(module, "read_sensor", sensor):
            answers = await asyncio.gather(*(r.read() for _ in range(5)))
            self.assertEqual(answers, [{"available": True, "temp": 21.2, "humidity": 43}] * 5)
            self.assertEqual(len(calls), 1)
            r.read_at -= module.CACHE_SEC
            await r.read()
            self.assertEqual(len(calls), 2)

    async def test_failure_clears_the_old_value_and_recovers(self):
        r, good = Room(), {"dps": {"7": 212, "8": 43}}
        for answer, temp in ((good, 21.2), ({"Error": "Network Error"}, None), (OSError("k"), None), (good, 21.2)):
            r.read_at = float("-inf")
            with patch.object(module, "read_sensor", side_effect=[answer]):
                self.assertEqual((await r.read())["temp"], temp)
        self.assertEqual(self.log.call_count, 1)                             # 이어지는 실패는 한 번만 남긴다

    async def test_no_settings(self):
        with patch.object(module, "settings", lambda: None), patch.object(module, "read_sensor") as sensor:
            self.assertFalse((await Room().read())["available"])
        sensor.assert_not_called()


class SettingsTest(unittest.TestCase):
    def test_settings(self):
        with patch.object(module, "read_env", lambda key: ENV.get(key, "")):
            self.assertEqual(settings(), DEVICE)
        for missing in ENV:
            with patch.object(module, "read_env", lambda key, m=missing: "" if key == m else ENV.get(key, "")):
                self.assertIsNone(settings())
