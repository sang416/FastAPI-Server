"""방의 온도 · 습도 · 조도와 접근 경보 (Tuya 센서).

같은 공유기에 있는 센서를 tinytuya 로 직접 읽는다 (Tuya 클라우드를 거치지 않는다).

- 서버가 켜져 있는 동안 센서와 연결을 하나 유지하며 INTERVAL_SEC 마다 움직임을 확인한다 (화면을 보는 사람이 없어도).
  센서의 응답에는 모든 값이 함께 들어 있지만, 온도 · 습도 · 조도는 config.json 의 room.read_sec 마다만 새로 받아들인다.
  움직임은 센서가 스스로 보내는 알림으로 오기 때문에, 연결을 유지해야 놓치지 않는다.
- GET /api/room         온도 · 습도 · 조도. 로그인한 사람 모두, 메뉴가 열린 동안 room.screen_sec 마다 (static/js/room.js)
- GET /api/room/alert   마지막으로 움직임을 감지한 시각. 소유자만 (집에 사람이 있는지 알 수 있는 값이라서), 2초마다
- config.json 의 room.show 가 false 면 온도 · 습도 · 조도를 화면에 주지 않는다. 센서 읽기 · 경보 · 기록은 그대로 한다.
- 센서 정보는 .env 의 TUYA_DEVICE_ID · TUYA_ADDRESS · TUYA_LOCAL_KEY · TUYA_VERSION. 없으면 화면이 이 줄을 숨긴다.
- 읽지 못한 값은 None 으로 준다 → 화면에는 "--".
- 움직임을 감지할 때마다 logs/alert.log 에 시각을 한 줄씩 남긴다 (room.alert_log 가 true 일 때).
- 온도 · 습도 · 조도는 room.log_sec 마다 logs/room.csv 에 한 줄씩 남긴다. 그때 읽지 못한 값은 빈칸이다.
"""

import asyncio
import contextlib
import time
from pathlib import Path

import tinytuya

from chatbot.log import LOG_TIME_FMT, log
from chatbot.thermal import number
from config import BASE_DIR, CONFIG, read_env

ROOM = CONFIG.room
ALERT_LOG = BASE_DIR / "logs" / "alert.log"
VALUES_LOG = BASE_DIR / "logs" / "room.csv"
VALUES_HEADER = "\ufeff날짜,시각,방온도(°C),방습도(%),방조도(Lux)\n"      # 맨 앞의 글자(BOM)가 있어야 Excel 에서 한글이 깨지지 않는다

MOTION_DP, TEMP_DP, HUMIDITY_DP, LUX_DP = "1", "7", "8", "11"   # 센서가 값을 싣는 번호 : 움직임 · 온도(°C × 10) · 습도(%) · 조도(Lux)
MOTION = "pir"                    # 움직임을 감지했을 때의 값 (없으면 'none')
PUSH = 4                          # 값이 바뀔 때 센서가 스스로 보내는 알림의 protocol 번호 (바뀐 값만 들어 있다)
INTERVAL_SEC = 1                  # 움직임을 확인하는 간격
TIMEOUT_SEC = 2                   # 센서가 꺼져 있을 때 기다리는 시간
STALE_SEC = 6                     # 센서가 마지막으로 답한 지 이보다 오래됐으면 값을 보여 주지 않는다
RETRY_SEC = 10                    # 센서가 계속 꺼져 있을 때 다시 읽어 보는 간격


def settings() -> dict | None:
    """.env 의 센서 정보. 하나라도 없거나 버전이 숫자가 아니면 None."""
    device = {"dev_id": read_env("TUYA_DEVICE_ID"), "address": read_env("TUYA_ADDRESS"),
              "local_key": read_env("TUYA_LOCAL_KEY")}
    try:
        return {**device, "version": float(read_env("TUYA_VERSION") or 3.5)} if all(device.values()) else None
    except ValueError:
        return None


def connect(device: dict) -> tinytuya.OutletDevice:
    """센서와 이을 준비를 한다 (실제 연결은 처음 읽을 때)."""
    return tinytuya.OutletDevice(**device, persist=True, connection_timeout=TIMEOUT_SEC, connection_retry_limit=1,
                                 connection_retry_delay=0)


def read_sensor(link: tinytuya.OutletDevice) -> tuple[list[dict], dict]:
    """센서에 한 번 물어본다. 답이 올 때까지 멈추므로 다른 스레드에서 부른다.

    Args:
        link: connect 가 만든 연결.

    Returns:
        (그 사이 센서가 스스로 보낸 알림들의 값, 물어본 것에 대한 응답).
    """
    pushes, data = [], link.status() or {}
    while data.get("protocol") == PUSH:          # 쌓인 알림을 모두 꺼내야 그 뒤의 응답이 나온다
        pushes.append(data.get("dps") or {})
        data = link.receive() or {}
    return pushes, data


def record(path: Path, line: str, header: str = "") -> None:
    """파일 끝에 한 줄 남긴다. 남기지 못해도 센서를 읽는 일은 이어 간다.

    Args:
        path: 기록할 파일.
        line: 남길 글 (줄바꿈 없이).
        header: 파일을 처음 만들 때 맨 위에 쓸 글.
    """
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(("" if f.tell() else header) + line + "\n")
    except OSError as e:
        log(f"[방 센서] {path.name} 에 기록하지 못했습니다: {type(e).__name__}", flush=True)


