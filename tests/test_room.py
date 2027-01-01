import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from chatbot import room as module
from chatbot.room import Room, read_sensor, settings
from config import RoomConfig

DEVICE = {"dev_id": "id", "address": "192.0.2.1", "local_key": "k", "version": 3.5}
ENV = {"TUYA_DEVICE_ID": "id", "TUYA_ADDRESS": "192.0.2.1", "TUYA_LOCAL_KEY": "k"}
GOOD = {"dps": {"1": "none", "7": 212, "8": 43, "11": 1113}}
VALUES = {"available": True, "temp": 21.2, "humidity": 43, "lux": 1113}
NOTHING = {"available": True, "temp": None, "humidity": None, "lux": None}
ERROR = {"Error": "Network Error", "Err": "905", "Payload": None}


def push(**dps):
    return {"protocol": 4, "t": 1, "dps": {k.strip("_"): v for k, v in dps.items()}}


class RoomTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "logs" / "alert.log"
        self.csv = self.file.with_name("room.csv")
        self.link = MagicMock()
        self.link.status.return_value = GOOD
        for name, value in (("settings", lambda: DEVICE), ("ALERT_LOG", self.file), ("VALUES_LOG", self.csv), ("ROOM", RoomConfig()), ("INTERVAL_SEC", 0.01), ("RETRY_SEC", 0.02), ("log", MagicMock()),
                            ("connect", MagicMock(return_value=self.link))):
            p = patch.object(module, name, value)
            self.addCleanup(p.stop)
            setattr(self, name, p.start())
        self.room = Room()
        self.addAsyncCleanup(self.room.stop)

    async def until(self, check):
        for _ in range(200):
            if check():
                return
            await asyncio.sleep(0.01)
        self.fail("기다려도 바뀌지 않음")

    def test_pushes_come_before_the_answer(self):
        self.link.status.return_value = push(_1="pir")
        self.link.receive.side_effect = [push(_11=5), GOOD]
        self.assertEqual(read_sensor(self.link), ([{"1": "pir"}, {"11": 5}], GOOD))
        self.link.receive.side_effect = [None]                               # 알림 뒤에 응답이 오지 않았다
        self.assertEqual(read_sensor(self.link), ([{"1": "pir"}], {}))

    async def test_many_viewers_share_one_connection(self):
        answers = await asyncio.gather(*(self.room.read() for _ in range(5)))
        self.assertEqual(answers, [VALUES] * 5)
        await self.until(lambda: self.link.status.call_count > 3)
        self.connect.assert_called_once()

    async def test_only_new_motion_is_an_alert(self):
        r = self.room
        r.take([], {"dps": {"1": "pir"}})                                    # 처음부터 감지 중 : 언제 왔는지 모른다
        self.assertIsNone(r.alert_at)
        for pushes, answer, alert in (([], GOOD, False), ([{"1": "pir"}], {"dps": {"1": "pir"}}, True),
                                      ([], {"dps": {"1": "pir"}}, False),    # 아직 있는 것
                                      ([{"1": "none"}], GOOD, False), ([{"11": 5}], GOOD, False),
                                      ([], {"dps": {"1": "pir"}}, True),     # 알림은 놓쳤지만 바뀌었다
                                      ([{"1": "none"}, {"1": "pir"}, {"1": "none"}], ERROR, True)):   # 짧게 지나감 + 끊김
            r.alert_at = None
            r.take(pushes, answer)
            self.assertEqual(r.alert_at is not None, alert, (pushes, answer))
        lines = self.file.read_text(encoding="utf-8").splitlines()           # 경보마다 한 줄
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertRegex(line, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \| 접근 경보$")

    def test_alert_even_if_it_cannot_be_recorded(self):
        self.file.mkdir(parents=True)                                        # 파일 자리에 폴더가 있다
        self.room.take([{"1": "pir"}], GOOD)
        self.assertIsNotNone(self.room.alert_at)
        self.log.assert_called_once()

    async def test_failure_hides_values_and_reconnects(self):
        self.assertEqual(await self.room.read(), VALUES)
        self.link.status.return_value = ERROR
        await self.until(lambda: self.connect.call_count > 3)                # 실패할 때마다 새로 잇는다
        self.assertEqual(await self.room.read(), VALUES)                     # 잠깐 끊긴 것은 보이지 않는다
        self.room.answered_at -= module.STALE_SEC
        self.assertEqual(await self.room.read(), NOTHING)
        self.link.status.side_effect = OSError("k")
        await asyncio.sleep(0.05)
        self.assertEqual(self.log.call_count, 1)                             # 이어지는 실패는 한 번만 남긴다
        self.link.status.side_effect, self.link.status.return_value = None, GOOD
        await self.until(lambda: not self.room.failed)
        self.assertEqual(await self.room.read(), VALUES)

    async def test_records_even_if_nobody_is_watching(self):
        self.assertTrue(self.room.start())
        await self.until(lambda: self.link.status.call_count > 3)
        self.assertFalse(self.file.exists())
        self.link.receive.return_value = GOOD
        self.link.status.side_effect = [push(_1="pir"), GOOD, push(_1="none"), push(_1="pir")] + [GOOD] * 500
        await self.until(lambda: self.file.exists() and len(self.file.read_text(encoding="utf-8").splitlines()) == 2)
        self.connect.assert_called_once()
        self.assertLess(self.room.read_alert()["ago"], 5)
        await self.room.stop()
        self.link.close.assert_called_once()
        self.assertIsNone(self.room.task)

    async def test_survives_settings_that_vanish_for_a_moment(self):
        await self.room.read()
        self.link.status.return_value = ERROR
        self.connect.side_effect = TypeError                                 # .env 를 저장하는 순간 등
        await self.until(lambda: self.room.failed)
        self.link.status.return_value, self.connect.side_effect = GOOD, None
        await self.until(lambda: not self.room.failed)
        self.assertEqual(self.room.read_alert(), {"available": True, "at": None, "ago": None})

    def test_values_are_saved_once_a_minute(self):
        r, minute = self.room, 1_800_000_000 // 60 * 60
        r.take([], GOOD)
        with patch.object(module.time, "time") as now:
            for sec in (0, 1, 59, 60.4, 61, 125):
                now.return_value = minute + sec
                if sec == 125:
                    r.answered_at -= module.STALE_SEC                            # 센서가 끊겼다
                r.save_values()
        header, *rows = self.csv.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(header, "날짜,시각,방온도(°C),방습도(%),방조도(Lux)")
        self.assertEqual([row.split(",", 2)[2] for row in rows], ["21.2,43,1113", "21.2,43,1113", ",,"])
        for row, sec in zip(rows, ("00", "00", "05")):
            self.assertRegex(row, rf"^\d{{4}}-\d\d-\d\d,\d\d:\d\d:{sec},")

    def test_periods_come_from_the_config(self):
        r, start = self.room, 1_800_000_000 // 60 * 60
        module.ROOM = RoomConfig(read_sec=30, log_sec=10, alert_log=False)    # setUp 의 patch 가 되돌린다
        with patch.object(module.time, "time") as now:
            for sec in range(0, 61):
                now.return_value = start + sec
                r.take([{"1": "pir"}] if sec == 7 else [], {"dps": {"1": "none", "7": sec * 10}})
                r.save_values()
        temps = [row.split(",")[2] for row in self.csv.read_text(encoding="utf-8").splitlines()[1:]]
        self.assertEqual(temps, ["0.0", "0.0", "0.0", "30.0", "30.0", "30.0", "60.0"])   # 10초마다 쓰고, 값은 30초마다 바뀐다
        self.assertEqual(r.alert_at, start + 7)                              # 경보는 1초마다 확인하고, 파일에만 쓰지 않는다
        self.assertFalse(self.file.exists())

    async def test_saving_goes_on_while_the_sensor_is_off(self):
        self.link.status.return_value = ERROR
        await self.room.read()
        self.assertFalse(self.csv.exists())                                  # 켜진 분에는 남기지 않는다
        self.room.log_turn -= 1
        await self.until(self.csv.exists)
        self.assertTrue(self.csv.read_text(encoding="utf-8").endswith(",,,\n"))

    async def test_hidden_values_are_still_saved_and_watched(self):
        module.ROOM = RoomConfig(show=False)                                 # setUp 의 patch 가 되돌린다
        self.assertEqual(await self.room.read(), {**NOTHING, "available": False})
        self.assertTrue(self.room.read_alert()["available"])
        await self.until(lambda: self.room.shown)
        self.room.log_turn -= 1
        await self.until(self.csv.exists)
        self.assertTrue(self.csv.read_text(encoding="utf-8").endswith(",21.2,43,1113\n"))

    async def test_no_settings(self):
        with patch.object(module, "settings", lambda: None):
            self.assertFalse(self.room.start())
            self.assertFalse((await self.room.read())["available"])
            self.assertFalse(self.room.read_alert()["available"])
        self.assertIsNone(self.room.task)


class SettingsTest(unittest.TestCase):
    def test_settings(self):
        with patch.object(module, "read_env", lambda key: ENV.get(key, "")):
            self.assertEqual(settings(), DEVICE)
        with patch.object(module, "read_env", lambda key: {**ENV, "TUYA_VERSION": "v3"}.get(key, "")):
            self.assertIsNone(settings())
        for missing in ENV:
            with patch.object(module, "read_env", lambda key, m=missing: "" if key == m else ENV.get(key, "")):
                self.assertIsNone(settings())
