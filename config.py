"""
설정 불러오기 : config.json (앱 설정) · mcp_servers.json (MCP 서버 목록)
======================================================================

- 이 모듈이 처음 import 될 때 config.json 을 한 번만 읽어 CONFIG 에 담는다.
  agent_main.py · chatbot/*.py 와 mcp_servers/*.py (자식 프로세스) 가 모두 이것을 import 해서 같은 값을 쓴다.
- mcp_servers.json 은 chatbot/mcp_hub.py 만 필요하므로 load_mcp_servers() 를 불렀을 때 읽는다.
- pydantic 으로 검사한다 : 모르는 키(오타)나 잘못된 타입이 있으면 서버가 켜질 때 바로 오류가 난다.
- '_' 로 시작하는 키는 설명(주석)용이라 검사 전에 지운다.
- 환경변수가 있으면 파일 값보다 우선 : OLLAMA_URL · MODEL · DATABASE_URL
"""

import json
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

BASE_DIR = Path(__file__).parent
CONFIG_FILE = BASE_DIR / "config.json"
MCP_SERVERS_FILE = BASE_DIR / "mcp_servers.json"

TOOL_SEP = "__"   # 모델에게 보이는 도구 이름 = 서버 이름 + TOOL_SEP + 도구 이름 (예: docs__read_document)


def tool_full_name(server: str, tool: str) -> str:
    return f"{server}{TOOL_SEP}{tool}"


class _Strict(BaseModel):
    """모르는 키가 있으면 오류 (설정 파일의 오타를 잡는다)."""
    model_config = ConfigDict(extra="forbid")


# ──────────────────────────────────────────────────────────────
# config.json 의 모양
# ──────────────────────────────────────────────────────────────
class OllamaConfig(_Strict):
    url: str
    model: str
    num_ctx: int = Field(gt=0)                    # 모델 컨텍스트 크기 (토큰)
    max_history_tokens: int = Field(gt=0)         # 그중 대화 기록에 쓸 토큰
    ascii_chars_per_token: float = Field(4, gt=0)
    non_ascii_tokens_per_char: float = Field(1.0, gt=0)
    image_tokens: int = Field(550, ge=0)
    answer_tokens: int = Field(4096, gt=0)        # 답변(추론 포함) 몫으로 비워 둘 토큰
    read_timeout_sec: float = Field(300, gt=0)    # 이 시간 동안 아무 조각도 안 오면 멈춘 것으로 본다

    @model_validator(mode="after")
    def _history_fits(self):
        if self.max_history_tokens + self.answer_tokens >= self.num_ctx:
            raise ValueError("max_history_tokens + answer_tokens 는 num_ctx 보다 작아야 합니다 (나머지가 시스템 프롬프트 · 도구 설명 몫)")
        return self


class AgentConfig(_Strict):
    max_steps: int = Field(gt=0)
    max_tool_chars: int = Field(gt=0)
    tool_preview_chars: int = Field(gt=0)
    max_tool_images: int = Field(default=4, ge=0)
    reflect: bool = False
    check_tool_chars: int = Field(default=3000, gt=0)
    blocked_tools: list[str] = []
    tool_limits: dict[str, int] = {}              # 도구 전체 이름 → 한 답변에서 부를 수 있는 최대 횟수
    tool_timeout_sec: float = Field(default=60, gt=0)


class UploadConfig(_Strict):
    dir: str
    doc_ext: list[str]
    max_mb: int = Field(gt=0)
    attach_mark: str

    @property
    def path(self) -> Path:
        return BASE_DIR / self.dir

    @property
    def max_bytes(self) -> int:
        return self.max_mb * 1024 * 1024


class DatabaseConfig(_Strict):
    url: str
    memory_messages: int = Field(ge=0)
    memory_msg_chars: int = Field(gt=0)


class NotesToolConfig(_Strict):
    dir: str
    ext: list[str]

    @property
    def path(self) -> Path:
        return BASE_DIR / self.dir


class DocsToolConfig(_Strict):
    chunk_chars: int = Field(gt=0)


class WebToolConfig(_Strict):
    max_results: int = Field(gt=0)
    time_budget: float = Field(gt=0)
    retry_pause: float = Field(ge=0)
    request_timeout: int = Field(gt=0)
    attempts: list[tuple[str, str | None]]


