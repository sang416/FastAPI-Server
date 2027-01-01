"""설정 불러오기 : config.json (앱 설정) · mcp_servers.json (MCP 서버 목록).

- 이 모듈이 처음 import 될 때 config.json 을 한 번만 읽어 CONFIG 에 담는다.
  agent_main.py · chatbot/*.py 와 mcp_servers/*.py (자식 프로세스) 가 모두 이것을 import 해서 같은 값을 쓴다.
- mcp_servers.json 은 chatbot/mcp_hub.py 만 필요하므로 load_mcp_servers() 를 불렀을 때 읽는다.
- pydantic 으로 검사한다 : 모르는 키(오타)나 잘못된 타입이 있으면 서버가 켜질 때 바로 오류가 난다.
- '_' 로 시작하는 키는 설명(주석)용이라 검사 전에 지운다.
- 환경변수가 있으면 파일 값보다 우선 : OLLAMA_URL · MODEL · DATABASE_URL
- 비밀 값(비밀번호 · Google 키)은 config.json 이 아니라 .env 에 둔다 → read_env()
- 사용자마다 나뉘는 폴더(노트 · 첨부)의 위치는 user_folder() 가 정한다
"""

import json
import os
import re
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

BASE_DIR = Path(__file__).parent
CONFIG_FILE = BASE_DIR / "config.json"
MCP_SERVERS_FILE = BASE_DIR / "mcp_servers.json"

TOOL_SEP = "__"   # 모델에게 보이는 도구 이름 = 서버 이름 + TOOL_SEP + 도구 이름 (예: docs__read_document)


def tool_full_name(server: str, tool: str) -> str:
    return f"{server}{TOOL_SEP}{tool}"


# ──────────────────────────────────────────────────────────────
# 비밀 값 · 사용자별 폴더
# ──────────────────────────────────────────────────────────────
def read_env(key: str) -> str:
    """환경변수를 읽고, 없으면 .env 파일의 key=값 을 읽는다. 둘 다 없으면 빈 글."""
    if os.getenv(key):
        return os.environ[key]
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and name.strip() == key:
                return value.strip().strip("\"'")
    return ""


USER_META_KEY = "chatbot/user_id"   # 도구를 부를 때 사용자 id 를 싣는 이름 (mcp_hub.py → mcp_servers/common.py)
DOWNLOAD_SCHEME = "download:///"   # 도구 결과에 이 주소의 링크가 있으면 화면에 내려받기 버튼을 만든다 (mcp_servers/files.py)
OWNER_ID = "owner"   # 소유자의 사용자 id. 로그인 기능이 생기기 전의 대화 · 노트도 소유자의 것이다


def user_folder(base: Path, user_id: str) -> Path:
    """사용자의 파일을 두는 폴더를 돌려준다 (없으면 만든다).

    Args:
        base: 모든 사용자의 폴더가 들어 있는 곳.
        user_id: 사용자 id.

    Returns:
        소유자면 base 바로 아래, 그 밖에는 base/users/<id>.
    """
    if not re.fullmatch(r"[\w-]+", user_id):
        raise ValueError("사용자 id 가 올바르지 않습니다")
    folder = base if user_id == OWNER_ID else base / "users" / user_id
    folder.mkdir(parents=True, exist_ok=True)
    return folder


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
    temperature: float | None = Field(None, ge=0, le=2)   # 없으면 모델의 기본값
    read_timeout_sec: float = Field(300, gt=0)    # 이 시간 동안 아무 조각도 안 오면 멈춘 것으로 본다
    keep_alive_min: int = Field(5, ge=0)          # 마지막으로 쓴 뒤 모델을 메모리에 두는 시간(분)
    num_predict: int = Field(16384, gt=0)         # 모델 호출 한 번에 생성할 최대 토큰 (추론 포함). 같은 말 반복에 빠져도 여기서 끊긴다

    @model_validator(mode="after")
    def _history_fits(self) -> Self:
        if self.max_history_tokens + self.answer_tokens >= self.num_ctx:
            raise ValueError("max_history_tokens + answer_tokens 는 num_ctx 보다 작아야 합니다 (나머지가 시스템 프롬프트 · 도구 설명 몫)")
        if self.num_predict >= self.num_ctx:
            raise ValueError("num_predict 는 num_ctx 보다 작아야 합니다")
        return self


Effort = Literal["none", "low", "medium", "high", "xhigh", "max"]


