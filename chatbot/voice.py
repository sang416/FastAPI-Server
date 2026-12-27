"""음성으로 묻고 듣기 : 받아쓰기(STT)와 정해 둔 목소리로 읽기(TTS).

  POST /api/voice/ready    모델을 미리 올린다 (읽을 답변을 물을 때. 마이크를 누르면 ?listen=true 로 받아쓰기 모델까지. 기다리지 않는다)
  POST /api/voice/listen   녹음 (WAV, 16kHz 모노 16비트) → {"text"}
  POST /api/voice/speak    {"text", "speed"} → WAV.  읽을 것이 없으면 204

- voice.open_to_all 이 true 면 로그인한 누구나, false 면 소유자만 쓴다
  목소리 파일이 실제 사람(소유자)의 것이면 false 로 둔다 : 다른 사람이 아무 글이나 읽히면 사칭에 쓰일 수 있다
- 모두 이 컴퓨터에서 한다. 녹음도 만든 소리도 저장하지 않고 밖으로 보내지 않는다
- 모델은 자식 프로세스(voice_worker.py)가 돌린다. 한 번에 하나씩 처리하고, idle_min 분 동안 안 쓰면 끝내 메모리를 돌려준다
- mlx-audio 나 목소리 파일이 없으면 이 기능만 꺼진다 (화면에 마이크와 음성 출력 옵션이 나오지 않는다). 설정은 config.json 의 voice
"""

import asyncio
import importlib.util
import io
import json
import os
import sys
import wave

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from chatbot.auth import User, current_user
from chatbot.log import log
from chatbot.speech_text import speakable
from chatbot.voice_worker import HEAD, LISTEN_RATE, pack
from config import BASE_DIR, CONFIG

VOICE = CONFIG.voice
COMMAND = [sys.executable, "-m", "chatbot.voice_worker"]
MAX_WAV = VOICE.max_record_sec * LISTEN_RATE * 2 + 4096        # 머리말 몫을 조금 더
MAX_WAITING = 3         # 한 사용자가 한꺼번에 맡길 수 있는 받아쓰기 · 읽기 수 (한 번에 하나씩 처리하므로, 한 사람이 줄을 다 차지하지 않게)
BUSY = "앞서 맡긴 음성이 밀려 있습니다. 잠시 뒤에 다시 시도하세요."


class VoiceError(Exception):
    pass


class TooManyError(VoiceError):
    """이 사용자가 맡긴 일이 이미 많다."""


