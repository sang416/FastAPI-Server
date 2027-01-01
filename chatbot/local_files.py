"""소유자의 컴퓨터 파일 : 볼 수 있는 곳 가리기 · 보기 · 찾기 · 고칠 내용 모아 두기 · 적용과 되돌리기 · 검사.

화면과의 연결은 remote.py 가 한다. 여기는 파일만 다룬다.

[막는 것]
  local.root 밖 · 숨김 파일과 폴더(.env, .ssh, .git …) · 키와 비밀번호 파일 · 가상환경 ·
  이 챗봇의 첨부 · 노트 · 내려받기 · 접속 기록 폴더 (다른 이용자의 자료가 있다)
"""

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from config import BASE_DIR, CONFIG

LOCAL = CONFIG.local
MAX_BYTES = 1024 * 1024            # 이보다 큰 파일은 읽지 않는다
VIEW_LINES = 400                   # /file 한 번에 보여 주는 줄 수
READ_CHARS = 12000                 # 모델이 한 번에 읽는 글자 수
LIST_MAX = 300                     # 폴더 목록에 보이는 항목 수
FOUND_MAX = 40                     # 찾기 결과 수
SCAN_MAX = 30000                   # 찾을 때 훑는 파일 수
PAINT_CHARS = 200_000              # 수정한 파일이 이보다 길면 화면에서 글자색 없이 보여 준다
CHANGES_MAX = 50                   # 적용 · 되돌리기를 기다리는 수정의 수
BACKUP_DIR = BASE_DIR / "backups"  # 고치기 전의 파일
CHECK_TIMEOUT = 180                # 검사 · 시험 하나에 기다리는 초
CHECK_OUTPUT = 6000                # 실패했을 때 모델에게 주는 글자 수 (끝부분)

SKIP_DIRS = {"venv", "node_modules", "vendor", "__pycache__", "site-packages"}      # 남이 만든 코드 · 자동으로 생긴 파일
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".env")
SECRET_NAME = re.compile(r"^env[._-]|\.env\.|^id_(rsa|dsa|ecdsa|ed25519)|"
                         r"(secret|credential|password|passwd|token)[^/]*\.(json|ya?ml|txt|toml|ini|cfg|csv)$")


class LocalError(Exception):
    """파일을 다루지 못했다. 글은 화면과 모델에게 그대로 보여 준다."""


def root() -> Path:
    return Path(LOCAL.root).expanduser().resolve()


def private_folders() -> list[Path]:
    """이 챗봇이 이용자들의 자료를 두는 곳."""
    return [CONFIG.upload.path, CONFIG.tools.notes.path, CONFIG.tools.files.path, BASE_DIR / "logs"]


def allowed(path: Path) -> bool:
    """보거나 고쳐도 되는 경로인지.

    Args:
        path: resolve() 를 거친 경로 (바로 가기 · '..' 가 풀려 있어야 한다).

    Returns:
        되는지.
    """
    try:
        parts = path.relative_to(root()).parts
    except ValueError:
        return False
    if any(part.startswith(".") or part.lower() in SKIP_DIRS for part in parts):
        return False
    name = path.name.lower()
    if name.endswith(SECRET_SUFFIXES) or SECRET_NAME.search(name):
        return False
    low = str(path).lower() + os.sep                  # 맥은 대소문자를 가리지 않는다 → 낮춰서 비교
    return not any(low.startswith(str(folder.resolve()).lower() + os.sep) for folder in private_folders())


def resolve(text: str, base: Path | None = None) -> Path:
    """사람이나 모델이 적은 경로를 실제 경로로 바꾼다.

    Args:
        text: 경로. 상대 경로는 base 에서 시작한다. 비우면 base.
        base: 상대 경로의 기준 (없으면 local.root).

    Returns:
        실제 경로 (아직 없는 파일일 수도 있다).

    Raises:
        LocalError: 볼 수 없는 경로일 때.
    """
    base = base or root()
    try:
        path = Path(text.strip()).expanduser() if text.strip() else base
        path = (path if path.is_absolute() else base / path).resolve()
    except (ValueError, OSError, RuntimeError) as e:
        raise LocalError("경로가 올바르지 않습니다.") from e
    if not allowed(path):
        raise LocalError(f"볼 수 없는 경로입니다: {text.strip()} (허용한 폴더 밖이거나, 숨김 · 비밀 파일 · 이용자 자료 폴더)")
    return path