class ExternalModel(_Strict):
    provider: Literal["openai", "anthropic"]
    model: str
    label: str                                    # 화면에 보일 이름
    usd_input: float = Field(ge=0)                # 100만 토큰의 값 (달러) : 입력 · 캐시된 입력 · 캐시에 쓰는 입력(Claude 만) · 출력
    usd_cached: float = Field(ge=0)
    usd_cache_write: float = Field(0, ge=0)
    usd_output: float = Field(ge=0)
    effort: Effort = "low"                        # 추론 강도
    think_effort: Effort = "medium"               # '추론 과정 보기'를 켰을 때
    context: int = Field(200_000, gt=0)           # 한 번에 보낼 최대 토큰
    max_output_tokens: int = Field(16384, gt=0)
    prompt: list[str] = []                        # 이 모델에게만 주는 안내 (시스템 프롬프트 끝)

    @model_validator(mode="after")
    def _claude_needs_more(self) -> Self:
        if self.provider == "anthropic" and "none" in (self.effort, self.think_effort):
            raise ValueError("Claude 의 effort 에는 none 을 쓸 수 없습니다 (가장 낮은 것은 low)")
        if self.provider == "anthropic" and not self.usd_cache_write:
            raise ValueError("Claude 에는 usd_cache_write 가 있어야 합니다 (없으면 쓴 금액이 적게 잡힙니다)")
        return self


class MonthlyLimit(_Strict):
    """회사마다 한 달(1일~말일)에 쓸 최대 금액(달러). 닿으면 집 모델이 답한다."""
    openai: float = Field(10, ge=0)
    anthropic: float = Field(10, ge=0)


class ExternalConfig(_Strict):
    enabled: bool = False
    monthly_limit_usd: MonthlyLimit = MonthlyLimit()
    spent_since: AwareDatetime | None = None      # 메뉴의 사용 금액을 0 으로 되돌린 시각 (None = 1일부터)
    read_timeout_sec: float = Field(120, gt=0)    # 이 시간 동안 아무 조각도 안 오면 집 모델이 답한다
    models: list[ExternalModel] = []

    @model_validator(mode="after")
    def _names_differ(self) -> Self:
        if len({m.model for m in self.models}) != len(self.models):
            raise ValueError("external.models 에 같은 모델이 두 번 있습니다")
        if any((m.provider == "anthropic") != m.model.startswith("claude") for m in self.models):
            raise ValueError("external.models 의 provider 와 모델 이름이 맞지 않습니다 (쓴 금액을 이름으로 가른다)")
        return self


class AgentConfig(_Strict):
    max_steps: int = Field(gt=0)
    max_tool_chars: int = Field(gt=0)
    tool_preview_chars: int = Field(gt=0)
    max_tool_images: int = Field(default=4, ge=0)
    reflect: bool = False
    auto_check: bool = False                      # 답변 점검이 꺼져 있어도 틀리기 쉬운 답은 점검할지
    quick_check: bool = False                     # 답변마다 하는 1초짜리 거짓말 검사 (도구 없이 단정 · 안 한 일을 했다고 함)
    check_tool_chars: int = Field(default=3000, gt=0)
    blocked_tools: list[str] = []
    tool_limits: dict[str, int] = {}              # 도구 전체 이름 → 한 답변에서 부를 수 있는 최대 횟수
    tool_timeout_sec: float = Field(default=60, gt=0)
    check_timeout_sec: float = Field(default=120, gt=0)        # 답변 점검 · 이미지 시험 한 번에 기다리는 최대 시간
    mcp_connect_timeout_sec: float = Field(default=30, gt=0)   # 앱을 켤 때 MCP 서버 하나에 연결하는 최대 시간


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
    command_timeout_sec: float = Field(10, gt=0)   # 질의 하나가 이 시간 안에 안 끝나면 실패로 본다 (DB 가 멈춰도 챗봇은 계속)


