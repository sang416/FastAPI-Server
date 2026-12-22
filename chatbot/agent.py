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

  성경 먼저 찾기 : 모델을 부르기 전에 성경 도구를 실행해 결과를 대화에 붙이고,
  그 결과를 먼저 근거로 삼으라는 말(config tools.bible.mode_prompt)을 시스템 프롬프트에 더한다.
    ① '/bible 질문' (tools.bible.prefix)        → bible__search(질문)
    ② 화면의 '성경 우선' 스위치가 켜져 있음      → bible__search(질문)
    ③ 질문에 '요한복음 3:16' 같은 장절이 있음    → bible__read(장절)  (정식 책 이름으로 쓴 것만)

  생각을 억지로 글로 쓰게 하는 프롬프트는 넣지 않았다. gemma4 는 그러면 생각만 쓰고 도구를 안 부르는 일이 잦았다 (실측).
  화면으로 보내는 이벤트의 모양은 agent_main.py 맨 위에 정리되어 있다.
"""

import re
import time
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field

import httpx

from chatbot import models, ollama
from chatbot.database import db
from chatbot.foreign import remove_foreign, stray_lines
from chatbot.latex import fix_math
from chatbot.log import log
from chatbot.mcp_hub import hub
from chatbot.ollama import OllamaError
from chatbot.prompts import build_system_prompt, render_prompt
from chatbot.review import check_answer, check_enabled
from chatbot.schema import ChatRequest
from chatbot.stream import to_ndjson
from chatbot.timing import expectation, timing_conditions
from chatbot.tokens import fit_messages, room_for_messages
from config import CONFIG, tool_full_name
from mcp_servers.bible_text import find_refs

AGENT = CONFIG.agent
PROMPTS = CONFIG.prompts
BIBLE = CONFIG.tools.bible
BIBLE_SEARCH = tool_full_name("bible", "search")
BIBLE_READ = tool_full_name("bible", "read")
MAX_AUTO_REFS = 3                 # ③ 에서 한 질문에 미리 읽는 장절 수


def bible_question(text: str) -> str | None:
    """'/bible 질문' → '질문' (첨부 목록은 뺀다).  prefix 로 시작하지 않으면 None."""
    m = re.match(rf"\s*{re.escape(BIBLE.prefix)}(?=\s|$)", text, re.IGNORECASE)
    if not m:
        return None
    return text[m.end():].split(CONFIG.upload.attach_mark)[0].strip()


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
        self.model = req.model                      # 화면에서 고른 모델
        self.started = time.monotonic()             # 걸린 시간을 재는 시작점
        self.timing = timing_conditions(req)        # 예상 시간을 어림할 때 쓰는 조건
        self.system = ""                            # 시스템 프롬프트
        self.conversation = [m.model_dump(exclude_none=True) for m in req.messages]
        self.turn_start = max(len(self.conversation) - 1, 0)   # 지금 질문의 위치 (이 뒤로 도구 메시지가 붙는다)
        self.bible_query = self.take_bible_prefix()             # '/bible 질문' 이면 질문, 아니면 None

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
        if self.bible_query == "":
            yield {"error": f"{BIBLE.prefix} 뒤에 질문을 써 주세요. 예) {BIBLE.prefix} 원수를 사랑하라는 말씀은 어디에 있나요?"}
            return
        if expected := expectation(await db.recent_timings(), self.timing):
            yield expected
        self.system = await build_system_prompt(self.req, self.user_id)
        if calls := self.bible_first_calls():
            async for event in self.run_bible_first(calls):
                yield event
        if any(m.get("images") for m in self.conversation) and not await ollama.model_sees_images(self.client, self.model):
            self.conversation = [ollama.strip_images(m, self.model) for m in self.conversation]
            yield {"notice": f"지금 모델({self.model})은 이미지를 볼 수 없어 이미지를 빼고 보냈습니다. "
                             "이미지를 보려면 이미지를 볼 수 있는 모델을 고르세요."}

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
        # 못 하는 일을 시키면 Ollama 가 오류를 내므로 도구 · 추론은 할 수 있는 모델에만 요청한다
        tools = hub.enabled_tools(self.req, self.used_tools) if models.can(self.model, "tools") and not self.is_last_step else []
        think = self.req.think and models.can(self.model, "thinking")
        if self.is_last_step and self.conversation and self.conversation[-1]["role"] == "tool":
            self.add_user_note(PROMPTS.empty_retry)          # 도구 없이 지금까지의 결과로 답하라고 알린다
        messages, self.dropped = fit_messages(self.conversation, self.turn_start, room_for_messages(self.system, tools, await models.context(self.client, self.model)))
        messages = [{"role": "system", "content": self.system}, *messages]

        self.reply = reply = ModelReply()
        async with aclosing(ollama.chat_stream(self.client, self.model, messages, tools, think)) as chunks:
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
            yield tool_result_event(name, result)
            message = {"role": "tool", "tool_name": name, "content": result.text}
            if result.images:
                message["images"] = [b64 for _, b64 in result.images]
                if not await ollama.model_sees_images(self.client, self.model):
                    message = ollama.strip_images(message, self.model)
            self.conversation.append(message)

    # ── '/bible 질문' : 성경부터 찾기 ─────────────────────────
    def take_bible_prefix(self) -> str | None:
        """지금 질문이 '/bible …' 이면 prefix 를 떼어 모델에게는 질문만 보내고, 검색할 질문을 돌려준다.
        (DB 에는 사용자가 쓴 그대로 저장된다 — db.save_turn 은 req 를 쓴다)"""
        last = self.conversation[-1] if self.conversation else None
        if not last or last.get("role") != "user" or (query := bible_question(last.get("content") or "")) is None:
            return None
        last["content"] = re.sub(rf"^\s*{re.escape(BIBLE.prefix)}\s*", "", last["content"], flags=re.IGNORECASE)
        return query

    def bible_first_calls(self) -> list[tuple[str, dict]]:
        """모델을 부르기 전에 실행할 성경 도구들 (맨 위 설명의 ①②③). 없으면 빈 목록."""
        if self.bible_query:                                              # ① /bible
            return [(BIBLE_SEARCH, {"query": self.bible_query})]
        last = self.conversation[self.turn_start] if self.conversation else {}
        question = (last.get("content") or "").split(CONFIG.upload.attach_mark)[0].strip()
        if last.get("role") != "user" or not question or not hub.available("bible"):
            return []
        if hub.switch_on("bible", self.req):                              # ② 성경 우선
            return [(BIBLE_SEARCH, {"query": question})]
        refs = dict.fromkeys(str(ref) for ref, _ in find_refs(question, full_names_only=True))   # ③ 장절 (같은 것은 한 번)
        return [(BIBLE_READ, {"reference": ref}) for ref in list(refs)[:MAX_AUTO_REFS]]

    async def run_bible_first(self, calls: list[tuple[str, dict]]) -> AsyncIterator[dict]:
        """성경 도구를 먼저 실행해, 모델이 직접 부른 것처럼 '도구 요청 + 결과'를 대화에 붙인다."""
        if not hub.available("bible"):
            yield {"notice": f"성경 DB 를 쓸 수 없어 일반 답변으로 진행합니다 ({BIBLE.prefix} 검색 꺼짐)."}
            return
        self.system += "\n\n" + render_prompt(BIBLE.mode_prompt, "bible")
        self.conversation.append({"role": "assistant", "content": "",
                                  "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls]})
        for name, args in calls:
            yield {"tool_call": {"name": name, "arguments": args, "step": 0}}
            result = await hub.call(name, args, self.req, self.user_id, self.used_tools)
            self.used_tools.append(name)
            yield tool_result_event(name, result)
            self.conversation.append({"role": "tool", "tool_name": name, "content": result.text})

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
        fixed = answer
        if found := stray_lines(fixed, self.conversation):       # 한국어 답에 섞인 중국어 · 일본어
            fixed = await remove_foreign(self.client, self.model, fixed, found)
        fixed = await fix_math(self.client, self.model, fixed)    # KaTeX 가 모르는 명령을 쓴 수식
        if fixed != answer:
            answer = fixed
            yield {"replace": answer}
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
                "switches": {s: hub.switch_on(s, self.req) for s, c in hub.servers.items() if c.switch},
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


def tool_result_event(name: str, result) -> dict:
    """도구 결과 → 화면 이벤트."""
    return {"tool_result": {
        "name": name, "error": result.error,
        "preview": result.text[:AGENT.tool_preview_chars],
        "images": [f"data:{mime};base64,{b64}" for mime, b64 in result.images],
        "files": result.files,
        "downloads": result.downloads,
    }}


# ──────────────────────────────────────────────────────────────
# 질문 하나 → NDJSON 스트림
# ──────────────────────────────────────────────────────────────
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
