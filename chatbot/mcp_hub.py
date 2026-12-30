"""MCP 서버 관리 : 연결 · 켜짐 판단 · 도구 실행.

모델에게 보이는 도구 이름은 '서버__도구' (예: docs__read_document) 이다.
쓰던 서버가 죽으면 다음에 그 도구를 부를 때 다시 띄우고 한 번 더 부른다 (reconnect).
"""

import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack

from mcp import Client, MCPError, StdioServerParameters   # MCP 클라이언트 (mcp 2.x)
from mcp_types import CONNECTION_CLOSED

from chatbot.database import db
from chatbot.log import log
from chatbot.schema import ChatRequest
from chatbot.tool_result import ToolOutput, convert_result
from config import BASE_DIR, CONFIG, USER_META_KEY, McpServerConfig, load_mcp_servers, tool_full_name

AGENT = CONFIG.agent

# config.json 값을 덮어쓰는 환경변수. 이 앱의 MCP 서버({python} 으로 띄우는 것)에도 넘겨 같은 값을 쓰게 한다
CONFIG_ENV_VARS = ("OLLAMA_URL", "MODEL", "DATABASE_URL")


def server_params(cfg: McpServerConfig) -> StdioServerParameters:
    """mcp_servers.json 의 항목을 실행 방법으로 바꾼다.

    {python} · {base} 를 실제 값으로 채운다.
    """
    def fill(s: str) -> str:
        return s.replace("{python}", sys.executable).replace("{base}", str(BASE_DIR))

    env = dict(cfg.env or {})
    if cfg.command == "{python}":           # 이 앱의 서버 : 설정 덮어쓰기 환경변수도 같이 넘긴다
        env |= {k: os.environ[k] for k in CONFIG_ENV_VARS if k in os.environ}
    return StdioServerParameters(command=fill(cfg.command), args=[fill(a) for a in cfg.args],
                                 env=env or None, cwd=str(BASE_DIR))


class Connection:
    """MCP 서버 하나와의 연결.

    연결은 연 작업(task)에서만 닫을 수 있어서, 열고 닫는 일을 맡는 작업을 따로 둔다.
    """

    def __init__(self, params: StdioServerParameters) -> None:
        self.params = params
        self.client: Client | None = None
        self.tools: list = []                           # 서버가 알려 준 도구 목록
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None

    async def open(self, timeout: float) -> None:
        """연결하고 도구 목록을 받는다.

        실패하거나 시간이 넘으면 정리하고(프로세스 종료) 그 예외를 그대로 던진다.

        Args:
            timeout: 기다리는 시간(초).
        """
        ready = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._run(ready))
        try:
            async with asyncio.timeout(timeout):
                await ready
        except BaseException:
            await self.close()
            raise

    async def _run(self, ready: asyncio.Future) -> None:
        try:
            async with Client(self.params) as client:
                self.tools = (await client.list_tools()).tools
                self.client = client
                if not ready.done():
                    ready.set_result(None)
                await self._stop.wait()
        except Exception as e:
            if ready.done():
                log(f"[MCP] 연결을 닫다가 난 오류 (무시): {e!r}")
            else:
                ready.set_exception(e)

    async def close(self, timeout: float = 10) -> None:
        """연결을 닫는다.

        Args:
            timeout: 기다리는 시간(초). 닫다가 멈춰도 앱을 막지 않게 그 뒤에는 취소한다.
        """
        self._stop.set()
        if self.client is None:                         # 아직 연결하는 중
            self._task.cancel()
        _, late = await asyncio.wait({self._task}, timeout=timeout)
        for task in late:
            task.cancel()
            await asyncio.wait({task}, timeout=timeout)