class VoiceConfig(_Strict):
    enabled: bool = True
    stt_model: str = "mlx-community/Qwen3-ASR-1.7B-bf16"
    stt_language: str = "Korean"                  # 받아쓸 언어 (모델마다 적는 법이 다르다 : config.json 의 설명)
    words: list[str] = []                         # 받아쓰기 모델에 미리 알려 줄 낱말 (지명 · 이름 · 전문용어)
    tts_model: str = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit"
    tts_language: str = "Korean"
    ref_audio: str = ""                           # 흉내 낼 목소리 (프로젝트 폴더의 WAV). 없으면 음성 기능만 꺼진다
    open_to_all: bool = False                     # 소유자가 아닌 사용자도 쓸지 (목소리 파일이 실제 사람의 것이면 false)
    ref_text: str = ""                            # 그 소리에서 말한 글을 적은 파일
    temperature: float = Field(0.7, gt=0, le=2)
    speed: float = Field(1.0, ge=0.7, le=1.5)     # 읽는 속도의 처음 값 (화면의 옵션에서 바꾼다)
    volume: float = Field(1.0, ge=1, le=3)        # 읽는 소리 크기의 처음 값 (소리는 화면에서 키운다 : static/js/voice.js)
    max_record_sec: int = Field(120, gt=0)        # 한 번에 녹음하는 최대 시간
    idle_min: float = Field(5, gt=0)              # 이만큼 안 쓰면 모델을 내린다
    timeout_sec: float = Field(60, gt=0)          # 하나를 처리하는 데 기다리는 최대 시간 (모델을 올리는 시간 포함)

    @property
    def ref_words(self) -> str:
        """목소리 파일에서 말한 글을 읽는다. 파일이 없으면 빈 글."""
        path = BASE_DIR / self.ref_text
        return " ".join(path.read_text(encoding="utf-8").split()) if path.is_file() else ""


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
    page_chars: int = Field(6000, gt=0)          # read_page 가 한 번에 돌려주는 글자 수
    excerpt_pages: int = Field(3, ge=0)          # 검색할 때 본문 일부를 붙일 결과 수 (0 이면 붙이지 않는다)
    excerpt_chars: int = Field(1000, gt=0)       # 결과 하나에 붙일 본문 글자 수
    excerpt_seconds: float = Field(3, gt=0)      # 본문을 기다리는 최대 시간(초)


class HistoryToolConfig(_Strict):
    max_limit: int = Field(gt=0)
    max_words: int = Field(gt=0)
    msg_chars: int = Field(gt=0)


class BibleToolConfig(_Strict):
    version: str = "krv"                          # DB 의 번역본 이름 (bible_verses.version)
    version_name: str = "개역한글"                 # 화면 · 답변에 쓰는 이름
    source_url: str = ""                          # 적재 스크립트가 받을 JSON 주소 (mcp_servers/bible_load.py)
    embed_model: str = "qwen3-embedding:4b"       # Ollama 임베딩 모델. 바꾸면 bible_load.py --reembed 로 다시 만든다
    embed_dim: int = Field(2560, gt=0)
    query_instruction: str = "Given a question, retrieve Bible verses that answer or relate to it"
    max_limit: int = Field(30, gt=0)              # search 가 한 번에 돌려주는 최대 구절 수
    max_verses: int = Field(200, gt=0)            # read 가 한 번에 돌려주는 최대 구절 수
    prefix: str = "/bible"                        # 질문을 이것으로 시작하면 성경부터 찾아 답한다 (chatbot/agent.py)
    mode_prompt: list[str] = []                   # prefix 로 물었을 때 시스템 프롬프트에 붙일 말


class InfographicToolConfig(_Strict):
    chrome: str = ""                              # 그림을 찍을 Chrome 의 경로 · 명령. 비우면 흔한 자리에서 찾는다
    max_height: int = Field(4200, gt=0)           # 그림의 최대 세로 길이 (CSS px, 가로는 1080). 넘으면 모델에게 줄이라고 한다
    timeout_sec: float = Field(40, gt=0)          # 그림 한 장을 찍는 데 기다리는 최대 시간
    prefix: str = "/info"                         # 질문을 이것으로 시작하면 인포그래픽도 그린다 (chatbot/agent.py)
    word: str = "인포그래픽"                       # 스위치가 꺼져 있어도 질문에 이 말이 있으면 도구를 쓸 수 있게 한다
    mode_prompt: list[str] = []                   # 스위치 · prefix 로 물었을 때 시스템 프롬프트에 붙일 말
    draw_prompt: list[str] = ["{tool:create_infographic} 도구로 [답변]의 내용을 인포그래픽 한 장으로 그리세요."]   # 답만 나왔을 때 그림만 시키는 말


class PaintToolConfig(_Strict):
    command: str = ""                             # 그림을 그릴 mflux 명령의 경로. 비었거나 없으면 이 도구만 꺼진다
    model: str = "filipstrand/Z-Image-Turbo-mflux-4bit"
    model_dir: str = ""                           # 모델을 받아 둔 폴더 (HF_HOME)
    steps: int = Field(9, gt=0)
    text_command: str = ""                        # 그림에 글자가 들어갈 때 쓸 mflux 명령. 비었거나 없으면 위의 모델로 그린다
    text_model: str = ""                          # 그때 쓸 모델 (이름 또는 받아 둔 폴더)
    text_steps: int = Field(12, gt=0)
    text_args: list[str] = []                     # 그 명령에 더 붙일 옵션
    max_chars: int = Field(2000, gt=0)            # 그릴 내용(prompt)의 최대 글자 수
    timeout_sec: float = Field(150, gt=0)         # 한 장을 그리는 데 기다리는 최대 시간
    words: list[str] = ["그림", "그려"]            # 대화에 이 말이 있을 때만 모델에게 도구를 준다 (chatbot/agent.py)
    mode_prompt: list[str] = []                   # 그때 시스템 프롬프트에 붙일 말 (소유자)
    retry_prompt: list[str] = []                  # 그리지 않고 그렸다고 답했을 때 다시 시키는 말
    others_prompt: list[str] = []                 # 그때 소유자가 아닌 사용자에게 붙일 말


