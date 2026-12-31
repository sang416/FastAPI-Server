"""방의 온도 · 습도 (Tuya 온습도 센서).

같은 공유기에 있는 센서를 tinytuya 로 직접 읽는다 (Tuya 클라우드를 거치지 않는다).

- 화면이 10초마다 GET /api/room 을 부른다 (static/js/room.js). 아무도 묻지 않으면 센서도 읽지 않는다.
- 센서 정보는 .env 의 TUYA_DEVICE_ID · TUYA_ADDRESS · TUYA_LOCAL_KEY · TUYA_VERSION. 없으면 화면이 이 줄을 숨긴다.
- 읽지 못한 값은 None 으로 준다 → 화면에는 "--".
"""

import asyncio
import time

import tinytuya

from chatbot.log import log
from chatbot.thermal import number
from config import read_env

TEMP_DP, HUMIDITY_DP = "7", "8"   # 센서가 값을 싣는 번호 : 온도(°C × 10) · 습도(%)
TIMEOUT_SEC = 2                   # 센서가 꺼져 있을 때 기다리는 시간
CACHE_SEC = 5                     # 여러 화면이 함께 물어도 센서는 이만큼에 한 번만 읽는다
NOTHING = (None, None)


def settings() -> dict | None:
    """.env 의 센서 정보. 하나라도 없으면 None."""
    device = {"dev_id": read_env("TUYA_DEVICE_ID"), "address": read_env("TUYA_ADDRESS"),
              "local_key": read_env("TUYA_LOCAL_KEY")}
    return {**device, "version": float(read_env("TUYA_VERSION") or 3.5)} if all(device.values()) else None


def parse(status: dict | None) -> tuple[float | None, float | None]:
    """센서의 응답에서 (온도 °C, 습도 %) 를 꺼낸다. 없는 값은 None."""
    dps = (status or {}).get("dps") or {}
    temp = number(dps.get(TEMP_DP))
    return (None if temp is None else temp / 10, number(dps.get(HUMIDITY_DP)))


def read_sensor(device: dict) -> dict | None:
    """센서에 한 번 물어본다. 답이 올 때까지 멈추므로 다른 스레드에서 부른다."""
    return tinytuya.OutletDevice(**device, connection_timeout=TIMEOUT_SEC, connection_retry_limit=1,
                                 connection_retry_delay=0).status()


class Room:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.values: tuple[float | None, float | None] = NOTHING
        self.read_at = float("-inf")
        self.failed = False                      # 꺼져 있는 동안 같은 오류를 10초마다 남기지 않는다

    async def read(self) -> dict:
        """지금 보여 줄 값을 돌려준다."""
        try:
            device = settings()
        except ValueError:                       # TUYA_VERSION 이 숫자가 아니다
            device = None
        if not device:
            return {"available": False, "temp": None, "humidity": None}
        async with self.lock:
            if time.monotonic() - self.read_at >= CACHE_SEC:
                self.values = await self.ask(device)
                self.read_at = time.monotonic()
        return {"available": True, "temp": self.values[0], "humidity": self.values[1]}

    async def ask(self, device: dict) -> tuple[float | None, float | None]:
        try:
            status = await asyncio.to_thread(read_sensor, device)
            values, reason = parse(status), (status or {}).get("Error", "온도 · 습도 값이 없습니다")
        except Exception as e:
            values, reason = NOTHING, type(e).__name__       # 오류 글에는 센서의 키가 섞일 수 있어 남기지 않는다
        failed = values == NOTHING
        if failed and not self.failed:
            log(f"[방 온습도] 읽기 실패: {reason}", flush=True)
        self.failed = failed
        return values


room = Room()
