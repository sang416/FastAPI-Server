"""음성 모델을 돌리는 자식 프로세스 (chatbot/voice.py 가 켜고 끈다. 직접 부르지 않는다).

모델이 메모리를 7GB 쯤 쓰므로 웹 서버와 나눈다 → 한동안 안 쓰면 프로세스를 끝내 메모리를 모두 돌려주고,
코드를 고쳐 서버가 다시 떠도 모델 때문에 늦어지지 않는다.

주고받는 모양 (표준 입출력) : [머리말 길이 4바이트][소리 길이 4바이트][머리말 JSON][소리 PCM16 모노]
  {"op": "load", "listen"}          모델을 미리 올린다 (listen 이 false 면 읽는 모델만)
  {"op": "listen"} + 16kHz 소리     → {"text"}   말소리가 없으면 빈 글
  {"op": "speak", "text", "speed"}  → {"rate"} + 소리
  실패하면                          → {"error"}
"""

import json
import os
import struct
import sys
from typing import Any

import numpy as np

from config import BASE_DIR, CONFIG

VOICE = CONFIG.voice
HEAD = struct.Struct(">II")
LISTEN_RATE = 16000
FRAME = LISTEN_RATE // 50          # 소리 크기를 재는 단위 (20ms)
MARGIN = 50                        # 말소리 앞뒤로 남기는 단위 수 (1초). 첫소리 · 끝소리가 잘리지 않게
SILENT = 0.001                     # 이보다 작으면 마이크가 꺼진 것과 같다
MAX_GAIN = 30                      # 작은 소리를 키우는 최대 배수
CODES_PER_SEC = 12.5               # 음성 모델이 1초에 만드는 토큰 수


def pack(header: dict, sound: bytes = b"") -> bytes:
    head = json.dumps(header, ensure_ascii=False).encode()
    return HEAD.pack(len(head), len(sound)) + head + sound


def only_speech(sound: np.ndarray) -> np.ndarray | None:
    """앞뒤의 긴 조용한 곳을 자르고, 작은 소리는 키운다.

    받아쓰기 모델은 조용한 녹음이나 잡음에서 '감사합니다' 같은 없는 말을 지어낸다 (실측) → 그런 소리는 아예 넘기지 않는다.
    말소리는 크기가 계속 바뀌고 잡음은 고르다 → 가장 큰 0.2초가 가장 조용한 곳의 2배는 되어야 말소리로 본다.
    크기만으로 거르지 않는다 : 작게 말하거나 쉬지 않고 짧게 말한 것까지 버리게 된다 (실측).

    Args:
        sound: 녹음한 소리.

    Returns:
        다듬은 소리. 말소리가 없으면 None.
    """
    count = len(sound) // FRAME
    if count < 10:
        return None
    loud = np.sqrt((sound[:count * FRAME].reshape(count, FRAME) ** 2).mean(axis=1))
    quiet, top = np.percentile(loud, 10), np.sort(loud)[-10]
    if top < max(SILENT, 2 * quiet):
        return None
    speech = np.flatnonzero(loud > max(1.5 * quiet, min(3 * quiet, top / 4), SILENT / 2))
    sound = sound[max(0, speech[0] - MARGIN) * FRAME:(speech[-1] + 1 + MARGIN) * FRAME]
    return sound * float(np.clip(0.9 / np.abs(sound).max(), 1, MAX_GAIN))


def only_hints(text: str, words: list[str]) -> bool:
    """미리 알려 준 낱말(voice.words)만 늘어놓은 글인지 알아낸다.

    말이 아닌 소리(자판 · 숨소리)를 들으면 모델이 그 목록을 그대로 읊는다 (실측).
    """
    found = 0
    for word in sorted(words, key=len, reverse=True):
        found += text.count(word)
        text = text.replace(word, "")
    return found > 1 and not any(c.isalnum() for c in text)


def longest(text: str) -> int:
    """이 글을 읽는 데 쓸 토큰의 한도를 정한다.

    모델이 가끔 끝낼 곳을 놓치고 끝없이 소리를 만들기 때문에 꼭 필요하다.
    """
    return int(CODES_PER_SEC * (4 + sum(0.7 if c.isascii() and c.isalnum() else 0.35 for c in text)))


