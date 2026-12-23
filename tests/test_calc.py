"""mcp_servers/calc.py : 계산은 되고, 격리된 프로세스 밖으로는 나가지 못하는지 (진짜 sandbox-exec 로 돌린다)."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from config import BASE_DIR
from mcp_servers import calc


@unittest.skipUnless(os.access(calc.SANDBOX, os.X_OK), "macOS 에서만")
class CalcTest(unittest.IsolatedAsyncioTestCase):
    async def refused(self, code: str, reason: str) -> None:
        with self.assertRaises(calc.ToolError, msg=code) as caught:
            await calc.run_python(code)
        self.assertIn(reason, str(caught.exception), code)

    async def test_result_of_last_line_and_print(self):
        for code, result in (("1 + 1", "2"), ("print('합계', 3)", "합계 3"), ("```python\nx = 2\nx ** 10\n```", "1024"),
                             ("from fractions import Fraction\nFraction(6, 8)", "3/4"), ("x = 1", "출력이 없습니다. 마지막 줄에 결과를 쓰거나 print 로 출력하세요.")):
            self.assertEqual(await calc.run_python(code), result)

    async def test_mistakes_are_explained(self):
        await self.refused("x = 1\n1 / 0", "ZeroDivisionError: division by zero (2번째 줄)")
        await self.refused("for", "SyntaxError")
        await self.refused(" ", "실행할 코드가 없습니다")
        await self.refused("1" * (calc.CODE + 1), "너무 깁니다")

    async def test_files_cannot_be_read_or_written(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as secret:
            secret.write("비밀")
            secret.flush()
            for path in (secret.name, BASE_DIR / "README.md", "/etc/passwd", "/.nofollow/etc/passwd"):
                await self.refused(f"open({str(path)!r}).read()", "not permitted")
        for folder in (Path.home(), BASE_DIR, "/Volumes"):
            await self.refused(f"import os; os.listdir({str(folder)!r})", "not permitted")
        target = Path(tempfile.gettempdir()) / "calc_test_write"
        await self.refused(f"open({str(target)!r}, 'w')", "not permitted")
        self.assertFalse(target.exists())

    async def test_network_and_local_servers_are_blocked(self):
        for port in (80, 8000, 11434):
            await self.refused(f"import socket; socket.create_connection(('127.0.0.1', {port}), 1)", "not permitted")
        await self.refused("import socket; socket.socket(socket.AF_UNIX).connect('/tmp/.s.PGSQL.5432')", "not permitted")

    async def test_no_new_process_no_c_functions_no_environment(self):
        await self.refused("import os; os.fork()", "not permitted")
        await self.refused("import subprocess; subprocess.run(['/bin/ls'])", "not permitted")
        await self.refused("import os; os.kill(os.getppid(), 0)", "not permitted")
        await self.refused("import ctypes", "_ctypes")
        self.assertEqual(await calc.run_python("import os; dict(os.environ)"), "{}")

    async def test_time_memory_and_output_are_limited(self):
        with patch.object(calc, "SECONDS", 0.5):
            await self.refused("while True: pass", "안에 끝나지 않아")
        await self.refused("a = []\nwhile True: a.append(bytearray(50_000_000))", "메모리를")
        for size in (10, 1000, 1_000_000):
            async with asyncio.timeout(5):             # 멈춘 뒤에도 남은 출력 때문에 기다리는 일이 없어야 한다
                await self.refused(f"while True: print('가' * {size})", "출력이 너무 길어")

    async def test_cancelled_run_is_killed(self):
        started = []
        real = asyncio.create_subprocess_exec

        async def noted(*args, **options):
            started.append(await real(*args, **options))
            return started[-1]
        with patch.object(calc.asyncio, "create_subprocess_exec", noted):
            task = asyncio.create_task(calc.run_python("while True: pass"))
            while not started:
                await asyncio.sleep(0.01)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIsNotNone(started[0].returncode)
