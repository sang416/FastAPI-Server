"""chatbot/mcp_hub.py : 진짜 도구 서버(lunar)를 띄웠다가 죽여 본다."""

import asyncio
import os
import signal
import unittest
from contextlib import AsyncExitStack
from unittest.mock import patch

from chatbot import mcp_hub
from chatbot.mcp_hub import McpHub
from chatbot.schema import ChatRequest
from config import CONFIG, load_mcp_servers

TOOL, ARGS = "lunar__solar_to_lunar", {"year": 2026, "month": 12, "day": 7}


class ReconnectTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        quiet = patch.object(mcp_hub, "log")
        self.log = quiet.start()
        self.addCleanup(quiet.stop)
        servers = load_mcp_servers()
        self.hub = McpHub({name: servers[name] for name in ("lunar", "notes")})
        self.stack = AsyncExitStack()
        await self.hub.connect(self.stack)
        self.addAsyncCleanup(self.stack.aclose)

    async def call(self):
        return await self.hub.call(TOOL, dict(ARGS), ChatRequest(messages=[{"role": "user", "content": "질문"}]), "g-1")

    async def kill(self):
        """lunar 서버의 프로세스를 죽인다."""
        ps = await asyncio.create_subprocess_exec("ps", "-Ao", "pid=,ppid=,command=", stdout=asyncio.subprocess.PIPE)
        rows = [line.split(None, 2) for line in (await ps.communicate())[0].decode().splitlines()]
        mine = [int(pid) for pid, parent, command in rows if int(parent) == os.getpid() and "lunar" in command]
        self.assertEqual(len(mine), 1)
        os.kill(mine[0], signal.SIGKILL)
        await asyncio.sleep(0.2)

    async def test_dead_server_comes_back(self):
        names = [t["function"]["name"] for t in self.hub.tools]
        await self.kill()
        results = await asyncio.gather(*(self.call() for _ in range(3)))         # 동시에 불러도 한 번만 다시 띄운다
        for result in results:
            self.assertFalse(result.error, result.text)
            self.assertIn("2026-12-07", result.text)
        self.assertEqual([t["function"]["name"] for t in self.hub.tools], names)  # 도구가 겹치거나 순서가 바뀌지 않는다
        await self.kill()                                                         # 떠 있는 lunar 는 하나뿐이고, 또 죽어도 되살아난다
        self.assertFalse((await self.call()).error)

    async def test_failed_reconnect_is_tried_again_next_time(self):
        await self.kill()
        with patch.object(self.hub, "open", side_effect=OSError("못 띄움")):
            self.assertTrue((await self.call()).error)
        self.assertFalse((await self.call()).error)

    async def test_everything_is_closed_at_the_end(self):
        tasks = [c._task for c in self.hub.connections.values()]
        await self.stack.aclose()
        self.assertTrue(all(t.done() for t in tasks))


class SwitchCommandTest(unittest.TestCase):
    def test_commands_reach_the_screen(self):
        """채팅창의 /web · /bible · /info 가 어느 스위치인지 화면에 알려 준다."""
        commands = {s["id"]: s["command"] for s in McpHub(load_mcp_servers()).screen_switches()}
        self.assertEqual(commands, {"web": "web", "bible": "bible", "infographic": "info"})
        # '/bible 질문' · '/info 질문' 과 같은 이름이어야 한다
        self.assertEqual([CONFIG.tools.bible.prefix, CONFIG.tools.infographic.prefix], ["/bible", "/info"])


class ConnectTest(unittest.IsolatedAsyncioTestCase):
    async def test_broken_or_silent_server_does_not_stop_the_others(self):
        lunar = load_mcp_servers()["lunar"]
        servers = {"none": lunar.model_copy(update={"command": "no-such-command"}),
                   "silent": lunar.model_copy(update={"command": "/bin/sleep", "args": ["60"]}), "lunar": lunar}
        hub = McpHub(servers)
        real = mcp_hub.Connection.open
        with patch.object(mcp_hub, "log"), patch.object(
                mcp_hub.Connection, "open", lambda c, t: real(c, 0.5 if c.params.command == "/bin/sleep" else t)):
            async with AsyncExitStack() as stack:
                await hub.connect(stack)
                self.assertEqual(list(hub.clients), ["lunar"])