def show(path: Path) -> str:
    """화면에 보일 경로 (local.root 에서 시작)."""
    rel = path.relative_to(root())
    return str(rel) if rel.parts else "."


def read_text(path: Path) -> str:
    """글 파일을 읽는다 (줄바꿈 문자는 그대로 둔다).

    Raises:
        LocalError: 없거나, 너무 크거나, 글 파일이 아닐 때.
    """
    if not path.is_file():
        raise LocalError(f"파일이 없습니다: {show(path)}")
    try:
        if path.stat().st_size > MAX_BYTES:
            raise LocalError(f"파일이 너무 큽니다 ({path.stat().st_size:,}바이트). {MAX_BYTES:,}바이트까지 읽습니다.")
        data = path.read_bytes()
        if b"\0" in data:
            raise LocalError(f"글 파일이 아닙니다: {show(path)}")
        return data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise LocalError(f"UTF-8 글 파일이 아닙니다: {show(path)}") from e
    except OSError as e:
        raise LocalError(f"파일을 읽지 못했습니다: {e.strerror}") from e


def listing(folder: Path) -> str:
    """모델에게 주는 폴더 목록 (폴더 먼저, 볼 수 없는 것은 뺀다)."""
    try:
        items = [p for p in folder.iterdir() if allowed(p.resolve())]
    except OSError as e:
        raise LocalError(f"폴더를 열지 못했습니다: {e.strerror}") from e
    items.sort(key=lambda p: (not p.is_dir(), p.name.lower()))
    lines = [f"{p.name}/" if p.is_dir() else f"{p.name}  ({p.stat().st_size:,}바이트)" for p in items[:LIST_MAX]]
    if len(items) > LIST_MAX:
        lines.append(f"… 그 밖에 {len(items) - LIST_MAX}개")
    return "\n".join(lines) or "(비어 있습니다)"


def ls(folder: Path) -> str:
    """/file 이 화면에 보여 주는 폴더 목록 : 'ls -lha' 의 출력 그대로.

    숨김 파일처럼 열 수 없는 것도 이름은 보인다 (여는 것은 resolve 가 막는다). 모델에게는 주지 않는다.
    """
    try:
        done = subprocess.run(["/bin/ls", "-lha", str(folder)], capture_output=True, timeout=10, check=False,
                              env={"LC_ALL": "C"})             # C : 터미널에서처럼 . 과 .. 이 맨 앞에 온다
    except (OSError, subprocess.TimeoutExpired) as e:
        raise LocalError("폴더를 열지 못했습니다.") from e
    if done.returncode and not done.stdout:
        raise LocalError("폴더를 열지 못했습니다.")
    lines = unicodedata.normalize("NFC", done.stdout.decode("utf-8", "replace")).splitlines()     # 맥의 한글 이름은 자모가 나뉘어 있다
    if len(lines) > LIST_MAX:
        lines[LIST_MAX:] = [f"… 그 밖에 {len(lines) - LIST_MAX}개"]
    return "\n".join(lines)


def walk(folder: Path) -> Iterator[Path]:
    """folder 아래의 볼 수 있는 파일을 차례로 낸다 (SCAN_MAX 개까지)."""
    seen = 0
    for here, folders, files in os.walk(folder):
        folders[:] = sorted(f for f in folders if allowed(Path(here, f)) and not Path(here, f).is_symlink())
        for name in sorted(files):
            path = Path(here, name)
            if path.is_symlink() or not allowed(path):
                continue
            yield path
            seen += 1
            if seen >= SCAN_MAX:
                return


def find_files(name: str, folder: Path) -> list[str]:
    """이름에 name 이 든 파일을 찾는다 (대소문자 무시)."""
    want = name.strip().lower()
    if not want:
        return []
    found = []
    for path in walk(folder):
        if want in path.name.lower():
            found.append(show(path))
            if len(found) >= FOUND_MAX:
                break
    return found


