import asyncio
import sys
import time
import unittest
from unittest.mock import patch

from chatbot import thermal as module
from chatbot.thermal import Thermal, parse

FAKE = """import json, time
for cpu in (40, 70, 50):
    print(json.dumps({"temp": {"cpu_temp_avg": cpu, "gpu_temp_avg": cpu + 1}, "fans": [{"rpm": 1000 + cpu}], "dc_in_power": cpu / 10,
                      "memory": {"ram_total": 48 * 1024**3, "ram_usage": 40 * 1024**3}, "uptime": 216000}), flush=True)
time.sleep(60)"""


class ThermalTest(unittest.IsolatedAsyncioTestCase):
    def test_parse(self):
        self.assertEqual(parse({"temp": {"cpu_temp_avg": 40.5, "gpu_temp_avg": 0}, "fans": [{"rpm": 900}, {"rpm": 1200}]}),
                         (40.5, None, 1200, None, None, None, None))
        self.assertEqual(parse({"fans": None}), (None,) * 7)
        self.assertEqual(parse({"dc_in_power": 7.1, "sys_power": 6.2, "all_power": 0.4})[3], 7.1)
        self.assertEqual(parse({"dc_in_power": 0.0, "sys_power": 6.2})[3], 6.2)    # 배터리로 쓰는 맥
        self.assertEqual(parse({"fans": [{"rpm": 0}]})[2], 0)               # 팬이 멈춘 것은 0 이지 '모름'이 아니다
        gb = 1024 ** 3
        self.assertEqual(parse({"memory": {"ram_total": 48 * gb, "ram_usage": 43.5 * gb}})[4:6], (43.5, 48))
        self.assertEqual(parse({"memory": {"ram_total": 48 * gb}})[4:6], (None, 48))
        self.assertEqual([parse({"uptime": sec})[6] for sec in (0, 43200, 864000)], [0, 0.5, 10])   # 막 켠 것은 0 이지 '모름'이 아니다

    def test_old_peak_is_forgotten(self):
        t, now = Thermal(), time.monotonic()
        t.retry_at = now + 60                                               # macmon 을 켜지 않는다
        t.samples.extend([(now - 20, 90, 90, 1, 40, 9, 48, 8.1), (now - 3, 60, 50, 2, 30, 8, 48, 8.2), (now, 55, 45, 3, 7.1, 4.5, 48, 8.3)])
        self.assertEqual(t.read(), {"available": True, "cpu_max": 60, "gpu_max": 50, "fan_rpm": 3, "power_w": 7.1,
                                    "mem_used_gb": 4.5, "mem_total_gb": 48, "uptime_days": 8.3})

    async def test_one_process_and_stop(self):
        t = Thermal()
        with patch.object(module, "COMMAND", [sys.executable, "-c", FAKE]):
            t.read()
            task = t.task
            for _ in range(100):
                await asyncio.sleep(0.05)
                if len(t.samples) == 3:
                    break
                t.read()
            self.assertIs(t.task, task)
            self.assertEqual(t.read(), {"available": True, "cpu_max": 70, "gpu_max": 71, "fan_rpm": 1050, "power_w": 5.0,
                                        "mem_used_gb": 40, "mem_total_gb": 48, "uptime_days": 2.5})
            await t.stop()
        self.assertIsNone(t.task)

    async def test_missing_macmon(self):
        t = Thermal()
        with patch.object(module, "COMMAND", ["no-such-macmon"]), patch.object(module, "log"):
            t.read()
            await t.task
        self.assertFalse(t.read()["available"])
        self.assertIsNone(t.task)                                           # 다시 켜 보지 않는다
