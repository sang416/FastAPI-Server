"""
에이전트 루프 (ReAct) — 이 앱의 핵심

  한 바퀴(step)
    ① 모델 호출    대화를 컨텍스트에 맞게 줄여 켜진 도구 목록과 함께 보낸다. 글은 받는 즉시 화면으로 흘려보낸다
    ② 도구 요청이 있으면 → 실행하고 결과를 대화에 붙여 ①로
    ③ 도구 요청이 없으면 → 그 글이 답변 초안
         비어 있으면 '이어서 답하라'를 붙여 한 번만 ①로
         점검에서 고칠 점이 나오면 그 내용을 붙여 한 번만 ①로
         아니면 DB 에 저장하고 끝

  마지막 바퀴(max_steps)에서는 도구를 주지 않는다 → 그때까지 모은 결과로 반드시 답하게 한다.

  생각을 억지로 글로 쓰게 하는 프롬프트는 넣지 않았다. gemma4 는 그러면 생각만 쓰고 도구를 안 부르는 일이 잦았다 (실측).
  화면으로 보내는 이벤트의 모양은 agent_main.py 맨 위에 정리되어 있다.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field

import httpx

from chatbot import ollama
from chatbot.database import db
from chatbot.log import log
from chatbot.mcp_hub import hub
from chatbot.ollama import OllamaError
from chatbot.prompts import build_system_prompt
from chatbot.review import check_answer, check_enabled
from chatbot.schema import ChatRequest
from chatbot.timing import expected_seconds, timing_conditions
from chatbot.tokens import fit_messages, room_for_messages
from config import CONFIG

AGENT = CONFIG.agent
PROMPTS = CONFIG.prompts


@dataclass
class ModelReply:
    """모델 호출 한 번에서 받은 것."""
    thinking: str = ""
    content: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)       # 마지막 조각 (토큰 수 · 걸린 시간)


class AgentTurn:
    """질문 하나에 답하는 동안의 상태와 단계들.  run() 이 화면에 보낼 이벤트(dict)를 차례로 낸다."""

    def __init__(self, req: ChatRequest, client: httpx.AsyncClient, user_id: str):
        self.req = req
        self.user_id = user_id                      # 누구의 대화 · 노트 · 첨부를 쓸지
        self.client = client
        self.started = time.monotonic()             # 걸린 시간을 재는 시작점
        self.timing = timing_conditions(req)        # 예상 시간을 어림할 때 쓰는 조건
        self.system = ""                            # 시스템 프롬프트
        self.conversation = [m.model_dump(exclude_none=True) for m in req.messages]
        self.turn_start = max(len(self.conversation) - 1, 0)   # 지금 질문의 위치 (이 뒤로 도구 메시지가 붙는다)

        self.step = 0                               # 몇 번째 모델 호출인지
        self.reply = ModelReply()                   # 가장 최근 모델 호출의 결과
        self.used_tools: list[str] = []             # 부른 도구 이름들 (횟수 제한 · DB 기록용)
        self.dropped = 0                            # 자리가 모자라 빼고 보낸 옛 메시지 수
        self.retried_empty = False                  # 빈 답 때문에 다시 부른 적이 있는지
        self.check: dict | None = None              # 점검 결과 {"status", "issues"} (안 했으면 None)
        self.draft = ""                             # 점검에서 고치라고 한 처음 답변 (고친 답이 안 나오면 쓴다)

    @property
    def is_last_step(self) -> bool:
        return self.step >= AGENT.max_steps

    async def run(self) -> AsyncIterator[dict]:
        if expected := expected_seconds(await db.recent_timings(), self.timing):
            yield {"expected_seconds": expected}
        self.system = await build_system_prompt(self.req, self.user_id)
        if any(m.get("images") for m in self.conversation) and not await ollama.model_sees_images(self.client):
            self.conversation = [ollama.strip_images(m) for m in self.conversation]
            yield {"notice": f"지금 모델({CONFIG.ollama.model})은 이미지를 볼 수 없어 이미지를 빼고 보냈습니다. "
                             "이미지를 보려면 config.json 의 ollama.model 을 비전 모델로 바꾸세요."}

        while True:
            self.step += 1
            async with aclosing(self.call_model()) as events:    # aclosing : 브라우저가 끊으면 Ollama 호출도 바로 닫는다
                async for event in events:
                    yield event

            if self.reply.tool_calls and not self.is_last_step:
                async for event in self.run_tools():
                    yield event
                continue
            if self.needs_empty_retry():
                self.retried_empty = True
                self.add_user_note(PROMPTS.empty_retry)
                continue
            if self.needs_check():
                async for event in self.review():
                    yield event
                if self.check["status"] == "revise":
                    continue
            break

        async for event in self.finish():
            yield event

    # ── ① 모델 호출 ───────────────────────────────────────────
    async def call_model(self) -> AsyncIterator[dict]:
        """모델을 한 번 부른다. 글 조각은 바로 내보내고, 전체 결과는 self.reply 에 모은다."""
        tools = [] if self.is_last_step else hub.enabled_tools(self.req, self.used_tools)
        if self.is_last_step and self.conversation and self.conversation[-1]["role"] == "tool":
            self.add_user_note(PROMPTS.empty_retry)          # 도구 없이 지금까지의 결과로 답하라고 알린다
        messages, self.dropped = fit_messages(self.conversation, self.turn_start, room_for_messages(self.system, tools))
        messages = [{"role": "system", "content": self.system}, *messages]

        self.reply = reply = ModelReply()
        async with aclosing(ollama.chat_stream(self.client, messages, tools, self.req.think)) as chunks:
            async for chunk in chunks:
                msg = chunk.get("message", {})
                reply.thinking += msg.get("thinking") or ""
                reply.content += msg.get("content") or ""
                reply.tool_calls += msg.get("tool_calls") or []
                if chunk.get("done"):
                    reply.stats = chunk
                if event := {k: msg[k] for k in ("thinking", "content") if msg.get(k)}:
                    yield event
        if reply.stats.get("done_reason") == "length":       # ollama.num_predict 에 걸려 잘림 (같은 말 반복 등)
            log(f"[chat] {self.step}단계 답변이 길이 상한({CONFIG.ollama.num_predict} 토큰)에 걸려 잘림")
            yield {"notice": f"답변이 길이 상한({CONFIG.ollama.num_predict:,} 토큰)에 걸려 잘렸습니다. "
                             "필요하면 config.json 의 ollama.num_predict 를 늘리세요."}

    # ── ② 도구 실행 ───────────────────────────────────────────
    async def run_tools(self) -> AsyncIterator[dict]:
        """모델이 요청한 도구들을 차례로 실행하고 결과를 대화에 붙인다."""
        # 모델의 '도구 요청'과 그때 쓴 글(생각)도 기록에 남겨야 다음 호출에서 맥락이 이어진다
        self.conversation.append({"role": "assistant", "content": self.reply.content,
                                  "thinking": self.reply.thinking, "tool_calls": self.reply.tool_calls})
        for call in self.reply.tool_calls:
            fn = call.get("function", {})
            name, args = fn.get("name", ""), fn.get("arguments", {})
            # step : 화면이 같은 단계의 도구들을 한 항목으로 묶는 데 쓴다
            yield {"tool_call": {"name": name, "arguments": args, "step": self.step}}
            result = await hub.call(name, args, self.req, self.user_id, self.used_tools)
            self.used_tools.append(name)
            yield {"tool_result": {
                "name": name, "error": result.error,
                "preview": result.text[:AGENT.tool_preview_chars],
                "images": [f"data:{mime};base64,{b64}" for mime, b64 in result.images],
                "files": result.files,
            }}
            message = {"role": "tool", "tool_name": name, "content": result.text}
            if result.images:
                message["images"] = [b64 for _, b64 in result.images]
                if not await ollama.model_sees_images(self.client):
                    message = ollama.strip_images(message)
            self.conversation.append(message)

    # ── ③ 초안 확인 ───────────────────────────────────────────
    def needs_empty_retry(self) -> bool:
        """gemma4 는 도구 결과를 받은 뒤 가끔 빈 답을 내고 끝난다 → 한 번만 다시 부른다."""
        return not self.reply.content.strip() and not self.retried_empty and not self.is_last_step

    def needs_check(self) -> bool:
        """점검은 한 질문에 한 번만."""
        return bool(self.reply.content.strip()) and self.check is None and check_enabled(self.req) and not self.is_last_step

    async def review(self) -> AsyncIterator[dict]:
        """초안을 점검한다. 고칠 점이 있으면 초안과 고칠 점을 대화에 붙여 모델이 다시 쓰게 한다."""
        yield {"check": {"status": "running"}}
        self.check = await check_answer(self.client, self.req, self.conversation, self.turn_start, self.reply.content)
        yield {"check": self.check}
        if self.check["status"] == "revise":
            self.draft = self.reply.content
            self.conversation.append({"role": "assistant", "content": self.draft})
            self.add_user_note(PROMPTS.check_retry.replace("{issues}", self.check["issues"]))

    def add_user_note(self, text: str) -> None:
        """모델에게만 하는 말. 이번 질문 안에서만 쓰이고 화면 · DB 에는 남지 않는다."""
        self.conversation.append({"role": "user", "content": text})

    # ── 마무리 ────────────────────────────────────────────────
    async def finish(self) -> AsyncIterator[dict]:
        """답변을 저장하고 마지막 이벤트를 보낸다. 답이 비었으면 점검 전 초안을, 그것도 없으면 오류를 보낸다."""
        answer = self.reply.content
        if not answer.strip() and self.draft:
            answer = self.draft
            yield {"notice": "고친 답변을 받지 못해 처음 답변을 보여 줍니다."}
            yield {"content": answer}
        saved = False
        if answer.strip():
            saved = await db.save_turn(self.user_id, self.req, answer, self.meta())
        else:
            yield {"error": "모델이 빈 답변을 냈습니다. 다시 질문해 주세요."}
        yield self.done_event(saved)

    def meta(self) -> dict:
        """DB 에 답변과 함께 저장할 부가 정보."""
        return {"seconds": round(time.monotonic() - self.started, 2), "timing": self.timing,
                "steps": self.step, "tools": self.used_tools, "dropped": self.dropped, "check": self.check,
                "switches": {s: hub.active(s, self.req) for s, c in hub.servers.items() if c.switch},
                "sliders": {s: v for s in hub.servers if (v := hub.slider_value(s, self.req)) is not None}}

    def done_event(self, saved: bool) -> dict:
        """마지막 이벤트. Ollama 의 마지막 조각(stats)으로 실제 입력 토큰 수와 초당 토큰 수를 낸다."""
        stats = self.reply.stats
        done = {"done": True, "steps": self.step, "saved": saved, "dropped": self.dropped}
        if self.check:
            done["check_status"] = self.check["status"]
        if stats.get("prompt_eval_count"):
            done["prompt_tokens"] = stats["prompt_eval_count"]
        count, duration = stats.get("eval_count"), stats.get("eval_duration")   # duration 단위: ns
        if count and duration:
            done["tokens_per_sec"] = round(count / duration * 1e9, 1)
        return done


# ──────────────────────────────────────────────────────────────
# 이벤트 → NDJSON 스트림
# ──────────────────────────────────────────────────────────────
def to_ndjson(data: dict) -> str:
    """dict → NDJSON 한 줄."""
    return json.dumps(data, ensure_ascii=False) + "\n"


async def stream_agent(req: ChatRequest, user_id: str) -> AsyncIterator[str]:
    """AgentTurn 을 돌려 NDJSON 으로 흘려보낸다. 어떤 오류가 나도 {"error"} 이벤트로 알리고 끝낸다."""
    try:
        async with httpx.AsyncClient(timeout=ollama.TIMEOUT) as client:
            async with aclosing(AgentTurn(req, client, user_id).run()) as events:
                async for event in events:
                    yield to_ndjson(event)
    except OllamaError as e:
        yield to_ndjson({"error": str(e)})
    except Exception as e:
        log(f"[chat] 처리 중 오류: {e!r}")
        yield to_ndjson({"error": "서버에서 오류가 나 답변을 마치지 못했습니다. 서버 로그를 확인하세요."})


HEARTBEAT_SEC = 5   # 이만큼 보낼 것이 없으면 빈 줄을 보낸다


async def with_heartbeat(stream: AsyncIterator[str], interval: float = HEARTBEAT_SEC) -> AsyncIterator[str]:
    """stream 이 interval 초 동안 아무것도 내지 않으면 빈 줄("\n")을 끼워 보낸다.
    모델이 긴 프롬프트를 읽거나 도구 · 점검이 오래 걸리는 동안 연결이 조용하면
    공유기 포트포워딩 · 모바일망 · 모바일 브라우저가 연결을 끊는다 → 화면에 'network error'.
    화면(readNdjson)은 빈 줄을 건너뛰므로 다른 처리는 필요 없다.
    (asyncio.wait 로 기다린다. wait_for 는 시간이 지나면 진행 중인 단계를 취소해 버린다)"""
    it = stream.__aiter__()
    pending: asyncio.Task | None = None
    started, sent, finished = asyncio.get_running_loop().time(), 0, False
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(it.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=interval)
            if not done:
                yield "\n"
                continue
            task, pending = pending, None
            try:
                chunk = task.result()
            except StopAsyncIteration:
                finished = True
                return
            sent += len(chunk.encode())
            yield chunk
    finally:
        if not finished:   # 끝까지 보내기 전에 연결이 끊김 → 언제 · 얼마나 보냈는지 남긴다 (원인 찾기용)
            elapsed = asyncio.get_running_loop().time() - started
            log(f"[chat] 연결 끊김: {elapsed:.0f}초 뒤, {sent:,} bytes 보낸 상태", flush=True)
        # 브라우저가 연결을 끊은 경우 : 기다리던 단계를 취소하고 생성기를 닫는다 (Ollama 호출도 함께 정리된다)
        if pending is not None and not pending.done():
            pending.cancel()
            try:
                await pending
            except (asyncio.CancelledError, StopAsyncIteration):
                pass
        await stream.aclose()