def view(text: str) -> dict:
    """/file 명령 : 폴더면 'ls -lha' 의 목록, 파일이면 내용.

    Args:
        text: '경로' 또는 '경로 시작줄' 또는 '경로 시작줄-끝줄'.

    Returns:
        {title, text, note} : 제목(경로), 보여 줄 글, 아래에 붙일 안내.
        파일이면 before 도 있다 : 보여 줄 부분 앞의 줄들 (화면이 색을 맞게 입히는 데 쓴다).

    Raises:
        LocalError: 볼 수 없거나 없을 때.
    """
    start, end = 1, None
    text = text.strip()
    if match := re.fullmatch(r"(.*?)\s+(\d+)(?:-(\d+))?", text):
        if not resolve_exists(text):                    # 이름 끝이 숫자인 파일이 아닐 때만 줄 번호로 본다
            text, start = match[1], max(int(match[2]), 1)
            end = int(match[3]) if match[3] else None
    path = resolve(text)
    if path.is_dir():
        return {"title": f"{show(path)}/", "text": ls(path), "note": ""}
    if not path.exists():
        found = find_files(path.name, root())
        if not found:
            raise LocalError(f"파일이 없습니다: {text}")
        return {"title": f"'{path.name}' 이(가) 든 파일", "text": "\n".join(found), "note": "/file 뒤에 위 경로를 써 주세요."}
    lines = read_text(path).splitlines()
    end = min(end or start + VIEW_LINES - 1, start + VIEW_LINES - 1, len(lines))
    note = ""
    if start > 1 or end < len(lines):
        note = f"전체 {len(lines)}줄 중 {start}~{end}줄."
        if end < len(lines):
            note += f" 이어 보기: /file {show(path)} {end + 1}"
    return {"title": show(path), "text": "\n".join(lines[start - 1:end]), "note": note,
            "before": "\n".join(lines[:start - 1])}


def resolve_exists(text: str) -> bool:
    try:
        return resolve(text).exists()
    except LocalError:
        return False


def problem(path: Path, old: str | None, new: str) -> str:
    """고친 내용에 형식 오류가 있는지 본다. 원래부터 틀린 파일은 막지 않는다.

    파이썬 파일은 저장하면 챗봇 서버가 다시 뜨므로, 틀린 채로 저장하면 서비스가 멈춘다.

    Returns:
        오류 설명. 괜찮으면 빈 글.
    """
    suffix = path.suffix.lower()
    if suffix not in (".py", ".json"):
        return ""

    def error(source: str) -> str:
        try:
            if suffix == ".py":
                compile(source, str(path), "exec", dont_inherit=True)
            else:
                json.loads(source)
        except (SyntaxError, ValueError) as e:
            return f"{type(e).__name__}: {e}"
        return ""

    if found := error(new):
        return "" if old is not None and error(old) else f"문법 오류가 생깁니다. {found}"
    if suffix == ".py" and path.is_relative_to(BASE_DIR) and (ruff := shutil.which("ruff")):
        done = subprocess.run([ruff, "check", "--no-cache", "--select", "E9,F63,F7,F82", "--stdin-filename", str(path), "-"],
                              input=new, capture_output=True, text=True, timeout=30, cwd=BASE_DIR)
        if done.returncode == 1:
            return "챗봇 코드에 오류가 생깁니다.\n" + done.stdout[:1500]
    return ""


def diff_text(name: str, old: str | None, new: str) -> str:
    lines = difflib.unified_diff((old or "").splitlines(), new.splitlines(), name, name, lineterm="", n=3)
    return "\n".join(lines)


@dataclass
class Change:
    """파일 하나의 수정. 소유자가 '적용'을 눌러야 저장한다."""
    path: Path
    old: str | None          # 고치기 전 내용 (None = 새 파일)
    new: str
    id: str = ""
    applied: bool = False
    backup: str = ""

    def public(self) -> dict:
        """화면에 보낼 모양. before · after 는 파일 전체 : 화면이 색을 맞게 입히는 데 쓴다 (길면 비운다)."""
        old, new = self.old or "", self.new
        if len(old) + len(new) > PAINT_CHARS:
            old = new = ""
        return {"id": self.id, "path": show(self.path), "new": self.old is None,
                "diff": diff_text(show(self.path), self.old, self.new), "live": self.path.is_relative_to(BASE_DIR),
                "before": old, "after": new}