class Room:
    def __init__(self) -> None:
        self.dps: dict = {}                      # 번호 → 센서가 마지막으로 알려 준 값
        self.shown: dict = {}                    # 그중 화면과 VALUES_LOG 에 쓰는 값. room.read_sec 마다 바뀐다
        self.read_turn: float | None = None      # shown 을 바꾼 차례 (= 시각 ÷ 주기. 시계의 0초에 맞춰진다)
        self.log_turn: float | None = None       # VALUES_LOG 에 남긴 차례
        self.answered_at = float("-inf")         # 센서가 마지막으로 답한 때
        self.alert_at: float | None = None       # 마지막으로 움직임을 감지한 시각 (1970년부터의 초)
        self.task: asyncio.Task | None = None
        self.tried = asyncio.Event()             # 연결한 뒤 한 번이라도 읽어 봤는가
        self.failed = False                      # 꺼져 있는 동안 같은 오류를 계속 남기지 않는다

    def start(self) -> bool:
        """읽고 있지 않으면 시작한다. 센서 정보가 없으면 False.

        서버가 켜질 때 부르고, 그 뒤에 .env 를 채운 경우를 위해 화면이 물을 때도 부른다.
        """
        if not settings():
            return False
        if self.task is None:
            self.tried.clear()
            self.task = asyncio.create_task(self.watch())
        return True

    async def read(self) -> dict:
        """지금 온도 · 습도 · 조도를 돌려준다. 막 연결했으면 첫 값이 올 때까지 기다린다. room.show 가 false 면 주지 않는다."""
        if not self.start() or not ROOM.show:
            return {"available": False, "temp": None, "humidity": None, "lux": None}
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.tried.wait(), TIMEOUT_SEC * 2)
        return {"available": True, **self.values()}

    def values(self) -> dict:
        """지금 값. 센서가 답하지 않고 있거나 주지 않은 값은 None."""
        dps = self.shown if time.monotonic() - self.answered_at <= STALE_SEC else {}
        temp = number(dps.get(TEMP_DP))
        return {"temp": None if temp is None else temp / 10,
                "humidity": number(dps.get(HUMIDITY_DP)), "lux": number(dps.get(LUX_DP))}

    def save_values(self) -> None:
        """쓸 차례가 됐으면 지금 값을 VALUES_LOG 에 한 줄 남긴다."""
        now = time.time()
        if now // ROOM.log_sec == self.log_turn:
            return
        self.log_turn = now // ROOM.log_sec
        cells = ["" if value is None else f"{value:.{digits}f}" for value, digits in zip(self.values().values(), (1, 0, 0))]
        record(VALUES_LOG, ",".join([time.strftime("%Y-%m-%d,%H:%M:%S", time.localtime(now)), *cells]), VALUES_HEADER)

    def read_alert(self) -> dict:
        """마지막으로 움직임을 감지한 시각과, 그때부터 몇 초 지났는지를 돌려준다."""
        at = self.alert_at
        return {"available": self.start(), "at": at, "ago": None if at is None else max(0, time.time() - at)}

    def alert(self) -> None:
        self.alert_at = time.time()
        if ROOM.alert_log:
            record(ALERT_LOG, f"{time.strftime(LOG_TIME_FMT, time.localtime(self.alert_at))} | 접근 경보")

    def take(self, pushes: list[dict], answer: dict) -> None:
        """읽은 것을 더하고, 움직임이 있었으면 경보를 남기고, 차례가 됐으면 보여 줄 값을 바꾼다."""
        for changed in pushes:
            if changed.get(MOTION_DP) == MOTION:
                self.alert()
            self.dps.update(changed)
        dps = answer.get("dps") or {}
        if dps.get(MOTION_DP) == MOTION and self.dps.get(MOTION_DP, MOTION) != MOTION:   # 알림을 놓쳤어도 '없음 → 감지'로 안다
            self.alert()
        self.dps.update(dps)
        if pushes or dps:
            self.answered_at = time.monotonic()
        if dps and (turn := time.time() // ROOM.read_sec) != self.read_turn:
            self.shown, self.read_turn = dict(self.dps), turn

    async def watch(self) -> None:
        """stop 을 부를 때까지 연결을 유지하며 센서를 읽는다."""
        link = None
        self.dps, self.read_turn = {}, None
        self.log_turn = time.time() // ROOM.log_sec      # 첫 줄은 다음 차례부터 (서버가 다시 떠도 같은 차례가 두 번 남지 않게)
        try:
            while True:
                started, wait = time.monotonic(), INTERVAL_SEC
                try:
                    if link is None:
                        device = settings()
                        if device is None:       # 켜져 있는 동안 .env 의 센서 정보가 지워졌다
                            raise LookupError
                        link = connect(device)
                    pushes, answer = await asyncio.to_thread(read_sensor, link)
                    self.take(pushes, answer)
                    reason = answer.get("Error") or ("" if pushes or answer.get("dps") else "응답이 없습니다")
                except Exception as e:
                    reason = type(e).__name__    # 오류 글에는 센서의 키가 섞일 수 있어 남기지 않는다
                if reason:
                    if self.failed:
                        wait = RETRY_SEC         # 잠깐 끊긴 것이 아니다
                    else:
                        log(f"[방 센서] 읽기 실패: {reason}", flush=True)
                    if link:
                        link.close()
                    link = None                  # 다음 번에 .env 를 다시 읽고 새로 잇는다
                self.failed = bool(reason)
                self.tried.set()
                self.save_values()
                await asyncio.sleep(max(0, wait - (time.monotonic() - started)))
        finally:
            self.task = None
            self.tried.set()
            if link:
                link.close()

    async def stop(self) -> None:
        if task := self.task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


room = Room()
