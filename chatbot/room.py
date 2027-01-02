"""방의 온도 · 습도와 온습도계의 배터리 잔량 (SwitchBot 온습도계).

온습도계가 블루투스로 내보내는 방송을 이 컴퓨터가 직접 듣는다 (room_worker.py). 허브 · 클라우드 · 인터넷을 거치지 않는다.

- 방송은 몇 초~수십 초에 한 번 들린다 (실측) → 서버가 켜져 있는 동안 계속 듣고, 화면에는 마지막 값을 바로 준다.
  값은 config.json 의 room.read_sec 마다만 새로 받아들인다.
- 소유자의 화면에서 메뉴가 열려 있는 동안 room.screen_sec 마다 GET /api/room 을 부른다 (static/js/room.js).
- 센서 번호는 .env 의 SWITCHBOT_DEVICE_ID. 없으면 화면이 이 줄을 숨긴다.
- STALE_SEC 동안 방송이 없으면 값을 주지 않는다 → 화면에는 "--".
- room.log_sec 마다(60 이면 매분 0초) logs/room.csv 에 한 줄씩 남긴다. 화면을 보지 않아도 남기고, 그때 값이 없으면 빈칸으로 둔다.
  조도 칸은 예전 센서 때의 기록과 모양을 맞추려고 비워 둔다. 배터리 잔량은 화면에만 보여 준다.
"""

import asyncio
import json
import sys
import time

from chatbot.log import log
from config import BASE_DIR, CONFIG, read_env

ROOM = CONFIG.room
COMMAND = [sys.executable, "-m", "chatbot.room_worker"]
STALE_SEC = 300       # 이만큼 방송이 없으면 값을 버리고 듣기를 새로 시작한다
RETRY_SEC = 60        # 듣지 못했을 때 다시 켜기까지 쉬는 시간
LOG_FILE = BASE_DIR / "logs" / "room.csv"
LOG_HEADER = "\ufeff날짜,시각,방온도(°C),방습도(%),방조도(Lux)\n"      # 맨 앞의 글자(BOM)가 있어야 Excel 에서 한글이 깨지지 않는다
NOTHING = {"temp": None, "humidity": None, "battery": None}


def device_id() -> str:
    """센서 번호 (앱에 보이는 BLE MAC). 없거나 모양이 틀리면 빈 글."""
    try:
        mac = bytes.fromhex(read_env("SWITCHBOT_DEVICE_ID").replace(":", ""))
    except ValueError:
        return ""
    return mac.hex() if len(mac) == 6 else ""


class Room:
    def __init__(self) -> None:
        self.values = NOTHING
        self.read_turn: float | None = None       # 값을 받아들인 차례 (= 시각 ÷ 간격. 시계의 0초에 맞춰진다)
        self.heard_at = float("-inf")             # 마지막으로 방송을 들은 때
        self.task: asyncio.Task | None = None
        self.reason = ""                          # 마지막 실패의 까닭. 같은 오류를 계속 남기지 않는다

    def start(self) -> bool:
        """듣고 있지 않으면 시작한다. 센서 번호가 없으면 False.

        서버가 켜질 때 부르고, 그 뒤에 .env 를 채운 경우를 위해 화면이 물을 때도 부른다.
        """
        if self.task is None and device_id():
            self.task = asyncio.create_task(self.run())
        return self.task is not None

    def read(self) -> dict:
        """지금 온도와 습도, 배터리 잔량을 돌려준다."""
        return {"available": self.start(), **self.recent()}

    def recent(self) -> dict:
        """지금 값. 오래된 값은 주지 않는다."""
        return self.values if time.monotonic() - self.heard_at <= STALE_SEC else NOTHING

    async def run(self) -> None:
        """stop 을 부를 때까지 듣고 기록한다."""
        recorder = asyncio.create_task(self.record())
        try:
            await self.watch()
        finally:
            recorder.cancel()
            self.task = None

    async def record(self) -> None:
        """room.log_sec 마다 시계에 맞춰 LOG_FILE 에 한 줄 남긴다."""
        failed = False
        while True:
            at = (time.time() // ROOM.log_sec + 1) * ROOM.log_sec
            while (left := at - time.time()) > 0:          # 조금 일찍 깨어나도 같은 줄을 두 번 쓰지 않게
                await asyncio.sleep(left)
            try:
                self.save()
                failed = False
            except OSError as e:                           # 남기지 못해도 듣기는 이어 간다
                if not failed:
                    log(f"[방 온도] {LOG_FILE.name} 에 기록하지 못했습니다: {type(e).__name__}", flush=True)
                failed = True

    def save(self) -> None:
        values = self.recent()
        temp, humidity = ("" if value is None else f"{value:.{digits}f}"
                          for value, digits in ((values["temp"], 1), (values["humidity"], 0)))
        LOG_FILE.parent.mkdir(mode=0o700, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(("" if f.tell() else LOG_HEADER) + time.strftime("%Y-%m-%d,%H:%M:%S") + f",{temp},{humidity},\n")

    async def watch(self) -> None:
        """방송을 듣는다. 끊기면 RETRY_SEC 뒤에 다시 켠다. 센서 번호가 지워지면 끝난다."""
        while device := device_id():
            reason = await self.listen(device)
            if reason != self.reason:
                log(f"[방 온도] 듣지 못함: {reason}", flush=True)
            self.reason = reason
            await asyncio.sleep(RETRY_SEC)

    async def listen(self, device: str) -> str:
        """듣는 프로세스를 켜고 값을 받는다.

        Returns:
            더 들을 수 없게 된 까닭.
        """
        proc = await asyncio.create_subprocess_exec(*COMMAND, device, cwd=BASE_DIR, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            while line := await asyncio.wait_for(proc.stdout.readline(), STALE_SEC):
                message = json.loads(line)
                if "error" in message:
                    return message["error"]
                self.heard_at, self.reason = time.monotonic(), ""
                if (turn := time.time() // ROOM.read_sec) != self.read_turn:
                    self.values, self.read_turn = message, turn
            return f"듣는 프로세스가 끝남 (코드 {await proc.wait()}). 서버를 켠 앱에 블루투스 권한이 있는지 확인하세요"
        except TimeoutError:
            return f"{STALE_SEC // 60}분 동안 센서의 방송이 없음"
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def stop(self) -> None:
        if task := self.task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


room = Room()