class Changes:
    """적용 · 되돌리기를 기다리는 수정들 (메모리에만 있어 서버가 다시 뜨면 사라진다)."""

    def __init__(self) -> None:
        self.items: dict[str, Change] = {}

    def add(self, change: Change) -> Change:
        change.id = uuid.uuid4().hex
        self.items[change.id] = change
        while len(self.items) > CHANGES_MAX:
            del self.items[next(iter(self.items))]
        return change

    def get(self, change_id: str) -> Change:
        if change := self.items.get(change_id):
            return change
        raise LocalError("이 수정은 더 이상 남아 있지 않습니다 (서버가 다시 시작되었을 수 있습니다). 다시 요청해 주세요.")

    def apply(self, change_id: str) -> str:
        """수정을 파일에 저장한다. 고치기 전의 파일은 backups/ 에 남긴다.

        Returns:
            알려 줄 글.

        Raises:
            LocalError: 그 사이에 파일이 바뀌었거나, 저장하지 못할 때.
        """
        change = self.get(change_id)
        if change.applied:
            raise LocalError("이미 적용했습니다.")
        path = resolve(str(change.path))
        if (read_text(path) if path.exists() else None) != change.old:
            raise LocalError("그 사이에 파일이 바뀌었습니다. 다시 요청해 주세요.")
        if found := problem(path, change.old, change.new):
            raise LocalError(found)
        try:
            if change.old is not None:
                BACKUP_DIR.mkdir(exist_ok=True)
                backup = BACKUP_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{change.id[:6]}-{path.name}.bak"
                shutil.copy2(path, backup)
                change.backup = str(backup.relative_to(BASE_DIR))
            write(path, change.new)
        except OSError as e:
            raise LocalError(f"저장하지 못했습니다: {e.strerror}") from e
        change.applied = True
        return "저장했습니다." + (f" 고치기 전 파일: {change.backup}" if change.backup else "")

    def undo(self, change_id: str) -> str:
        """적용한 수정을 되돌린다. 적용한 뒤 파일이 또 바뀌었으면 건드리지 않는다."""
        change = self.get(change_id)
        if not change.applied:
            raise LocalError("아직 적용하지 않았습니다.")
        path = resolve(str(change.path))
        if not path.is_file() or read_text(path) != change.new:
            raise LocalError("적용한 뒤에 파일이 또 바뀌어 되돌리지 않았습니다.")
        try:
            if change.old is None:
                path.unlink()
            else:
                write(path, change.old)
        except OSError as e:
            raise LocalError(f"되돌리지 못했습니다: {e.strerror}") from e
        change.applied = False
        return "되돌렸습니다."


