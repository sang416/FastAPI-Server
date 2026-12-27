"""음성으로 묻고 듣기 : 읽을 글 만들기 · 말소리 검사 · 자식 프로세스 · 소유자만 (모델은 쓰지 않는다)."""

import asyncio
import io
import re
import sys
import unittest
import wave
from unittest.mock import patch

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from chatbot import voice as module
from chatbot.auth import OWNER, User, current_user
from chatbot.speech_text import speakable
from chatbot.voice import Voice, VoiceError, make_wav
from chatbot.voice_worker import change_speed, longest, only_hints, only_speech
from config import BASE_DIR, VoiceConfig

# 모델 대신 답하는 가짜 자식 프로세스
FAKE = """import json, sys, time
from chatbot.voice_worker import HEAD, pack
while head := sys.stdin.buffer.read(HEAD.size):
    a, b = HEAD.unpack(head)
    ask, sound = json.loads(sys.stdin.buffer.read(a)), sys.stdin.buffer.read(b)
    text = ask.get("text", "")
    if text == "죽기": sys.exit(1)
    if text == "늦기": time.sleep(0.3)
    if text == "멈춤": time.sleep(60)
    reply = {"error": "못 함"} if text == "오류" else {"text": f"{len(sound)}바이트", "rate": 24000, "said": text}
    sys.stdout.buffer.write(pack(reply, text.encode())); sys.stdout.buffer.flush()
"""


class SpeakableTest(unittest.TestCase):
    def test_marks_are_removed(self):
        for source, spoken in {
            "**약 3배** 빠릅니다 [2].": "약 3배 빠릅니다.",
            "## 제목": "제목",
            "- `pip` 로 [설치 안내](https://a.b/c) 를 보세요": "pip 로 설치 안내 를 보세요",
            "좋아요! 😊": "좋아요!",
            "| 서울 | 3°C |": "서울, 3도",
            "snake_case 와 2 * 3": "snake_case 와 2 3",
            "10~20명 · 서울 → 부산": "10에서 20명, 서울, 부산",
            r"값은 $\frac{1}{2}$ 이고 $x^2 = 4$ 입니다": "값은 2분의 1 이고 x 제곱 는 4 입니다",
        }.items():
            with self.subTest(source):
                self.assertEqual(speakable(source), spoken)

    def test_formulas(self):
        for source, spoken in {
            r"$1+2+\cdots+n$": "1 더하기 2 더하기 점점점 더하기 n",
            r"$a \pmod{5}$": "a 모드 5",
            r"$\left(x+1\right)$": "(x 더하기 1)",
            r"$90^\circ$ 와 $45^{\circ}$ 와 30°": "90도 와 45도 와 30도",
            r"$x \to \infty$": "x 에서 무한대",
            r"$\frac{\sqrt{2}}{2}$": "2분의 루트 2",
            r"$\sqrt{\frac{x^{2}}{y_{1}}}$": "루트 y 1 분의 x 제곱",
            r"$\sin\theta \leq 1$": "사인 세타 이하 1",
            r"$2\times3 - \pi$": "2 곱하기 3 빼기 파이",
            r"$x^{10} \pm x^3$": "x의 10제곱 플러스 마이너스 x 세제곱",
            "가격은 $5~$10, 많으면 $1,000 또는 $3만": "가격은 5달러에서 10달러, 많으면 1,000달러 또는 3만달러",
        }.items():
            with self.subTest(source):
                self.assertEqual(speakable(source), spoken)

    def test_nothing_to_read(self):
        for source in ("", "---", "|---|:--:|", "```python\nprint(1)\n```", "https://a.b/c", "🎉", "***"):
            with self.subTest(source):
                self.assertEqual(speakable(source), "")

    def test_long_formula_is_not_read(self):
        self.assertEqual(speakable("$$" + "a+b=" * 30 + "$$"), "화면에 있는 수식")