class FilesToolConfig(_Strict):
    dir: str = "downloads"
    max_chars: int = Field(200_000, gt=0)         # 파일 하나에 담는 내용의 최대 글자 수
    keep: int = Field(50, gt=0)                   # 사용자마다 남기는 파일 수

    @property
    def path(self) -> Path:
        return BASE_DIR / self.dir


class ToolsConfig(_Strict):
    notes: NotesToolConfig
    docs: DocsToolConfig
    web: WebToolConfig
    history: HistoryToolConfig
    files: FilesToolConfig = FilesToolConfig()
    bible: BibleToolConfig = BibleToolConfig()
    infographic: InfographicToolConfig = InfographicToolConfig()
    paint: PaintToolConfig = PaintToolConfig()


class PromptsConfig(_Strict):
    system: list[str]
    system_tail: list[str] = []
    think: list[str] = []                         # '추론 과정 보기'를 켰을 때만 맨 끝에 붙는 줄
    empty_retry: str = "위 도구 결과를 바탕으로 사용자의 질문에 이어서 답하세요."
    check: list[str]
    check_retry: str
    quick_check: list[str] = []                   # 거짓말 검사 (agent.quick_check). 비어 있으면 검사하지 않는다
    quick_retry: str = ""


class LocalConfig(_Strict):
    enabled: bool = False
    root: str = "~/python"                        # /file · /remote 로 볼 수 있는 폴더 (이 아래만)
    max_steps: int = Field(20, gt=0)              # 원격 제어 질문 하나에서 모델 호출 최대 횟수
    prompt: list[str] = []                        # 원격 제어 때의 시스템 프롬프트. {folder} = 작업 폴더


class RoomConfig(_Strict):
    show: bool = True                             # 메뉴에 방 온도 · 습도 · 조도를 보여 줄지 (저장과 접근 경보는 상관없다)
    read_sec: int = Field(60, ge=1, le=86400)     # 방 온도 · 습도 · 조도를 새로 읽는 주기
    screen_sec: int = Field(60, ge=1, le=86400)   # 메뉴 화면의 값을 갱신하는 주기
    log_sec: int = Field(60, ge=1, le=86400)      # logs/room.csv 에 쓰는 주기
    alert_log: bool = True                        # 접근 경보를 logs/alert.log 에 쓸지


class AppConfig(_Strict):
    ollama: OllamaConfig
    external: ExternalConfig = ExternalConfig()
    agent: AgentConfig
    upload: UploadConfig
    database: DatabaseConfig
    tools: ToolsConfig
    voice: VoiceConfig = VoiceConfig()
    local: LocalConfig = LocalConfig()
    room: RoomConfig = RoomConfig()
    prompts: PromptsConfig


# ──────────────────────────────────────────────────────────────
# mcp_servers.json 의 모양
# ──────────────────────────────────────────────────────────────
class SwitchConfig(_Strict):
    label: str
    default: bool = False
    title: str = ""
    command: str = ""            # 채팅창에서 켜고 끄는 명령어 (예: web → /web · /web off). 없으면 메뉴에서만 바꾼다
    hides_tools: bool = True     # false 면 꺼도 도구를 숨기지 않는다 (값은 코드가 따로 읽는다 — 예: bible 의 '성경 우선')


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
    timeout_sec: float | None = Field(None, gt=0)   # 이 서버의 도구를 기다리는 최대 시간. 없으면 agent.tool_timeout_sec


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
    """mcp_servers.json 에서 enabled 인 서버만 읽는다 (파일에 적힌 순서 그대로)."""
    servers = McpServersFile.model_validate(_read_json(MCP_SERVERS_FILE)).servers
    for name in servers:
        if TOOL_SEP in name:
            raise SystemExit(f"[설정] 서버 이름 '{name}' 에 '{TOOL_SEP}' 를 쓸 수 없습니다.")
    return {name: s for name, s in servers.items() if s.enabled}


CONFIG: AppConfig = _load_app_config()   # ← import 될 때 한 번만 읽는다