def write(path: Path, text: str) -> None:
    """옆에 임시 파일을 쓰고 한 번에 바꿔치기한다 (반만 저장된 .py 로 서버가 뜨지 않게)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        temp.write_bytes(text.encode("utf-8"))
        if path.exists():
            shutil.copymode(path, temp)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


changes = Changes()


# ── 검사와 시험 ───────────────────────────────────────────────
def run_checks() -> tuple[str, bool]:
    """이 챗봇 프로젝트의 저장된 파일에 Ruff 와 시험을 돌린다.

    정해 둔 두 명령만 실행한다. 시험은 저장된 코드를 실제로 실행하므로, '적용'하지 않은 수정은 넣지 않는다.
    비밀 값이 든 환경변수는 넘기지 않고, 실제 DB 에도 닿지 않게 한다.

    Returns:
        (결과 글, 모두 통과했는지).
    """
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "TMPDIR") if key in os.environ}
    env |= {"PYTHONUTF8": "1", "DATABASE_URL": "postgresql:///no_such_db"}

    def command(args: list[str]) -> tuple[str, bool]:
        try:
            done = subprocess.run(args, capture_output=True, text=True, timeout=CHECK_TIMEOUT, cwd=BASE_DIR, env=env)
        except subprocess.TimeoutExpired:
            return f"{CHECK_TIMEOUT}초 안에 끝나지 않아 멈췄습니다.", False
        except OSError as e:
            return f"실행하지 못했습니다: {e.strerror}", False
        return (done.stdout + done.stderr).strip(), done.returncode == 0

    if ruff := shutil.which("ruff"):
        lint, lint_ok = command([ruff, "check", "--no-cache", "--select", "E9,F", "."])
    else:
        lint, lint_ok = "Ruff 를 찾지 못했습니다.", False
    tests, tests_ok = command([sys.executable, "-m", "unittest"])
    if tests_ok:                                       # 통과하면 '몇 개를 돌렸는지' 만
        tests = "\n".join(line for line in tests.splitlines() if line.startswith(("Ran ", "OK")))
    report = (f"[Ruff] {'통과' if lint_ok else '실패'}\n{lint[-CHECK_OUTPUT:]}\n\n"
              f"[시험] {'통과' if tests_ok else '실패'}\n{tests[-CHECK_OUTPUT:]}")
    return report, lint_ok and tests_ok


# ── 모델이 쓰는 도구 ──────────────────────────────────────────
def tool(name: str, description: str, /, **params: str) -> dict:
    """Ollama 에 넘길 도구 정의. 인자 이름이 _line 으로 끝나면 정수, 그 밖에는 글."""
    properties = {key: {"type": "integer" if key.endswith("_line") else "string", "description": text}
                  for key, text in params.items()}
    required = [key for key in params if not key.endswith("_line")]
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required}}}


TOOLS = [
    tool("list_files", "폴더 안의 파일과 폴더 목록을 본다.", path="폴더 경로 (작업 폴더 기준, 작업 폴더는 '.')"),
    tool("find_files", "이름에 어떤 글자가 든 파일을 작업 폴더 아래에서 찾는다.", name="파일 이름의 일부"),
    tool("search_text", "파일 내용에서 글자를 찾는다. '경로:줄: 내용'을 돌려준다.",
         query="찾을 글자 (대소문자 무시)", path="찾을 폴더나 파일 (작업 폴더 전체는 '.')"),
    tool("read_file", "파일 내용을 읽는다.", path="파일 경로", start_line="시작 줄 (처음부터면 생략)",
         end_line="끝 줄 (생략 가능)"),
    tool("edit_file", "파일에서 한 부분을 바꾼다. old_text 는 파일에 딱 한 번 있어야 한다. 소유자가 '적용'을 눌러야 저장된다.",
         path="파일 경로", old_text="지금 파일에 있는 그대로의 글", new_text="바꿀 글"),
    tool("write_file", "새 파일을 만들거나 파일 전체를 새 내용으로 바꾼다. 소유자가 '적용'을 눌러야 저장된다.",
         path="파일 경로", content="파일 전체 내용"),
]
CHECK_TOOL = tool("run_checks", "이 챗봇 프로젝트에 Ruff 검사와 시험을 돌린다. 저장된 파일만 보며, "
                  "'적용'하지 않은 수정은 들어가지 않는다.")


class Workspace:
    """질문 하나 동안의 파일 도구. 고친 내용은 모아 두었다가 끝에 '적용 대기'로 내놓는다."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.drafts: dict[Path, Change] = {}           # 이번 답변에서 고친 파일
        self.checkable = folder.is_relative_to(BASE_DIR)          # 검사는 이 챗봇 프로젝트에서만
        self.tools = [*TOOLS, CHECK_TOOL] if self.checkable else TOOLS

    def current(self, path: Path) -> str:
        """지금 내용 (이번 답변에서 고쳤으면 고친 내용)."""
        return self.drafts[path].new if path in self.drafts else read_text(path)

    def call(self, name: str, args: dict) -> tuple[str, bool]:
        """도구 하나를 실행한다.

        Returns:
            (모델에게 줄 글, 실패했는지).
        """
        handler = {"list_files": self.list_files, "find_files": self.find, "search_text": self.search,
                   "read_file": self.read, "edit_file": self.edit, "write_file": self.create,
                   "run_checks": self.check}.get(name)
        if handler is None:
            return f"없는 도구입니다: {name}", True
        try:
            return handler(**args), False
        except LocalError as e:
            return str(e), True
        except (TypeError, ValueError, AttributeError):
            return "도구의 인자가 올바르지 않습니다.", True

    def check(self) -> str:
        if not self.checkable:
            raise LocalError("검사와 시험은 이 챗봇 프로젝트 폴더에서만 할 수 있습니다.")
        report, passed = run_checks()
        if self.drafts:
            report += "\n\n이번 답변에서 만든 수정은 아직 '적용' 전이라 이 결과에 들어 있지 않습니다."
        if not passed:
            raise LocalError(report)
        return report

    def list_files(self, path: str = ".") -> str:
        folder = resolve(path, self.folder)
        if not folder.is_dir():
            raise LocalError(f"폴더가 아닙니다: {path}")
        return listing(folder)

    def find(self, name: str) -> str:
        found = find_files(name, self.folder)
        return "\n".join(os.path.relpath(root() / f, self.folder) for f in found) or "찾은 파일이 없습니다."

    def search(self, query: str, path: str = ".") -> str:
        want = query.lower()
        if not want:
            raise LocalError("찾을 글자를 적어 주세요.")
        start = resolve(path, self.folder)
        found = []
        for file in [start] if start.is_file() else walk(start):
            try:
                lines = self.current(file).splitlines()
            except LocalError:
                continue
            for n, line in enumerate(lines, 1):
                if want in line.lower():
                    found.append(f"{os.path.relpath(file, self.folder)}:{n}: {line.strip()[:200]}")
                    if len(found) >= FOUND_MAX:
                        return "\n".join(found) + "\n… 더 있습니다. 폴더를 좁혀 주세요."
        return "\n".join(found) or "찾지 못했습니다."

    def read(self, path: str, start_line: int = 1, end_line: int = 0) -> str:
        lines = self.current(resolve(path, self.folder)).splitlines()
        start, stop = max(int(start_line or 1), 1), int(end_line or 0) or len(lines)
        out, size = [], 0
        for n in range(start, min(stop, len(lines)) + 1):
            size += len(lines[n - 1]) + 1
            if size > READ_CHARS and out:
                return "\n".join(out) + f"\n… 전체 {len(lines)}줄. 이어 읽으려면 start_line={n}"
            out.append(lines[n - 1][:READ_CHARS])
        return "\n".join(out) or "(내용이 없습니다)"

    def edit(self, path: str, old_text: str, new_text: str) -> str:
        file = resolve(path, self.folder)
        text = self.current(file)
        if "\r\n" in text:                              # 윈도우 줄바꿈 파일은 모델의 글도 맞춘다
            old_text, new_text = (t.replace("\r\n", "\n").replace("\n", "\r\n") for t in (old_text, new_text))
        count = text.count(old_text) if old_text else 0
        if count != 1:
            raise LocalError(f"old_text 가 파일에 {count}번 있습니다. 딱 한 번 있는 글을 앞뒤 줄까지 넣어 주세요.")
        return self.stage(file, text.replace(old_text, new_text, 1))

    def create(self, path: str, content: str) -> str:
        file = resolve(path, self.folder)
        if file.is_dir():
            raise LocalError("폴더에는 쓸 수 없습니다.")
        if file.exists():
            self.current(file)                          # 글 파일이 아니면 덮어쓰지 않는다
        if not isinstance(content, str) or len(content.encode()) > MAX_BYTES:
            raise LocalError("내용이 올바르지 않거나 너무 큽니다.")
        return self.stage(file, content)

    def stage(self, path: Path, new: str) -> str:
        """고친 내용을 모아 둔다 (아직 저장하지 않는다)."""
        draft = self.drafts.get(path)
        old = draft.old if draft else read_text(path) if path.exists() else None
        if found := problem(path, old, new):
            raise LocalError(found)
        self.drafts[path] = Change(path, old, new)
        return (f"{os.path.relpath(path, self.folder)} 의 수정을 준비했습니다. 아직 저장하지 않았습니다. "
                "소유자가 화면에서 '적용'을 눌러야 저장됩니다.")

    def finish(self) -> list[Change]:
        """모아 둔 수정을 '적용 대기'로 올린다 (바뀐 것이 없는 파일은 뺀다)."""
        return [changes.add(draft) for draft in self.drafts.values() if draft.new != draft.old]