class HistoryToolConfig(_Strict):
    max_limit: int = Field(gt=0)
    max_words: int = Field(gt=0)
    msg_chars: int = Field(gt=0)


class ToolsConfig(_Strict):
    notes: NotesToolConfig
    docs: DocsToolConfig
    web: WebToolConfig
    history: HistoryToolConfig


class PromptsConfig(_Strict):
    system: list[str]
    system_tail: list[str] = []
    empty_retry: str = "위 도구 결과를 바탕으로 사용자의 질문에 이어서 답하세요."
    check: list[str]
    check_retry: str


class AppConfig(_Strict):
    ollama: OllamaConfig
    agent: AgentConfig
    upload: UploadConfig
    database: DatabaseConfig
    tools: ToolsConfig
    prompts: PromptsConfig


# ──────────────────────────────────────────────────────────────
# mcp_servers.json 의 모양
# ──────────────────────────────────────────────────────────────
class SliderConfig(_Strict):
    tool: str            # 값을 고정할 도구 (서버 안의 짧은 이름)
    arg: str             # 그 도구의 인자 이름
    label: str           # 화면 문구. {n} = 현재 값
    min: int
    max: int
    default: int

    @model_validator(mode="after")
    def _range(self):
        if not self.min <= self.default <= self.max:
            raise ValueError("slider 는 min <= default <= max 여야 합니다")
        return self

    def clamp(self, value: int | None) -> int:
        return self.default if value is None else max(self.min, min(int(value), self.max))


class SwitchConfig(_Strict):
    label: str
    placement: Literal["toolbar", "welcome"]
    default: bool = False
    title: str = ""
    card_title: str = ""
    description: str = ""
    slider: SliderConfig | None = None


class McpServerConfig(_Strict):
    enabled: bool = True
    command: str
    args: list[str] = []
    env: dict[str, str] | None = None
    prompt: list[str] = []
    prompt_off: list[str] = []
    requires: Literal["db"] | None = None   # "db" 면 DB 에 연결됐을 때만 쓴다
    inject_memory: bool = False              # true 면 DB 의 최근 대화를 시스템 프롬프트에 넣는다
    switch: SwitchConfig | None = None


class McpServersFile(_Strict):
    servers: dict[str, McpServerConfig]


# ──────────────────────────────────────────────────────────────
# 읽기
# ──────────────────────────────────────────────────────────────
def _strip_comments(data: Any) -> Any:
    """'_' 로 시작하는 키(설명용)를 모든 깊이에서 지운다."""
    if isinstance(data, dict):
        return {k: _strip_comments(v) for k, v in data.items() if not k.startswith("_")}
    if isinstance(data, list):
        return [_strip_comments(v) for v in data]
    return data


def _read_json(path: Path) -> dict:
    try:
        return _strip_comments(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise SystemExit(f"[설정] {path.name} 파일이 없습니다: {path}")
    except json.JSONDecodeError as e:
        raise SystemExit(f"[설정] {path.name} JSON 문법 오류: {e}")


def _load_app_config() -> AppConfig:
    data = _read_json(CONFIG_FILE)
    # 환경변수 우선 (배포 환경마다 다른 값)
    for env, (section, key) in {"OLLAMA_URL": ("ollama", "url"),
                                "MODEL": ("ollama", "model"),
                                "DATABASE_URL": ("database", "url")}.items():
        if os.getenv(env):
            data.setdefault(section, {})[key] = os.environ[env]
    return AppConfig.model_validate(data)


def load_mcp_servers() -> dict[str, McpServerConfig]:
    """mcp_servers.json 에서 enabled 인 서버만 돌려준다 (파일에 적힌 순서 그대로)."""
    servers = McpServersFile.model_validate(_read_json(MCP_SERVERS_FILE)).servers
    for name in servers:
        if TOOL_SEP in name:
            raise SystemExit(f"[설정] 서버 이름 '{name}' 에 '{TOOL_SEP}' 를 쓸 수 없습니다.")
    return {name: s for name, s in servers.items() if s.enabled}


CONFIG: AppConfig = _load_app_config()   # ← import 될 때 한 번만 읽는다