class McpHub:
    def __init__(self, servers: dict[str, McpServerConfig]) -> None:
        self.servers = servers                          # 서버 이름 → 설정 (mcp_servers.json 순서)
        self.connections: dict[str, Connection] = {}    # 서버 이름 → 연결
        self.clients: dict[str, Client] = {}            # 서버 이름 → 연결된 클라이언트
        self.routes: dict[str, tuple[str, str]] = {}    # 모델에게 보인 도구 이름 → (서버 이름, 원래 도구 이름)
        self.tools: list[dict] = []                     # Ollama "tools" 형식의 전체 도구 목록
        self.locks: dict[str, asyncio.Lock] = {}        # 서버 이름 → 다시 연결하는 중인지

    # ── 연결 ─────────────────────────────────────────────────
    async def connect(self, stack: AsyncExitStack) -> None:
        """모든 서버에 연결하고 도구 목록을 모은다.

        MCP 도구 정의(name, description, input_schema)는 JSON Schema 라서
        Ollama 형식으로 거의 그대로 옮겨 담을 수 있다. 이것이 'MCP 를 붙인다'의 핵심이다.

        Args:
            stack: 이것이 닫힐 때 연결도 함께 닫힌다.
        """
        stack.push_async_callback(self.disconnect)
        for sname in self.servers:
            try:
                self.use(sname, await self.open(sname))
            except Exception as e:                       # 서버 하나가 실패해도 나머지는 계속
                log(f"[MCP] '{sname}' 연결 실패: {failure(e)}")
                continue
            log(f"[MCP] '{sname}' 연결됨: {[t.name for t in self.connections[sname].tools]}")

    async def open(self, sname: str) -> Connection:
        connection = Connection(server_params(self.servers[sname]))
        await connection.open(AGENT.mcp_connect_timeout_sec)          # 응답 없는 서버 하나가 앱 시작을 막지 않게
        return connection

    def use(self, sname: str, connection: Connection) -> None:
        """이 연결과 그 도구들을 쓴다. 전에 쓰던 연결의 도구는 뺀다."""
        self.connections[sname], self.clients[sname] = connection, connection.client
        self.tools[:] = [t for t in self.tools if self.routes[t["function"]["name"]][0] != sname]
        self.routes = {name: route for name, route in self.routes.items() if route[0] != sname}
        for t in connection.tools:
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
        order = list(self.servers)                       # 다시 연결해도 도구 순서는 그대로 (순서가 바뀌면 프롬프트 캐시를 못 쓴다)
        self.tools.sort(key=lambda t: order.index(self.routes[t["function"]["name"]][0]))

    async def reconnect(self, sname: str, dead: Client) -> bool:
        """끊긴 서버를 다시 띄운다. 실패하면 다음에 부를 때 다시 해 본다.

        Args:
            sname: 서버 이름.
            dead: 끊긴 연결.

        Returns:
            이제 쓸 수 있는지.
        """
        async with self.locks.setdefault(sname, asyncio.Lock()):
            if self.clients.get(sname) is not dead:      # 같은 때에 부른 다른 답변이 이미 다시 연결했다
                return sname in self.clients
            old = self.connections[sname]
            log(f"[MCP] '{sname}' 연결이 끊겨 다시 연결합니다")
            try:
                self.use(sname, await self.open(sname))
            except Exception as e:
                log(f"[MCP] '{sname}' 다시 연결 실패: {failure(e)}")
                return False
            await old.close()
            return True

    async def disconnect(self) -> None:
        await asyncio.gather(*(c.close() for c in self.connections.values()))

    def clear(self) -> None:
        self.connections.clear()
        self.clients.clear()
        self.routes.clear()
        self.tools.clear()
        self.locks.clear()

    # ── 켜짐 판단 ─────────────────────────────────────────────
    def available(self, sname: str) -> bool:
        """쓸 수 있는 상태인지 알아낸다.

        서버가 연결됐고, DB 가 필요한 서버면 DB 도 연결돼 있어야 한다.
        """
        return sname in self.clients and (self.servers[sname].requires != "db" or db.available)

    def active(self, sname: str, req: ChatRequest) -> bool:
        """이 요청에서 서버의 도구를 쓸지 정한다.

        스위치가 없거나 도구를 숨기지 않는 스위치면 늘 켜짐, 아니면 화면 값을 따른다.
        """
        if not self.available(sname):
            return False
        switch = self.servers[sname].switch
        return switch is None or not switch.hides_tools or self.switch_on(sname, req)

    def switch_on(self, sname: str, req: ChatRequest) -> bool:
        """화면 스위치가 켜져 있는지 알아낸다 (스위치가 없거나 쓸 수 없는 서버면 False)."""
        switch = self.servers[sname].switch
        return bool(switch) and self.available(sname) and bool(req.switches.get(sname, switch.default))

    def tool_enabled(self, name: str, req: ChatRequest) -> bool:
        route = self.routes.get(name)
        return bool(route) and name not in AGENT.blocked_tools and self.active(route[0], req)

    def enabled_tools(self, req: ChatRequest, used: list[str] = ()) -> list[dict]:
        """모델에게 보여 줄 도구를 고른다.

        Args:
            req: 화면이 보낸 요청 (스위치 값이 들어 있다).
            used: 이번 답변에서 이미 부른 도구 이름들.

        Returns:
            도구 정의들. 꺼진 도구와 횟수를 다 쓴 도구는 뺀다.
        """
        names = ((t, t["function"]["name"]) for t in self.tools)
        return [t for t, name in names if self.tool_enabled(name, req) and not limit_reached(name, used)]

    def screen_switches(self) -> list[dict]:
        """화면이 스위치를 그릴 때 쓰는 목록을 만든다.

        mcp_servers.json 에 switch 가 있는 서버들이다.
        """
        out = []
        for sname, cfg in self.servers.items():
            if not (sw := cfg.switch):
                continue
            out.append({"id": sname, "label": sw.label, "title": sw.title, "command": sw.command, "default": sw.default,
                        "available": self.available(sname)})
        return out

    # ── 실행 ─────────────────────────────────────────────────
    async def call(self, name: str, args: object, req: ChatRequest, user_id: str, used: list[str] = ()) -> ToolOutput:
        """모델이 요청한 도구를 실행한다.

        Args:
            name: 도구의 전체 이름 (예: docs__read_document).
            args: 모델이 준 도구 인자.
            req: 화면이 보낸 요청 (스위치 값이 들어 있다).
            user_id: 누구의 대화 · 노트 · 첨부를 쓸지.
            used: 이번 답변에서 이미 부른 도구 이름들.

        Returns:
            실행 결과. 오류도 예외로 터뜨리지 않고 글로 돌려준다 → 모델이 오류를 읽고 다른 방법을 시도할 수 있다.
        """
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

        # ③ 실행 (결과에 든 리소스 링크를 읽어 오는 시간까지 합쳐 제한한다)
        #    누구의 요청인지는 인자가 아니라 meta 로 알린다 → 모델이 보거나 바꿀 수 없다. 외부 서버에는 보내지 않는다
        timeout = self.servers[sname].timeout_sec or AGENT.tool_timeout_sec
        meta = {USER_META_KEY: user_id} if self.servers[sname].command == "{python}" else None
        for first in (True, False):                      # 서버가 죽어 있었으면 다시 띄우고 한 번만 더 부른다
            client = self.clients[sname]
            try:
                async with asyncio.timeout(timeout):
                    return await convert_result(client, await client.call_tool(tname, args, meta=meta), user_id)
            except TimeoutError:
                log(f"[MCP] '{name}' 시간 초과 ({timeout:g}초)")
                return ToolOutput(f"'{name}' 도구가 {timeout:g}초 안에 끝나지 않아 멈췄습니다.", error=True)
            except Exception as e:
                closed = isinstance(e, MCPError) and e.code == CONNECTION_CLOSED
                if not (first and closed and await self.reconnect(sname, client)):
                    return ToolOutput(f"도구 실행 중 오류: {e!r}", error=True)


def parse_args(args: object) -> dict | None:
    """모델이 준 도구 인자를 dict 로 바꾼다. 일부 모델은 JSON 문자열로 준다.

    Args:
        args: 모델이 준 값.

    Returns:
        도구 인자. 객체(dict)가 아니면 None.
    """
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return None
    if args is None:
        return {}
    return dict(args) if isinstance(args, dict) else None


def failure(e: Exception) -> str:
    return f"{AGENT.mcp_connect_timeout_sec:g}초 안에 응답 없음" if isinstance(e, TimeoutError) else repr(e)


def limit_reached(name: str, used: list[str]) -> bool:
    """이번 답변에서 도구를 쓸 수 있는 횟수를 다 썼는지 알아낸다.

    횟수는 config.json 의 agent.tool_limits 에 있다. 안 적힌 도구는 제한이 없다.
    """
    limit = AGENT.tool_limits.get(name)
    return limit is not None and used.count(name) >= limit


hub = McpHub(load_mcp_servers())      # 앱 전체가 함께 쓰는 하나 (agent_main.py 의 lifespan 이 연결하고 닫는다)
