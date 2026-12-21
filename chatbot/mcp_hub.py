"""
MCP 서버 관리 : 연결 · 켜짐 판단 · 도구 실행

모델에게 보이는 도구 이름은 '서버__도구' (예: docs__read_document) 이다.
"""

import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack

from mcp import Client, StdioServerParameters   # MCP 클라이언트 (mcp 2.x)

from chatbot.database import db
from chatbot.log import log
from chatbot.schema import ChatRequest
from chatbot.tool_result import ToolOutput, convert_result
from config import BASE_DIR, CONFIG, USER_META_KEY, McpServerConfig, load_mcp_servers, tool_full_name

AGENT = CONFIG.agent

# config.json 값을 덮어쓰는 환경변수. 이 앱의 MCP 서버({python} 으로 띄우는 것)에도 넘겨 같은 값을 쓰게 한다
CONFIG_ENV_VARS = ("OLLAMA_URL", "MODEL", "DATABASE_URL")


def server_params(cfg: McpServerConfig) -> StdioServerParameters:
    """mcp_servers.json 의 항목 → 실행 방법.  {python} · {base} 를 실제 값으로 바꾼다."""
    def fill(s: str) -> str:
        return s.replace("{python}", sys.executable).replace("{base}", str(BASE_DIR))

    env = dict(cfg.env or {})
    if cfg.command == "{python}":           # 이 앱의 서버 : 설정 덮어쓰기 환경변수도 같이 넘긴다
        env |= {k: os.environ[k] for k in CONFIG_ENV_VARS if k in os.environ}
    return StdioServerParameters(command=fill(cfg.command), args=[fill(a) for a in cfg.args],
                                 env=env or None, cwd=str(BASE_DIR))