class SoundTest(unittest.TestCase):
    def test_quiet_and_noise_are_not_speech(self):
        noise = np.random.default_rng(1).normal(0, 1, 48000).astype(np.float32)
        for size in (0, 0.001, 0.01, 0.05):
            with self.subTest(size):
                self.assertIsNone(only_speech(noise * size))
        self.assertIsNone(only_speech(noise[:100]))

    def test_silence_around_speech_is_cut(self):
        voice = np.sin(np.arange(16000) * 0.1).astype(np.float32) * 0.2
        sound = only_speech(np.concatenate([np.zeros(32000, np.float32), voice, np.zeros(32000, np.float32)]))
        self.assertAlmostEqual(len(sound) / 16000, 3, delta=0.05)                # 1초 + 앞뒤 1초

    def test_soft_and_nonstop_speech_is_kept(self):
        swing = 0.55 + 0.45 * np.sin(np.arange(19200) * 2 * np.pi * 4 / 16000)     # 1초에 네 번 커졌다 작아진다
        voice = (np.sin(np.arange(19200) * 0.1) * swing).astype(np.float32)
        for size in (0.2, 0.004):
            with self.subTest(size):
                sound = only_speech(voice * size)                                # 조용한 틈이 전혀 없는 1.2초
                self.assertEqual(len(sound), 19200)
                self.assertGreater(np.abs(sound).max(), 0.1)                     # 작은 소리는 키운다

    def test_word_list_read_back_is_not_speech(self):
        words = ["보일러", "서울시 종로구", "신명기"]
        for text, hints in (("보일러, 서울시 종로구, 신명기", True), ("보일러, 신명기.", True), ("보일러", False),
                            ("보일러가 고장 났어", False), ("", False), ("서울시 종로구 보일러 수리", False)):
            with self.subTest(text):
                self.assertEqual(only_hints(text, words), hints)

    def test_speed_changes_length_but_not_pitch(self):
        rate = 24000
        tone = (np.sin(2 * np.pi * 150 * np.arange(rate * 2) / rate) * 0.5).astype(np.float32)
        for speed in (0.7, 1.25, 1.5):
            with self.subTest(speed):
                sound = change_speed(tone, rate, speed)
                self.assertAlmostEqual(len(sound) / rate, 2 / speed, delta=0.06)
                self.assertAlmostEqual(np.argmax(np.abs(np.fft.rfft(sound))) * rate / len(sound), 150, delta=3)
                middle = np.abs(sound[2400:-2400])
                self.assertAlmostEqual(middle.max(), 0.5, delta=0.03)            # 이음매에서 커지거나
                self.assertGreater(min(middle[i:i + 240].max() for i in range(0, len(middle) - 240, 240)), 0.4)   # 끊기지 않는다
        self.assertIs(change_speed(tone, rate, 1.0), tone)

    def test_reading_limit_grows_with_text(self):
        self.assertLess(longest("네."), longest("가" * 100))
        self.assertGreater(longest("1234567890"), longest("가나다라마바사아자차"))


class WorkerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for p in (patch.object(module, "COMMAND", [sys.executable, "-c", FAKE]), patch.object(module, "log")):
            p.start()
            self.addCleanup(p.stop)
        self.voice = Voice()
        self.addAsyncCleanup(self.voice.stop)

    async def say(self, text):
        return (await self.voice.ask({"op": "speak", "text": text}))[1].decode()

    async def test_one_process_answers_in_order(self):
        self.assertEqual((await self.voice.ask({"op": "listen"}, b"1234"))[0]["text"], "4바이트")
        first = self.voice.proc
        self.assertEqual(await asyncio.gather(*(self.say(t) for t in "가나다")), ["가", "나", "다"])
        self.assertIs(self.voice.proc, first)

    async def test_leaving_does_not_mix_answers(self):
        task = asyncio.create_task(self.say("늦기"))
        await asyncio.sleep(0.15)
        task.cancel()                                                            # 화면이 연결을 끊었다
        self.assertEqual(await self.say("다음"), "다음")

    async def test_recovers_from_errors(self):
        for bad in ("오류", "죽기"):
            with self.assertRaises(VoiceError):
                await self.say(bad)
            self.assertEqual(await self.say("다시"), "다시")
        with patch.object(module.VOICE, "timeout_sec", 0.5), self.assertRaises(VoiceError):
            await self.say("멈춤")
        self.assertEqual(await self.say("다시"), "다시")

    async def test_idle_process_ends(self):
        with patch.object(module.VOICE, "idle_min", 0.001):
            await self.say("가")
            process = self.voice.proc
            await asyncio.wait_for(process.wait(), 5)
        self.assertEqual(await self.say("나"), "나")


