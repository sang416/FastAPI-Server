"""그림 그리기 (mcp_servers/paint.py) 와, 언제 도구를 주는지 (chatbot/agent.py).

mflux 는 가짜로 바꾼다.
"""

import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from mcp import Client
from PIL import Image

from chatbot import agent, auth, models
from chatbot.mcp_hub import hub
from chatbot.schema import ChatRequest
from config import CONFIG, OWNER_ID, USER_META_KEY
from mcp_servers import paint
from mcp_servers.common import ToolError


def png(size=(200, 100)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "skyblue").save(out, format="PNG")
    return out.getvalue()


class PaintTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        p = patch.object(CONFIG.tools.files, "dir", tmp.name)
        p.start()
        self.addCleanup(p.stop)

    async def draw(self, user=OWNER_ID, **args):
        async with Client(paint.mcp) as client:
            return await client.call_tool("draw_picture", {"kind": "picture", "prompt": "a cat", "title": "../고양이", **args}, meta={USER_META_KEY: user})

    async def test_picture_is_a_plain_jpg_of_its_user(self):
        with patch.object(paint, "paint", AsyncMock(return_value=png())) as painted:
            result = await self.draw(shape="wide")
        self.assertFalse(result.is_error)
        painted.assert_awaited_once_with("a cat", paint.SIZES["wide"], False)
        name = result.content[1].name
        saved = Image.open(self.base / name)
        self.assertEqual((saved.format, saved.size), ("JPEG", (200, 100)))
        self.assertEqual(len(saved.getcolors()), 1)                                  # 그림 위에 아무것도 덧그리지 않는다
        self.assertTrue(name.endswith(".jpg"))

    async def test_pictures_with_letters_use_the_other_model(self):
        for prompt, texts, expected in (("a poster", ["겨울 축제"], True), ('a sign that says "OPEN"', [], True), ("a sign, 닭갈비", [], True),
                                        ("a cat's bed and the dog's bowl", [], False), ("a cat", [" "], False)):
            with self.subTest(prompt), patch.object(paint, "paint", AsyncMock(return_value=png())) as painted:
                self.assertFalse((await self.draw(prompt=prompt, texts=texts)).is_error)
                sent, _, text = painted.await_args.args
                self.assertEqual(text, expected)
                self.assertTrue(all(t.strip() in sent for t in texts))                # 그릴 글자가 모델에게 전해진다
        self.assertEqual(paint.with_texts('a poster "겨울 축제"', ["겨울 축제"]), 'a poster "겨울 축제"')   # 두 번 적지 않는다

    async def test_diagrams_are_sent_to_the_infographic(self):
        with patch.object(paint, "paint", AsyncMock(return_value=png())) as painted:
            result = await self.draw(kind="diagram")
        painted.assert_not_awaited()
        self.assertIn("/info", result.content[0].text)
        self.assertEqual((len(result.content), list(self.base.iterdir())), (1, []))

    def test_without_the_letter_model_the_usual_one_draws(self):
        with patch.object(paint.PAINT, "text_command", "/bin/sh"), patch.object(paint.PAINT, "text_model", "letters"):
            self.assertIn("letters", paint.painter(True))
            self.assertIn(paint.PAINT.model, paint.painter(False))
            with patch.object(paint.PAINT, "text_command", "/no/such"):
                self.assertIn(paint.PAINT.model, paint.painter(True))

    async def test_only_the_owner_draws(self):
        with patch.object(paint, "paint", AsyncMock(return_value=png())) as painted:
            self.assertTrue((await self.draw(user="g-1")).is_error)
        painted.assert_not_awaited()

    async def test_failures_free_the_line_and_long_requests_are_refused(self):
        with patch.object(paint, "paint", AsyncMock(side_effect=ToolError("실패"))) as painted:
            self.assertTrue((await self.draw()).is_error)
            self.assertTrue((await self.draw(prompt="a" * (paint.PAINT.max_chars + 1))).is_error)
            with patch.object(paint, "waiting", paint.MAX_WAITING):
                self.assertTrue((await self.draw()).is_error)
        self.assertEqual(painted.await_count, 1)
        self.assertEqual(paint.waiting, 0)

    async def test_painter_runs_offline_and_is_stopped_when_late(self):
        fake = self.base / "mflux"
        fake.write_text('#!/bin/sh\n[ "$HF_HUB_OFFLINE" = 1 ] || exit 1\ncase "$*" in *"a cat"*) exit 1;; esac\n'
                        'while [ $# -gt 0 ]; do case $1 in --output) out=$2;; --prompt-file) in=$2;; esac; shift; done\ncp "$in" "$out"\n')
        fake.chmod(0o755)
        with patch.object(paint.PAINT, "command", str(fake)):
            self.assertEqual(await paint.paint("a cat", (64, 64)), b"a cat")
            fake.write_text("#!/bin/sh\nexec sleep 30\n")
            started = time.monotonic()
            with patch.object(paint.PAINT, "timeout_sec", 0.3), self.assertRaisesRegex(ToolError, "오래"):
                await paint.paint("a cat", (64, 64))
            self.assertLess(time.monotonic() - started, 5)
            fake.write_text("#!/bin/sh\nexit 1\n")
            with patch("sys.stderr", io.StringIO()), self.assertRaisesRegex(ToolError, "못했습니다"):
                await paint.paint("a cat", (64, 64))

    def test_only_its_owner_downloads_it(self):
        import agent_main
        folder = self.base / "users" / "g-1"
        folder.mkdir(parents=True)
        (folder / "b.jpg").write_bytes(b"jpg")
        for user, status in (("g-1", 200), ("g-2", 404)):
            with patch.object(auth, "GOOGLE_ON", True), patch.object(auth, "user_from_cookie", lambda _: auth.User(user)):
                got = TestClient(agent_main.app).get("/api/files/b.jpg")
            self.assertEqual(got.status_code, status)


class OfferTest(unittest.TestCase):
    """대화에 그림 이야기가 있을 때만 도구를 준다."""

    def offered(self, *questions, infographic=False, user=OWNER_ID):
        messages = [m for q in questions for m in ({"role": "user", "content": q}, {"role": "assistant", "content": "답"})][:-1]
        turn = agent.AgentTurn(ChatRequest(messages=messages, model="m", switches={"infographic": infographic}), None, user)
        turn.step = 1
        tools = [{"function": {"name": n}} for n in ("docs__read_document", agent.PAINT_TOOL)]
        with patch.object(hub, "enabled_tools", lambda *_: tools), patch.dict(models.known, {"m": ["completion", "tools"]}):
            return agent.PAINT_TOOL in [t["function"]["name"] for t in turn.choose_tools()]

    def test_only_when_pictures_are_talked_about(self):
        self.assertFalse(self.offered("세종대왕은 언제 태어났어?"))
        self.assertTrue(self.offered("고양이를 그려 줘"))
        self.assertFalse(self.offered("고양이를 그려 줘", user="g-1"))                  # 소유자만
        self.assertTrue(self.offered("Draw a cat"))
        self.assertTrue(self.offered("고양이 그림 부탁해", "더 밝게 해 줘"))
        self.assertFalse(self.offered("물의 순환을 그림으로 그려 줘", infographic=True))
        self.assertFalse(self.offered("/info 물의 순환 그림"))
        self.assertFalse(self.offered("인포그래픽으로 그려 줘"))