class McpHub:
    def __init__(self, servers: dict[str, McpServerConfig]):
        self.servers = servers                          # 서버 이름 → 설정 (mcp_servers.json 순서)
        self.clients: dict[str, Client] = {}            # 서버 이름 → 연결된 클라이언트
        self.routes: dict[str, tuple[str, str]] = {}    # 모델에게 보인 도구 이름 → (서버 이름, 원래 도구 이름)
        self.tools: list[dict] = []                     # Ollama "tools" 형식의 전체 도구 목록

    # ── 연결 ─────────────────────────────────────────────────
    async def connect(self, stack: AsyncExitStack) -> None:
        """모든 서버에 연결하고 도구 목록을 모은다. 연결은 stack 이 닫힐 때 함께 닫힌다.

        MCP 도구 정의(name, description, input_schema)는 JSON Schema 라서
        Ollama 형식으로 거의 그대로 옮겨 담을 수 있다.  이것이 'MCP 를 붙인다'의 핵심이다."""
        for sname, cfg in self.servers.items():
            # 서버마다 따로 묶어 둔다 → 실패하거나 시간이 넘은 서버는 바로 닫고(프로세스 종료), 성공한 것만 stack 에 맡긴다
            server_stack = AsyncExitStack()
            try:
                async with asyncio.timeout(AGENT.mcp_connect_timeout_sec):   # 응답 없는 서버 하나가 앱 시작을 막지 않게
                    client = await server_stack.enter_async_context(Client(server_params(cfg)))
                    listed = await client.list_tools()
            except Exception as e:                       # 서버 하나가 실패해도 나머지는 계속
                reason = f"{AGENT.mcp_connect_timeout_sec:g}초 안에 응답 없음" if isinstance(e, TimeoutError) else repr(e)
                log(f"[MCP] '{sname}' 연결 실패: {reason}")
                await close_quietly(server_stack)
                continue
            stack.push_async_callback(server_stack.aclose)

            self.clients[sname] = client
            for t in listed.tools:
                fname = tool_full_name(sname, t.name)
                self.routes[fname] = (sname, t.name)
                self.tools.append({
                    "type": "function",
                    "function": {
                        "name": fname,
                        "description": t.description or "",
                        "parameters": t.input_schema or {"type": "object", "properties": {}},
                    },
                })
            log(f"[MCP] '{sname}' 연결됨: {[t.name for t in listed.tools]}")

    def clear(self) -> None:
        self.clients.clear()
        self.routes.clear()
        self.tools.clear()

    # ── 켜짐 판단 ─────────────────────────────────────────────
    def available(self, sname: str) -> bool:
        """쓸 수 있는 상태인지 : 서버가 연결됐고, DB 가 필요한 서버면 DB 도 연결돼 있어야 한다."""
        return sname in self.clients and (self.servers[sname].requires != "db" or db.available)

    def active(self, sname: str, req: ChatRequest) -> bool:
        """이 요청에서 서버의 도구를 쓸지.  스위치가 없거나 도구를 숨기지 않는 스위치면 늘 켜짐, 아니면 화면 값을 따른다."""
        if not self.available(sname):
            return False
        switch = self.servers[sname].switch
        return switch is None or not switch.hides_tools or self.switch_on(sname, req)

    def switch_on(self, sname: str, req: ChatRequest) -> bool:
        """화면 스위치가 켜져 있는지 (스위치가 없거나 쓸 수 없는 서버면 False)."""
        switch = self.servers[sname].switch
        return bool(switch) and self.available(sname) and bool(req.switches.get(sname, switch.default))

    def tool_enabled(self, name: str, req: ChatRequest) -> bool:
        route = self.routes.get(name)
        return bool(route) and name not in AGENT.blocked_tools and self.active(route[0], req)

    def enabled_tools(self, req: ChatRequest, used: list[str] = ()) -> list[dict]:
        """모델에게 보여 줄 도구. 꺼진 도구와, 이번 답변에서 횟수를 다 쓴 도구(used 로 셈)는 뺀다."""
        names = ((t, t["function"]["name"]) for t in self.tools)
        return [t for t, name in names if self.tool_enabled(name, req) and not limit_reached(name, used)]

    def slider_value(self, sname: str, req: ChatRequest) -> int | None:
        """서버 스위치에 달린 슬라이더 값 (min~max 로 맞춤). 슬라이더가 없으면 None."""
        switch = self.servers[sname].switch
        if not switch or not switch.slider:
            return None
        return switch.slider.clamp(req.sliders.get(sname))

    def screen_switches(self) -> list[dict]:
        """화면이 스위치를 그릴 때 쓰는 목록 (mcp_servers.json 의 switch 가 있는 서버들)."""
        out = []
        for sname, cfg in self.servers.items():
            if not (sw := cfg.switch):
                continue
            out.append({
                "id": sname, "label": sw.label, "placement": sw.placement, "default": sw.default,
                "title": sw.title, "card_title": sw.card_title or sw.label, "description": sw.description or sw.label,
                "requires": cfg.requires, "available": self.available(sname),
                "slider": sw.slider.model_dump(include={"label", "min", "max", "default"}) if sw.slider else None,
            })
        return out

    # ── 실행 ─────────────────────────────────────────────────
    async def call(self, name: str, args, req: ChatRequest, user_id: str, used: list[str] = ()) -> ToolOutput:
        """모델이 요청한 도구를 실행한다.
        오류도 예외로 터뜨리지 않고 글로 돌려준다 → 모델이 오류를 읽고 다른 방법을 시도할 수 있다."""
        # ① 쓸 수 있는 도구인지 확인 (꺼진 도구를 모델이 지어내서 부르는 경우도 막는다)
        if name not in self.routes:
            return ToolOutput(f"'{name}' 라는 도구는 없습니다. 사용 가능: "
                              f"{[t['function']['name'] for t in self.enabled_tools(req, used)]}", error=True)
        if name in AGENT.blocked_tools:
            return ToolOutput(f"'{name}' 도구는 관리자가 막아 두었습니다.", error=True)
        if not self.tool_enabled(name, req):
            return ToolOutput(f"'{name}' 도구는 지금 꺼져 있습니다 (화면의 스위치로 켤 수 있음).", error=True)
        if limit_reached(name, used):
            return ToolOutput(f"'{name}' 도구는 이번 답변에서 이미 {AGENT.tool_limits[name]}번 써서 더 쓸 수 없습니다. "
                              "지금까지 얻은 결과로 답하세요.", error=True)
        sname, tname = self.routes[name]

        # ② 인자 정리
        args = parse_args(args)
        if args is None:
            return ToolOutput("도구 인자가 올바른 JSON 객체가 아닙니다.", error=True)
        switch = self.servers[sname].switch
        if switch and switch.slider and tname == switch.slider.tool:   # 슬라이더에 묶인 인자는 화면 값으로 고정
            args[switch.slider.arg] = self.slider_value(sname, req)

        # ③ 실행 (결과에 든 리소스 링크를 읽어 오는 시간까지 합쳐 제한한다)
        #    누구의 요청인지는 인자가 아니라 meta 로 알린다 → 모델이 보거나 바꿀 수 없다. 외부 서버에는 보내지 않는다
        client = self.clients[sname]
        meta = {USER_META_KEY: user_id} if self.servers[sname].command == "{python}" else None
        try:
            async with asyncio.timeout(AGENT.tool_timeout_sec):
                return await convert_result(client, await client.call_tool(tname, args, meta=meta), user_id)
        except TimeoutError:
            log(f"[MCP] '{name}' 시간 초과 ({AGENT.tool_timeout_sec:g}초)")
            return ToolOutput(f"'{name}' 도구가 {AGENT.tool_timeout_sec:g}초 안에 끝나지 않아 멈췄습니다.", error=True)
        except Exception as e:
            return ToolOutput(f"도구 실행 중 오류: {e!r}", error=True)


def parse_args(args) -> dict | None:
    """모델이 준 도구 인자 → dict. 객체(dict)가 아니면 None. 일부 모델은 JSON 문자열로 준다."""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return None
    if args is None:
        return {}
    return dict(args) if isinstance(args, dict) else None


async def close_quietly(stack: AsyncExitStack, timeout: float = 10) -> None:
    """실패한 서버의 연결을 닫는다. 닫다가 나는 오류나 멈춤은 앱 시작을 막지 않도록 무시한다."""
    try:
        async with asyncio.timeout(timeout):
            await stack.aclose()
    except Exception as e:
        log(f"[MCP] 실패한 연결 정리 중 오류 (무시): {e!r}")


def limit_reached(name: str, used: list[str]) -> bool:
    """이번 답변에서 config.json 의 agent.tool_limits 에 적힌 횟수를 다 썼는지. 안 적힌 도구는 제한이 없다."""
    limit = AGENT.tool_limits.get(name)
    return limit is not None and used.count(name) >= limit


hub = McpHub(load_mcp_servers())      # 앱 전체가 함께 쓰는 하나 (agent_main.py 의 lifespan 이 연결하고 닫는다)