class AddressTest(unittest.TestCase):
    def client(self, user):
        app = FastAPI()
        app.include_router(module.router)
        app.dependency_overrides[current_user] = lambda: user
        return TestClient(app)

    def test_only_the_owner(self):
        with patch.object(Voice, "available", lambda _: True):
            for path in ("ready", "listen", "speak"):
                self.assertEqual(self.client(User("g-1")).post(f"/api/voice/{path}", json={"text": "가"}).status_code, 403)

    def test_off_without_voice_file(self):
        with patch.object(module.VOICE, "ref_audio", "no-such.wav"):
            self.assertFalse(module.voice.available())
            self.assertEqual(self.client(OWNER).post("/api/voice/speak", json={"text": "가"}).status_code, 503)

    def test_listen_and_speak(self):
        async def ask(_, header, sound=b""):
            return {"text": str(len(sound)), "rate": 24000}, b"\0\0" * 240

        with patch.object(Voice, "available", lambda _: True), patch.object(Voice, "ask", ask):
            owner = self.client(OWNER)
            self.assertEqual(owner.post("/api/voice/listen", content=make_wav(b"\0\0" * 100, 16000)).json(), {"text": "200"})
            for bad in (b"", b"x" * 100, make_wav(b"\0\0", 44100)):
                self.assertEqual(owner.post("/api/voice/listen", content=bad).status_code, 400)
            self.assertEqual(owner.post("/api/voice/listen", content=b"x" * (module.MAX_WAV + 1)).status_code, 413)
            self.assertEqual(owner.post("/api/voice/speak", json={"text": "---"}).status_code, 204)
            self.assertEqual(owner.post("/api/voice/speak", json={"text": "안녕", "speed": 9}).status_code, 422)
            with wave.open(io.BytesIO(owner.post("/api/voice/speak", json={"text": "안녕"}).content)) as w:
                self.assertEqual((w.getframerate(), w.getnframes()), (24000, 240))


class ScreenOptionTest(unittest.TestCase):
    """메뉴 › 옵션의 읽는 속도 · 볼륨 막대."""

    def test_first_values_are_sent(self):
        import agent_main
        with patch.object(Voice, "available", lambda _: True):
            sent = asyncio.run(agent_main.ui_config(OWNER))["voice"]
            self.assertEqual(sent, {"max_record_sec": module.VOICE.max_record_sec, "speed": module.VOICE.speed, "volume": module.VOICE.volume})
            self.assertIsNone(asyncio.run(agent_main.ui_config(User("g-1")))["voice"])

    def test_bars_have_the_same_range_as_the_config(self):
        page = (BASE_DIR / "static/index.html").read_text(encoding="utf-8")
        script = (BASE_DIR / "static/js/voice.js").read_text(encoding="utf-8")
        for name in ("speed", "volume"):
            low, high = re.search(rf'id="{name}" min="([\d.]+)" max="([\d.]+)"', page).groups()
            limits = VoiceConfig.model_fields[name].metadata
            self.assertEqual([float(low), float(high)], [limits[0].ge, limits[1].le])
        self.assertEqual(float(re.search(r"MAX_VOLUME = ([\d.]+)", script)[1]), float(high))


if __name__ == "__main__":
    unittest.main()
