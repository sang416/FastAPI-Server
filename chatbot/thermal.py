"""이 컴퓨터의 온도 · 팬 속도 · 소비전력 · 메모리 · 켜진 시간 (Apple Silicon 맥 전용).

macmon 으로 읽는다 (brew install macmon).

- 화면이 1초마다 GET /api/thermal 을 부른다 (static/js/thermal.js).
- macmon 은 보는 사람이 몇 명이든 하나만 실행하고, 아무도 묻지 않으면 IDLE_SEC 초 뒤에 끈다.
- 온도는 최근 WINDOW_SEC 초 동안의 최고값, 팬 속도와 소비전력과 메모리는 지금 값.
  macmon 은 코어마다의 온도가 아니라 '코어 센서들의 평균'을 주므로, 그 평균값의 최고값이다.
- 소비전력은 컴퓨터 전체가 전원에서 받는 전력(dc_in_power)이다. macmon 의 sys_power 는 같은 값을 1초 늦게 주고,
  all_power 는 칩만 잰 값이라 쓰지 않는다. 배터리로 쓰는 맥처럼 dc_in_power 가 없으면 sys_power 로 대신한다.
- 메모리는 사용 중인 양(ram_usage)과 전체(ram_total)이다. 단위 GB 는 1024³ 바이트 (맥에 적힌 48GB 와 같은 셈).
- 켜진 시간은 컴퓨터를 켠 뒤 지난 시간(uptime, 초)을 일 단위로 바꾼 것이다.
"""

import asyncio
import json
import time
from collections import deque

from chatbot.log import log

COMMAND = ["macmon", "pipe", "-s", "0", "-i", "1000"]     # 1초마다 JSON 한 줄, 끝없이
WINDOW_SEC = 10       # 최고 온도를 찾는 구간
STALE_SEC = 5         # 마지막 값이 이보다 오래됐으면 보여 주지 않는다
IDLE_SEC = 10         # 이만큼 아무도 묻지 않으면 macmon 을 끈다
RETRY_SEC = 10        # macmon 이 뜻밖에 끝났을 때 다시 켜기까지 쉬는 시간
GB = 1024 ** 3
DAY = 24 * 3600


def number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def parse(sample: dict) -> tuple[float | None, ...]:
    """macmon 의 JSON 한 줄을 읽는다.

    Args:
        sample: macmon 이 낸 값.

    Returns:
        (CPU 온도, GPU 온도, 팬 속도, 소비전력 W, 사용 메모리 GB, 전체 메모리 GB, 켜진 시간 일).
        없는 값은 None. 팬이 여럿이면 가장 빠른 것.
    """
    temp = sample.get("temp") or {}
    cpu, gpu = number(temp.get("cpu_temp_avg")), number(temp.get("gpu_temp_avg"))
    speeds = [rpm for fan in sample.get("fans") or [] if (rpm := number(fan.get("rpm"))) is not None]
    power = number(sample.get("dc_in_power")) or number(sample.get("sys_power"))
    memory = sample.get("memory") or {}
    total, used = number(memory.get("ram_total")), number(memory.get("ram_usage"))
    uptime = number(sample.get("uptime"))
    return (cpu or None, gpu or None, max(speeds, default=None), power or None,   # 온도 · 전력 0 은 센서를 못 읽은 것
            used / GB if used else None, total / GB if total else None, None if uptime is None else uptime / DAY)


class Thermal:
    def __init__(self) -> None:
        self.samples: deque = deque(maxlen=WINDOW_SEC * 2)         # (시각, CPU, GPU, 팬, 전력, 사용 메모리, 전체 메모리, 켜진 시간)
        self.task: asyncio.Task | None = None
        self.asked_at = 0.0
        self.retry_at = 0.0
        self.installed = True

    def read(self) -> dict:
        """지금 보여 줄 값을 돌려준다.

        처음 부르면 macmon 을 켜기만 하고 값은 1~2초 뒤부터 나온다.
        """
        now = self.asked_at = time.monotonic()
        if self.installed and self.task is None and now >= self.retry_at:
            self.task = asyncio.create_task(self.watch())
        recent = [s for s in self.samples if now - s[0] <= WINDOW_SEC]
        if not recent or now - recent[-1][0] > STALE_SEC:
            return {"available": self.installed, "cpu_max": None, "gpu_max": None, "fan_rpm": None, "power_w": None,
                    "mem_used_gb": None, "mem_total_gb": None, "uptime_days": None}
        return {"available": True,
                "cpu_max": max((s[1] for s in recent if s[1] is not None), default=None),
                "gpu_max": max((s[2] for s in recent if s[2] is not None), default=None),
                "fan_rpm": recent[-1][3], "power_w": recent[-1][4],
                "mem_used_gb": recent[-1][5], "mem_total_gb": recent[-1][6], "uptime_days": recent[-1][7]}

    async def watch(self) -> None:
        """macmon 을 켜고, 보는 사람이 있는 동안 값을 모은다."""
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *COMMAND, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            while time.monotonic() - self.asked_at < IDLE_SEC:
                line = await asyncio.wait_for(proc.stdout.readline(), STALE_SEC)
                if not line:
                    raise RuntimeError("macmon 이 끝났습니다")
                self.samples.append((time.monotonic(), *parse(json.loads(line))))
        except FileNotFoundError:
            self.installed = False                                 # 화면은 온도 표시를 숨긴다
            log("[온도] macmon 이 없어 온도를 표시하지 않습니다 (brew install macmon)", flush=True)
        except Exception as e:
            self.retry_at = time.monotonic() + RETRY_SEC
            log(f"[온도] 읽기 실패: {type(e).__name__} {e}", flush=True)
        finally:
            self.task = None
            if proc and proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def stop(self) -> None:
        if task := self.task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


thermal = Thermal()