def change_speed(sound: np.ndarray, rate: int, speed: float) -> np.ndarray:
    """목소리 높이는 그대로 두고 빠르기만 바꾼다 (WSOLA).

    소리를 30ms 조각으로 잘라 반씩 겹쳐 붙이는데, 붙일 자리 앞뒤 10ms 에서 앞 조각과 물결이 가장 잘 이어지는 곳을 고른다.

    Args:
        sound: 원래 소리.
        rate: 1초의 표본 수.
        speed: 빠르기 (1 이면 그대로).

    Returns:
        빠르기를 바꾼 소리.
    """
    hop, reach = rate * 15 // 1000, rate // 100
    size = hop * 2
    if abs(speed - 1) < 0.01 or len(sound) < size * 4:
        return sound
    count = int((len(sound) - size) / (hop * speed))
    padded = np.concatenate([np.zeros(reach, np.float32), sound, np.zeros(size * 2 + reach, np.float32)])     # padded[i + reach] = sound[i]
    window = np.hanning(size + 1)[:size].astype(np.float32)
    out = np.zeros(count * hop + size, np.float32)
    out[:hop] = sound[:hop] * (1 - window[:hop])               # 첫 조각은 겹칠 앞 조각이 없다
    at = 0                                                     # 이번 조각을 가져올 자리
    for i in range(count):
        if i:
            follow = padded[at + hop + reach:][:size]          # 앞 조각에 원래 이어지던 소리
            start = int(i * hop * speed)
            area = padded[start:start + size + reach * 2]
            energy = np.convolve(area ** 2, np.ones(size, np.float32), "valid")
            at = start - reach + int(np.argmax(np.correlate(area, follow, "valid") / np.sqrt(energy + 1e-6)))
        out[i * hop:i * hop + size] += padded[at + reach:at + reach + size] * window
    return out


class Models:
    """처음 쓸 때 올리는 두 모델. 종류는 설정에 따라 달라서 Any 로 둔다."""

    def __init__(self) -> None:
        self.stt: Any = None
        self.tts: Any = None

    def listener(self) -> Any:
        if self.stt is None:
            from mlx_audio.stt.utils import load_model
            self.stt = load_model(VOICE.stt_model)
        return self.stt

    def speaker(self) -> Any:
        if self.tts is None:
            from mlx_audio.tts.utils import load_model
            self.tts = load_model(VOICE.tts_model)
        return self.tts

    def load(self, listen: bool) -> tuple[dict, bytes]:
        if listen:
            self.listener()
        self.speaker()
        return {}, b""

    def listen(self, pcm: bytes) -> tuple[dict, bytes]:
        import mlx.core as mx
        sound = only_speech(np.frombuffer(pcm, "<i2").astype(np.float32) / 32768)
        if sound is None:
            return {"text": ""}, b""
        text = self.listener().generate(mx.array(sound), language=VOICE.stt_language, hotwords=VOICE.words).text.strip()
        return {"text": "" if only_hints(text, VOICE.words) else text}, b""

    def speak(self, text: str, speed: float) -> tuple[dict, bytes]:
        model, limit = self.speaker(), longest(text)
        for _ in range(2):                                     # 한도까지 갔으면 끝을 놓친 것 → 한 번 더
            # stream=True : 조금씩 소리로 바꿔 메모리를 덜 쓴다 (한꺼번에 하면 3GB 쯤 더 든다)
            pieces = list(model.generate(text=text, ref_audio=str(BASE_DIR / VOICE.ref_audio), ref_text=VOICE.ref_words,
                                         lang_code=VOICE.tts_language, temperature=VOICE.temperature, max_tokens=limit,
                                         stream=True, streaming_interval=2.0))
            if 0 < sum(p.token_count for p in pieces) < limit:
                sound = change_speed(np.concatenate([np.array(p.audio) for p in pieces]), model.sample_rate, speed)
                return {"rate": model.sample_rate}, (np.clip(sound, -1, 1) * 32767).astype("<i2").tobytes()
        raise RuntimeError("소리가 끝나지 않았습니다")


def main() -> None:
    answers = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)                                              # 라이브러리가 print 하는 글이 답에 섞이지 않게
    import mlx.core as mx
    mx.set_cache_limit(1 << 29)
    models = Models()
    while head := sys.stdin.buffer.read(HEAD.size):            # 서버가 끝나면 입력이 닫혀 여기도 끝난다
        header_size, sound_size = HEAD.unpack(head)
        ask = json.loads(sys.stdin.buffer.read(header_size))
        sound = sys.stdin.buffer.read(sound_size)
        try:
            reply = {"load": lambda: models.load(ask["listen"]), "listen": lambda: models.listen(sound),
                     "speak": lambda: models.speak(ask["text"], ask["speed"])}[ask["op"]]()
        except Exception as e:
            reply = {"error": f"{type(e).__name__}: {e}"[:300]}, b""
        mx.clear_cache()
        answers.write(pack(*reply))
        answers.flush()


if __name__ == "__main__":
    main()