class Voice:
    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None
        self.turn = asyncio.Lock()
        self.jobs: set[asyncio.Task] = set()
        self.idle: asyncio.TimerHandle | None = None

    def available(self) -> bool:
        return bool(VOICE.enabled and importlib.util.find_spec("mlx_audio")
                    and (BASE_DIR / VOICE.ref_audio).is_file() and VOICE.ref_words)

    def start(self, header: dict, sound: bytes = b"", user_id: str = "") -> asyncio.Task:
        task = asyncio.create_task(self._work(header, sound), name=user_id)      # 이름으로 누가 맡겼는지 센다
        self.jobs.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task) -> None:
        self.jobs.discard(task)
        if not task.cancelled() and (error := task.exception()):
            log(f"[음성] 실패: {error}", flush=True)

    async def ask(self, header: dict, sound: bytes = b"", user_id: str = "") -> tuple[dict, bytes]:
        """자식 프로세스에게 일을 하나 시킨다.

        shield 를 쓰는 까닭 : 화면이 연결을 끊어도 답을 끝까지 읽어야 다음 답과 섞이지 않는다.

        Args:
            header: 시킬 일.
            sound: 함께 보낼 소리.
            user_id: 맡긴 사용자. 있으면 한꺼번에 MAX_WAITING 개까지만 받는다.

        Returns:
            (답, 소리).

        Raises:
            TooManyError: 이 사용자가 맡긴 일이 이미 많을 때.
            VoiceError: 일을 마치지 못했을 때.
        """
        if user_id and sum(task.get_name() == user_id for task in self.jobs) >= MAX_WAITING:
            raise TooManyError(user_id)
        return await asyncio.shield(self.start(header, sound, user_id))

    async def _work(self, header: dict, sound: bytes) -> tuple[dict, bytes]:
        async with self.turn:
            if self.idle:
                self.idle.cancel()
            try:
                async with asyncio.timeout(VOICE.timeout_sec):
                    if self.proc is None or self.proc.returncode is not None:
                        self.proc = await asyncio.create_subprocess_exec(
                            *COMMAND, cwd=BASE_DIR, env={**os.environ, "HF_HUB_OFFLINE": "1"},      # 받아 둔 모델만 쓴다
                            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                    self.proc.stdin.write(pack(header, sound))
                    await self.proc.stdin.drain()
                    header_size, sound_size = HEAD.unpack(await self.proc.stdout.readexactly(HEAD.size))
                    reply = json.loads(await self.proc.stdout.readexactly(header_size))
                    made = await self.proc.stdout.readexactly(sound_size)
            except TimeoutError:
                await self._kill()
                raise VoiceError("너무 오래 걸려 멈췄습니다")
            except (OSError, asyncio.IncompleteReadError):
                await self._kill()
                raise VoiceError("음성 프로세스가 끝났습니다")
            except asyncio.CancelledError:
                await self._kill()
                raise
            self.idle = asyncio.get_running_loop().call_later(VOICE.idle_min * 60, self._rest)
            if "error" in reply:
                raise VoiceError(reply["error"])
            return reply, made

    def _rest(self) -> None:
        if not self.turn.locked() and self.proc and self.proc.returncode is None:
            self.proc.stdin.close()                            # 입력이 닫히면 스스로 끝난다
            self.proc = None

    async def _kill(self) -> None:
        proc, self.proc = self.proc, None
        if proc and proc.returncode is None:
            proc.kill()
            await proc.wait()

    async def stop(self) -> None:
        """자식 프로세스를 끝낸다. 서버가 꺼질 때 부른다."""
        if self.idle:
            self.idle.cancel()
        for task in list(self.jobs):
            task.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
        await self._kill()


voice = Voice()


# ── 웹 주소 ───────────────────────────────────────────────────
def allowed(user: User) -> bool:
    return user.is_owner or VOICE.open_to_all


def screen_options(user: User) -> dict | None:
    """화면이 쓸 음성 설정을 만든다. 쓸 수 없으면 None."""
    return VOICE.model_dump(include={"max_record_sec", "speed", "volume"}) if allowed(user) and voice.available() else None


def voice_user(user: User = Depends(current_user)) -> User:
    if not allowed(user):
        raise HTTPException(403, "음성 기능은 이 서버의 소유자만 쓸 수 있습니다.")
    if not voice.available():
        raise HTTPException(503, "이 서버에는 음성 기능이 준비되어 있지 않습니다.")
    return user


router = APIRouter(prefix="/api/voice")


class SpeakRequest(BaseModel):
    text: str = Field(max_length=2000)
    speed: float = Field(VOICE.speed, ge=0.7, le=1.5)


def read_wav(data: bytes) -> bytes:
    """녹음에서 PCM 을 꺼낸다.

    Args:
        data: WAV 파일 내용.

    Returns:
        PCM 소리.

    Raises:
        HTTPException: 형식이 다를 때 (400).
    """
    try:
        with wave.open(io.BytesIO(data)) as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, LISTEN_RATE):
                return w.readframes(VOICE.max_record_sec * LISTEN_RATE)
    except (wave.Error, EOFError):
        pass
    raise HTTPException(400, "녹음 형식이 올바르지 않습니다.")


def make_wav(pcm: bytes, rate: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


@router.post("/ready", dependencies=[Depends(voice_user)])
async def ready(listen: bool = False) -> dict:
    if not voice.jobs:
        voice.start({"op": "load", "listen": listen})
    return {"ok": True}


@router.post("/listen")
async def listen(request: Request, user: User = Depends(voice_user)) -> dict:
    data = b""
    async for piece in request.stream():
        data += piece
        if len(data) > MAX_WAV:
            raise HTTPException(413, f"녹음은 {VOICE.max_record_sec}초까지 할 수 있습니다.")
    try:
        reply, _ = await voice.ask({"op": "listen"}, read_wav(data), user_id=user.id)
    except TooManyError:
        raise HTTPException(429, BUSY)
    except VoiceError:
        raise HTTPException(500, "말을 받아쓰지 못했습니다. 다시 해 보세요.")
    return {"text": reply["text"]}


@router.post("/speak")
async def speak(req: SpeakRequest, user: User = Depends(voice_user)) -> Response:
    text = speakable(req.text)
    if not text:
        return Response(status_code=204)
    try:
        reply, pcm = await voice.ask({"op": "speak", "text": text, "speed": req.speed}, user_id=user.id)
    except TooManyError:
        raise HTTPException(429, BUSY)
    except VoiceError:
        raise HTTPException(500, "답변을 읽지 못했습니다.")
    return Response(make_wav(pcm, reply["rate"]), media_type="audio/wav", headers={"Cache-Control": "no-store"})
