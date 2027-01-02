"""SwitchBot 온습도계의 블루투스 방송을 듣는 자식 프로세스 (chatbot/room.py 가 켜고 끈다. 직접 부르지 않는다).

    python -m chatbot.room_worker 센서의_MAC

블루투스 권한이 없는 앱에서 켜면 맥이 프로그램을 강제로 끝낼 수 있어 웹 서버와 나눈다.
센서에 연결하지 않고 방송만 듣는다. 방송을 받을 때마다 {"temp": °C, "humidity": %, "battery": %} 를 한 줄씩 내보낸다.
못 들으면 {"error"} 를 내보내고 끝난다.

맥은 기기의 MAC 을 알려 주지 않는다 → 방송의 제조사 데이터 맨 앞에 든 MAC 으로 내 센서를 가려낸다.
  제조사 데이터(0x0969) : MAC 6바이트 · 2바이트 · 온도와 습도 3바이트
  서비스 데이터(fd3d)   : 기기 종류 · 상태 · 배터리 잔량 · 온도와 습도 3바이트
  형식 : https://github.com/OpenWonderLabs/SwitchBotAPI-BLE/blob/latest/devicetypes/meter.md
"""

import asyncio
import json
import sys

COMPANY = 0x0969      # 제조사 번호
SERVICE = "0000fd3d-0000-1000-8000-00805f9b34fb"


def parse(data: bytes, mac: bytes) -> dict | None:
    """제조사 데이터에서 온도와 습도를 꺼낸다.

    Args:
        data: 방송의 제조사 데이터.
        mac: 내 센서의 MAC.

    Returns:
        {"temp", "humidity"}. 다른 기기의 방송이거나 잰 값이 없으면 None.
    """
    if len(data) < 11 or data[:6] != mac:
        return None
    tenth, whole, humidity = data[8] & 0x0F, data[9] & 0x7F, data[10] & 0x7F
    if not humidity:                              # 습도 0% 는 없다 → 아직 잰 값이 아니다
        return None
    temp = whole + tenth / 10
    return {"temp": temp if data[9] & 0x80 else -temp, "humidity": humidity}      # 맨 윗자리가 1 이면 영상


def parse_battery(data: bytes) -> int | None:
    """서비스 데이터에서 배터리 잔량(%)을 꺼낸다. 없으면 None."""
    return data[2] & 0x7F if len(data) > 2 else None


def send(message: dict) -> None:
    print(json.dumps(message, ensure_ascii=False), flush=True)


async def listen(mac: bytes) -> None:
    from bleak import BleakScanner                # 설치하지 않았어도 까닭을 알릴 수 있게 여기서 부른다

    battery = None

    def heard(_device: object, ad: object) -> None:
        nonlocal battery
        if values := parse(ad.manufacturer_data.get(COMPANY, b""), mac):
            level = parse_battery(ad.service_data.get(SERVICE, b""))
            battery = battery if level is None else level           # 서비스 데이터가 빠진 방송이면 앞에서 들은 값
            send({**values, "battery": battery})

    async with BleakScanner(heard):
        await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(listen(bytes.fromhex(sys.argv[1])))
    except Exception as e:
        send({"error": f"{type(e).__name__}: {e}"[:200]})
