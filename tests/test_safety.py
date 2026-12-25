"""경로 안전장치 · 사용자별 폴더."""

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import Client

from chatbot import uploads
from config import OWNER_ID, USER_META_KEY, user_folder
from mcp_servers import docs, notes
from mcp_servers.common import ToolError, safe_path


class SafePath(unittest.TestCase):
    def test_only_files_directly_in_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            self.assertEqual(safe_path("a.md", folder, [".md"]), folder / "a.md")
            for bad in ("../a.md", "sub/a.md", "/etc/a.md", "a.sh"):
                with self.subTest(bad), self.assertRaises(ToolError):
                    safe_path(bad, folder, [".md"])


class SaveNew(unittest.TestCase):
    def test_same_name_in_the_same_second_is_kept_apart(self):
        """한꺼번에 올린 파일들의 저장 이름이 같아져도 서로 덮어쓰지 않는다."""
        with tempfile.TemporaryDirectory() as tmp, patch.object(uploads, "upload_file_name", lambda _name, ext: "20261225-100000_보고서" + ext):
            names = [uploads.save_new(Path(tmp), "보고서.pdf", ".pdf", data) for data in (b"1", b"2", b"3")]
            self.assertEqual(names, [f"20261225-100000_보고서{n}.pdf" for n in ("", "-2", "-3")])
            self.assertEqual([(Path(tmp) / n).read_bytes() for n in names], [b"1", b"2", b"3"])


class UserFolders(unittest.IsolatedAsyncioTestCase):
    """도구 서버를 실제로 불러, 한 사용자의 파일이 다른 사용자에게 보이지 않는지 본다."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        for cfg in (notes.NOTES, docs.UPLOAD):
            p = patch.object(cfg, "dir", tmp.name)
            p.start()
            self.addCleanup(p.stop)

    async def call(self, server, user, tool, **args):
        async with Client(server.mcp) as client:
            r = await client.call_tool(tool, args, meta={USER_META_KEY: user} if user else None)
        return r.is_error, r.content[0].text

    async def test_notes_are_private(self):
        await self.call(notes, "g-1", "save_note", name="a.md", content="비밀")
        self.assertEqual(await self.call(notes, "g-1", "read_note", name="a.md"), (False, "비밀"))
        for other in ("g-2", OWNER_ID):
            for name in ("a.md", "../g-1/a.md", "users/g-1/a.md", str(user_folder(self.base, "g-1") / "a.md")):
                with self.subTest(other=other, name=name):
                    self.assertTrue((await self.call(notes, other, "read_note", name=name))[0])
            self.assertNotIn("a.md", (await self.call(notes, other, "list_notes"))[1])

    async def test_long_note_is_read_to_the_end(self):
        """도구 결과는 max_tool_chars 에서 잘린다 → 나눠 읽어 모두 이으면 원래 노트와 같아야 한다."""
        limit = notes.CONFIG.agent.max_tool_chars
        note = "".join(f"{n}번째 줄입니다.\n" for n in range(limit // 4))
        name = "가" * 80 + ".md"
        await self.call(notes, "g-1", "save_note", name=name, content=note)
        offset, whole = 0, ""
        while True:
            error, part = await self.call(notes, "g-1", "read_note", name=name, offset=offset)
            self.assertFalse(error)
            self.assertLessEqual(len(part), limit)
            whole += part.split("\n\n", 1)[1].rsplit("\n\n", 1)[0]
            if not (more := re.search(r"다음 offset=(\d+)", part)):
                break
            self.assertGreater(int(more[1]), offset)
            offset = int(more[1])
        self.assertGreater(offset, 0)
        self.assertEqual(whole, note)
        self.assertTrue((await self.call(notes, "g-1", "read_note", name=name, offset=len(note)))[0])

    async def test_documents_are_private(self):
        (self.base / "old.md").write_text("소유자 문서")
        self.assertIn("소유자 문서", (await self.call(docs, OWNER_ID, "read_document", name="old.md"))[1])
        for name in ("old.md", "../../old.md"):
            self.assertTrue((await self.call(docs, "g-1", "read_document", name=name))[0])
        self.assertNotIn("old.md", (await self.call(docs, "g-1", "list_uploads"))[1])

    async def test_unknown_caller_is_refused(self):
        self.assertTrue((await self.call(notes, None, "list_notes"))[0])
        self.assertTrue((await self.call(docs, None, "list_uploads"))[0])

    async def test_model_does_not_see_the_user_argument(self):
        async with Client(notes.mcp) as client:
            tool = next(t for t in (await client.list_tools()).tools if t.name == "save_note")
        self.assertEqual(set(tool.input_schema["properties"]), {"name", "content"})

    def test_strange_ids_are_refused(self):
        for bad in ("", "..", "a/b", "g-1/../g-2"):
            with self.subTest(bad), self.assertRaises(ValueError):
                user_folder(self.base, bad)
