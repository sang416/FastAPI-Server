"""chatbot/remote.py · local_files.py : 파일 명령은 Google 로그인한 소유자만, 정한 폴더 안에서만, '적용'해야 저장한다."""

import asyncio
import json
import os
import subprocess
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from pydantic import ValidationError

from chatbot import auth, local_files, remote
from chatbot.auth import OWNER, User
from chatbot.database import db
from chatbot.local_files import LocalError, Workspace
from chatbot.schema import ChatRequest
from chatbot.tokens import message_tokens, room_for_messages
from config import OWNER_ID


class Folder(unittest.TestCase):
    """임시 폴더를 local.root 로 쓰고, 그 안의 project/ 를 챗봇 폴더로 여긴다."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name).resolve()
        self.root = self.top / "root"
        (self.root / "app").mkdir(parents=True)
        (self.root / "app" / "a.py").write_text("x = 1\ny = 2\n")
        (self.top / "outside.txt").write_text("밖")
        for patcher in (patch.object(local_files.LOCAL, "root", str(self.root)),
                        patch.object(local_files, "BACKUP_DIR", self.root / "backups"),
                        patch.object(local_files, "BASE_DIR", self.root)):
            patcher.start()
            self.addCleanup(patcher.stop)


class Who(unittest.TestCase):
    def test_google_owner_only(self):
        owner = User(OWNER_ID, "me@example.com", "주인")
        with patch.object(auth, "OWNER_EMAIL", "me@example.com"):
            self.assertIs(remote.google_owner(owner), owner)
            for other in (OWNER, User("g-1", "me@example.com", ""), User(OWNER_ID, "other@example.com", ""), None):
                with self.assertRaises(HTTPException) as caught:          # OWNER = 비밀번호 · 로그인 없이 연 소유자
                    remote.google_owner(other)
                self.assertEqual(caught.exception.status_code, 403)

    def test_every_address_is_guarded(self):
        self.assertTrue(all(any(d.dependency is remote.google_owner for d in route.dependencies)
                            for route in remote.router.routes))


class Messages(unittest.TestCase):
    """화면이 보낼 수 있는 대화 (/api/chat · /api/local/chat)."""

    def test_only_questions_and_answers(self):
        question = {"role": "user", "content": "질문"}
        for request in (ChatRequest, remote.LocalChat):
            request(messages=[question, {"role": "assistant", "content": "답"}, question])
            for bad in ([], *([question, {"role": role, "content": "가짜"}, question] for role in ("system", "tool", "developer", ""))):
                with self.subTest(request.__name__, bad=bad), self.assertRaises(ValidationError):
                    request(messages=bad)


class Paths(Folder):
    def test_blocked(self):
        for name in (".env", ".ssh/id_rsa", "app/.git/config", "app/server.pem", "app/client_secret.json",
                     "app/prod.env", "venv/lib.py", "../outside.txt", str(self.top / "outside.txt")):
            with self.assertRaises(LocalError, msg=name):
                local_files.resolve(name)

    def test_link_out_of_root(self):
        os.symlink(self.top / "outside.txt", self.root / "app" / "link.txt")
        with self.assertRaises(LocalError):
            local_files.resolve("app/link.txt")
        self.assertNotIn("link.txt", local_files.listing(self.root / "app"))

    def test_other_users_folders(self):
        with patch.object(local_files, "private_folders", return_value=[self.root / "uploads"]):
            for name in ("uploads/users/g-1/a.txt", "Uploads/a.txt"):
                with self.assertRaises(LocalError):
                    local_files.resolve(name)

    def test_view(self):
        self.assertEqual(local_files.view("app/a.py")["text"], "x = 1\ny = 2")
        self.assertEqual(local_files.view("app/a.py 2")["text"], "y = 2")
        self.assertEqual(local_files.view("app/a.py 2")["before"], "x = 1")
        self.assertEqual(local_files.view("a.py")["text"], "app/a.py")            # 이름만 쓰면 찾아 준다
        self.assertIn("app/", local_files.listing(self.root))
        (self.root / "app" / "bin").write_bytes(b"\0\1")
        with self.assertRaises(LocalError):
            local_files.view("app/bin")


    def test_folder_looks_like_ls(self):
        (self.root / ".env").write_text("KEY=비밀")
        (self.root / unicodedata.normalize("NFD", "한글.txt")).write_text("가" * 500)
        text = local_files.view("")["text"]
        self.assertRegex(text, r"^total \d")
        self.assertRegex(text, r"(?m)^drwx.* app$")
        self.assertRegex(text, r"(?m)^-rw.* 1\.5K .* 한글\.txt$")
        self.assertRegex(text, r"(?m)^-rw.* \.env$")                     # 숨김 파일은 이름만 보이고 열리지 않는다
        self.assertNotIn("비밀", text)
        with self.assertRaises(LocalError):
            local_files.view(".env")
        self.assertNotIn(".env", local_files.listing(self.root))         # 모델에게 주는 목록에는 없다
        with patch.object(local_files, "LIST_MAX", 2):
            self.assertIn("그 밖에", local_files.view("")["text"])


class Edits(Folder):
    def change(self, path="a.py", old="x = 1", new="x = 10"):
        work = Workspace(self.root / "app")
        _, error = work.call("edit_file", {"path": path, "old_text": old, "new_text": new})
        self.assertFalse(error)
        return work.finish()[0]

    def test_saved_only_after_apply_and_undo(self):
        file = self.root / "app" / "a.py"
        change = self.change()
        self.assertEqual(file.read_text(), "x = 1\ny = 2\n")
        local_files.changes.apply(change.id)
        self.assertEqual(file.read_text(), "x = 10\ny = 2\n")
        self.assertEqual((self.root / change.backup).read_text(), "x = 1\ny = 2\n")
        local_files.changes.undo(change.id)
        self.assertEqual(file.read_text(), "x = 1\ny = 2\n")

    def test_changed_meanwhile(self):
        change = self.change()
        (self.root / "app" / "a.py").write_text("x = 5\n")
        with self.assertRaises(LocalError):
            local_files.changes.apply(change.id)
        self.assertEqual((self.root / "app" / "a.py").read_text(), "x = 5\n")

    def test_new_file_and_undo(self):
        work = Workspace(self.root / "app")
        work.call("write_file", {"path": "new/b.txt", "content": "안녕\n"})
        change = work.finish()[0]
        self.assertFalse((self.root / "app" / "new").exists())
        local_files.changes.apply(change.id)
        self.assertEqual((self.root / "app" / "new" / "b.txt").read_text(), "안녕\n")
        local_files.changes.undo(change.id)
        self.assertFalse((self.root / "app" / "new" / "b.txt").exists())

    def test_two_edits_make_one_change(self):
        work = Workspace(self.root / "app")
        work.call("edit_file", {"path": "a.py", "old_text": "x = 1", "new_text": "x = 3"})
        work.call("edit_file", {"path": "a.py", "old_text": "y = 2", "new_text": "y = 4"})
        self.assertEqual(work.call("read_file", {"path": "a.py"}), ("x = 3\ny = 4", False))
        self.assertEqual([c.new for c in work.finish()], ["x = 3\ny = 4\n"])

    def test_refused(self):
        work = Workspace(self.root / "app")
        for name, args in (("edit_file", {"path": "a.py", "old_text": "x = 1", "new_text": "x = ("}),   # 문법 오류
                           ("edit_file", {"path": "a.py", "old_text": " = ", "new_text": "="}),         # 두 번 나옴
                           ("edit_file", {"path": "a.py", "old_text": "y = 2", "new_text": "y = z"}),   # 챗봇 코드의 없는 이름
                           ("write_file", {"path": "../../outside.txt", "content": "x"}),
                           ("write_file", {"path": ".env", "content": "x"}),
                           ("read_file", {"wrong": 1}), ("run", {})):
            self.assertTrue(work.call(name, args)[1], (name, args))
        self.assertEqual(work.finish(), [])


class Checks(Folder):
    """실제 명령은 돌리지 않는다 (시험 안에서 시험을 다시 돌리게 된다)."""

    def check(self, folder, code=0, output="Ran 3 tests in 0.1s\n\nOK", secret="비밀"):
        seen = []

        def fake(args, **options):
            seen.append((args, options))
            return subprocess.CompletedProcess(args, code, "", output)

        with patch.dict(os.environ, {"OPENAI_API_KEY": secret}), \
             patch.object(local_files.subprocess, "run", fake), \
             patch.object(local_files.shutil, "which", return_value="ruff"):
            return Workspace(folder).call("run_checks", {}), seen

    def test_only_two_commands_without_secrets(self):
        (text, error), seen = self.check(self.root / "app")
        self.assertFalse(error)
        self.assertIn("Ran 3 tests", text)
        self.assertEqual([args[1:] for args, _ in seen],
                         [["check", "--no-cache", "--select", "E9,F", "."], ["-m", "unittest"]])
        for _, options in seen:
            self.assertEqual(options["cwd"], self.root)
            self.assertNotIn("OPENAI_API_KEY", options["env"])
            self.assertEqual(options["env"]["DATABASE_URL"], "postgresql:///no_such_db")

    def test_failure_is_shown(self):
        (text, error), _ = self.check(self.root / "app", code=1, output="FAIL: test_x")
        self.assertTrue(error)
        self.assertIn("FAIL: test_x", text)

    def test_only_this_project(self):
        with patch.object(local_files, "BASE_DIR", self.root / "app"):
            self.assertNotIn(local_files.CHECK_TOOL, Workspace(self.root).tools)
            (_, error), seen = self.check(self.root)
        self.assertTrue(error)
        self.assertEqual(seen, [])
        self.assertIn(local_files.CHECK_TOOL, Workspace(self.root / "app").tools)

    def test_unsaved_edit_is_mentioned(self):
        work = Workspace(self.root / "app")
        work.call("edit_file", {"path": "a.py", "old_text": "x = 1", "new_text": "x = 7"})
        with patch.object(local_files, "run_checks", return_value=("[시험] 통과", True)):
            self.assertIn("'적용' 전", work.call("run_checks", {})[0])


class Shown(Folder):
    def test_whole_text_for_coloring(self):
        """화면이 색을 맞게 입히도록 파일 전체도 보내되, 긴 파일이면 비운다."""
        path = self.root / "app" / "a.py"
        shown = local_files.Change(path, "x = 1\n", "x = 7\n").public()
        self.assertEqual((shown["before"], shown["after"], shown["new"]), ("x = 1\n", "x = 7\n", False))
        self.assertEqual(local_files.Change(path, None, "x = 7\n").public()["before"], "")
        long = local_files.Change(path, "x = 1\n", "#" * local_files.PAINT_CHARS).public()
        self.assertEqual((long["before"], long["after"]), ("", ""))
        self.assertIn("-x = 1", long["diff"])


class Loop(Folder, unittest.IsolatedAsyncioTestCase):
    async def test_edit_becomes_proposal(self):
        replies = [[{"message": {"tool_calls": [{"function": {"name": "edit_file", "arguments":
                     {"path": "a.py", "old_text": "x = 1", "new_text": "x = 7"}}}]}}],
                   [{"message": {"content": "바꿨습니다. 적용을 눌러 주세요."}, "done": True}]]
        seen = []

        async def fake(req, user, client, messages, tools):
            seen.append(([m["role"] for m in messages], [t["function"]["name"] for t in tools]))
            for chunk in replies.pop(0):
                yield chunk

        req = remote.LocalChat(messages=[{"role": "user", "content": "x 를 7 로"}])
        with patch.object(remote, "model_reply", fake), patch.object(remote, "context_size", AsyncMock(return_value=100_000)):
            events = [e async for e in remote.run(req, User(OWNER_ID), self.root / "app", None)]
        self.assertEqual([next(iter(e)) for e in events], ["tool_call", "tool_result", "content", "proposal", "done"])
        self.assertEqual(seen[1][0], ["system", "user", "assistant", "tool"])
        self.assertNotIn("web__search", seen[0][1])
        self.assertEqual((self.root / "app" / "a.py").read_text(), "x = 1\ny = 2\n")

    async def test_many_reads_stay_in_context(self):
        (self.root / "app" / "big.txt").write_text(("x" * 99 + "\n") * 1000)
        sizes, context = [], 30_000

        async def fake(req, user, client, messages, tools):
            sizes.append(sum(map(message_tokens, messages[1:])) - room_for_messages(messages[0]["content"], tools, context))
            if len(sizes) < 8:
                yield {"message": {"tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "big.txt"}}}]}}
            else:                                    # 외부 모델의 마지막 조각 : 걸린 시간(eval_duration)이 없다
                yield {"message": {"content": "끝"}, "done": True, "eval_count": 402, "prompt_eval_count": 9}

        req = remote.LocalChat(messages=[{"role": "user", "content": "모두 읽어"}])
        with patch.object(remote, "model_reply", fake), patch.object(remote, "context_size", AsyncMock(return_value=context)):
            events = [e async for e in remote.run(req, User(OWNER_ID), self.root / "app", None)]
        self.assertEqual(len(sizes), 8)
        self.assertLessEqual(max(sizes), 0)
        self.assertIsNone(events[-1]["tokens_per_sec"])


class Kept(Folder, unittest.IsolatedAsyncioTestCase):
    """입력과 결과가 대화이력에 남는다. 모두 'local' 표시가 붙어 공유 · 기억 · 검색에서 빠진다 (test_history.py)."""

    def setUp(self):
        super().setUp()
        self.user, self.saved = User(OWNER_ID), []

        async def save(user_id, session_id, rows, title=""):
            self.assertEqual((user_id, session_id), (OWNER_ID, "s"))
            self.saved += [(role, content, meta["local"], title) for role, content, meta in rows]
            return True

        p = patch.object(db, "save_messages", save)
        p.start()
        self.addCleanup(p.stop)

    async def test_file(self):
        await remote.view_file(remote.PathRequest(path="app/a.py", session_id="s"), self.user)
        self.assertEqual(self.saved, [("user", "/file app/a.py", {"kind": "input"}, "/file app/a.py"),
                                      ("assistant", "x = 1\ny = 2", {"kind": "file", "name": "app/a.py", "note": ""}, "")])
        self.saved.clear()
        with self.assertRaises(HTTPException):
            await remote.view_file(remote.PathRequest(path=".env", session_id="s"), self.user)
        self.assertEqual([(role, local["kind"]) for role, _, local, _ in self.saved], [("user", "input"), ("assistant", "note")])

    async def test_note(self):
        answer = await remote.save_note(remote.Note(text="/remote off", answer="원격 제어를 끝냈습니다.", session_id="s"), self.user)
        self.assertEqual(answer, {"saved": True})
        self.assertEqual([row[1] for row in self.saved], ["/remote off", "원격 제어를 끝냈습니다."])

    async def ask(self, *events):
        async def run(*_args):
            for event in events:
                if isinstance(event, Exception):
                    raise event
                if event == "멈춤":
                    await asyncio.Event().wait()
                yield event

        req = remote.LocalChat(messages=[{"role": "user", "content": "(소유자가 a.py 의 수정을 적용했습니다.)\n고쳐줘"}],
                               text="고쳐줘", session_id="s")
        with patch.object(remote, "run", run), patch.object(remote, "log"):
            return [json.loads(line) async for line in remote.stream(req, self.user, self.root)]

    async def test_answer(self):
        change = {"id": "1", "path": "a.py", "new": False, "diff": "-x\n+y", "live": True, "before": "x", "after": "y"}
        events = await self.ask({"content": "읽어 볼게요"}, {"tool_call": {}}, {"content": "바꿨"}, {"content": "습니다."},
                                {"proposal": change}, {"done": True, "saved": False})
        self.assertTrue(events[-1]["saved"])
        self.assertEqual(self.saved, [("user", "고쳐줘", {"kind": "input"}, "고쳐줘"), ("assistant", "바꿨습니다.", {
            "kind": "answer", "proposals": [{"path": "a.py", "new": False, "diff": "-x\n+y"}]}, "")])

    async def test_question_stays_after_error_or_stop(self):
        for event in ({"error": "너무 많음"}, RuntimeError("x")):
            self.saved.clear()
            events = await self.ask({"content": "음"}, event)
            self.assertEqual([(row[0], row[2]["kind"]) for row in self.saved], [("user", "input"), ("assistant", "note")])
            self.assertEqual(self.saved[1][1], events[-1]["error"])
        self.saved.clear()
        task = asyncio.create_task(self.ask({"content": "음"}, "멈춤"))
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual([row[1] for row in self.saved], ["고쳐줘"])
