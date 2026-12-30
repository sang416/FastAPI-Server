"""에이전트 루프 (ReAct) — 이 앱의 핵심.

한 바퀴(step)
  ① 모델 호출    대화를 컨텍스트에 맞게 줄여 켜진 도구 목록과 함께 보낸다. 글은 받는 즉시 화면으로 흘려보낸다
  ② 도구 요청이 있으면 → 실행하고 결과를 대화에 붙여 ①로
  ③ 도구 요청이 없으면 → 그 글이 답변 초안
       비어 있으면 '이어서 답하라'를 붙여 한 번만 ①로
       거짓말 검사에 걸리면 (도구 없이 단정 · 안 한 일을 했다고 함) 그 답을 지우고 한 번만 ①로 (review.quick_check)
       웹에서 찾은 번호([3])를 썼으면 그 출처 목록을 끝에 붙인다 (sources.py)
       점검에서 고칠 점이 나오면 그 내용을 붙여 한 번만 ①로
       아니면 DB 에 저장하고 끝

마지막 바퀴(max_steps)에서는 도구를 주지 않는다 → 그때까지 모은 결과로 반드시 답하게 한다.

성경 먼저 찾기 : 모델을 부르기 전에 성경 도구를 실행해 결과를 대화에 붙이고,
그 결과를 먼저 근거로 삼으라는 말(config tools.bible.mode_prompt)을 시스템 프롬프트에 더한다.
  ① '/bible 질문' (tools.bible.prefix)        → bible__search(질문)
  ② 화면의 '성경 우선' 스위치가 켜져 있음      → bible__search(질문)
  ③ 질문에 '요한복음 3:16' 같은 장절이 있음    → bible__read(장절)  (정식 책 이름으로 쓴 것만)

인포그래픽 : '/info 질문' (tools.infographic.prefix) 이거나 화면의 '인포그래픽' 스위치가 켜져 있으면
모델에게 그림 도구(infographic__create_infographic)와 그리는 방법(mode_prompt)을 준다.
모델이 그리지 않고 답만 쓰면 (그렸다고 거짓으로 말하기도 한다 — 실측) 그 답변을 새 대화로 보내 그림만 그리게 한다 (draw_answer).
스위치를 끄고 '인포그래픽으로 그려 줘'라고만 쓴 질문에는 도구만 준다 (그릴지는 모델이 정한다).

그림 그리기 : 대화에 '그림' · '그려' 같은 말(tools.paint.words)이 있을 때만 이미지 생성 도구(paint__draw_picture)와
안내(mode_prompt)를 준다. 소유자만 쓴다 — 다른 사용자에게는 쓸 수 없다는 안내(others_prompt)만 준다. 인포그래픽을 그릴 때는 주지 않는다 (둘을 헷갈리지 않게).
대화가 이어지면 모델이 그리지 않고 그렸다고만 답하기도 한다 (실측). 그래서
  ① 지난 답변에서 그림을 그렸으면 그때의 도구 요청도 대화에 되살려 보낸다 (with_pictures). 글만 보내면 모델이 '그렸습니다'라는 글만 따라 쓴다
  ② 그래도 그리지 않고 답하면 그 답을 지우고 다시 시킨다 (needs_drawing · retry_prompt). 끝내 그리지 않고 그렸다고 하면 그리지 못했다고 알린다

대화를 HTML로 저장 : 질문이 SAVE_CHAT 한 문장이면 ('/html' 을 치면 화면이 이 문장을 보낸다 — static/js/app.js) 지금 대화만 담게 한다.
모델은 시스템 프롬프트에 있는 다른 대화의 기록까지 '지금까지'로 보고 파일에 섞었다 (실측). 그래서 그 기록을 주지 않고, 도구도 파일 만들기만 준다.
앞 답변들의 출처는 서버가 모아 파일 끝에 붙인다. 모델은 글을 정리하면서 출처를 빼기도 한다 (실측).

외부 모델 (external.py) : 소유자가 골랐을 때만 self.model 이 외부 모델이 된다. 답변만 맡기고, 짧은 검사와 점검은 집 모델(self.req.model)이 한다.
아래의 경우에는 집 모델로 바꾸고 화면에 알린다 (use_home). 바꾼 뒤에는 그 답변이 끝날 때까지 외부로 보내지 않는다.
  ① 외부 모델이 지난 대화를 찾으려고 함 → 고르지 않은 다른 대화가 나가지 않게, 도구를 실행하기 전에 바꾼다
  ② 연결되지 않음 · 오류 · 한 달 한도에 닿음

생각을 억지로 글로 쓰게 하는 프롬프트는 넣지 않았다. gemma4 는 그러면 생각만 쓰고 도구를 안 부르는 일이 잦았다 (실측).
화면으로 보내는 이벤트의 모양은 agent_main.py 맨 위에 정리되어 있다.
"""

import re
import time
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

import httpx

from chatbot import external, models, ollama
from chatbot.database import db
from chatbot.foreign import fix_words, remove_foreign, stray_lines
from chatbot.latex import fix_math
from chatbot.log import log
from chatbot.mcp_hub import hub, parse_args
from chatbot.ollama import BadReplyError, OllamaError
from chatbot.prompts import build_system_prompt, render_prompt
from chatbot.review import QUICK_ISSUES, auto_check_reason, check_answer, check_enabled, quick_check
from chatbot.schema import ChatRequest
from chatbot.sources import Sources, add_list, gather
from chatbot.stream import to_ndjson
from chatbot.timing import expectation, timing_conditions
from chatbot.tokens import fit_messages, room_for_messages
from chatbot.tool_result import ToolOutput
from config import CONFIG, OWNER_ID, tool_full_name
from mcp_servers.bible_text import find_refs
from mcp_servers.infographic_spec import parse_sections

AGENT = CONFIG.agent
PROMPTS = CONFIG.prompts
BIBLE = CONFIG.tools.bible
BIBLE_SEARCH = tool_full_name("bible", "search")
BIBLE_READ = tool_full_name("bible", "read")
INFO = CONFIG.tools.infographic
INFO_TOOL = tool_full_name("infographic", "create_infographic")
PAINT = CONFIG.tools.paint
PAINT_TOOL = tool_full_name("paint", "draw_picture")
HTML_TOOL = tool_full_name("files", "create_html")
SAVE_CHAT = "지금까지 대화내용을 HTML로 저장해줘"      # static/js/app.js 의 SAVE_HTML 과 같아야 한다 (띄어쓰기는 달라도 알아듣는다)
SAVE_NOTE = "(이 대화에서 묻고 답한 내용만 담으세요. HTML로 저장해 달라는 부탁과 그 답, /html 사용법 이야기는 빼세요.)"
CITE_NOTE = "(문장과 표에 달린 [3] 같은 출처 번호는 그대로 옮기세요. 출처 목록은 파일 끝에 저절로 붙으니 쓰지 마세요.)"
PAINT_RETRIES = 2                 # 그리지 않고 그렸다고 답했을 때 다시 시키는 횟수
ASK_BACK_CHARS = 200              # 물음표로 끝나도 이보다 길면 되묻는 답으로 보지 않는다
NOT_DRAWN = "그림을 그리지 못했습니다. 이번 답변에서 새로 만들어진 그림이 없습니다. 그릴 내용을 적어 다시 부탁해 주세요."
DRAFT_SHOWN = "고친 답변을 받지 못해 처음 답변을 보여 줍니다."
NOT_CONFIRMED = "이 답변에는 도구로 확인하지 않은 내용이 있을 수 있습니다. 중요한 내용은 직접 확인해 주세요."
DRAW_TRIES = 3                    # 모델이 그림 도구를 부를 수 있는 횟수 (넘으면 draw_answer 가 이어받는다)
BAD_REPLIES = 2                   # Ollama 가 모델의 답을 처리하지 못했을 때 한 질문에서 다시 부르는 횟수
MAX_AUTO_REFS = 3                 # ③ 에서 한 질문에 미리 읽는 장절 수


def is_picture(download: str) -> bool:
    return download.endswith(".png")


# 그리지 않고 그렸다고 한 답을 알아내는 말들
DRAW_NOW = re.compile(r"그려\s?(?:줘|주|줄|봐|달|라|내)|그려[\s.!~]*$|(?<!to )\b(?:re)?draw\b", re.IGNORECASE)       # 그려 달라는 분명한 부탁
CHANGE = re.compile(r"그려|그릴|만들|넣|바꿔|바꾸|고쳐|고치|수정|추가|빼|지워|없애|옮겨|게\s*(?:좀\s*)?(?:해|부탁)|다시\s*(?:해|한|부탁)|"
                    r"\b(?:draw|paint|make|create|generate|add|change|remove)\b", re.IGNORECASE)                    # 그림을 만들거나 고치는 부탁
END = r"(?:습니다|어요)"
DRAWN = re.compile(rf"그렸{END}|그려\s?(?:드렸|냈|봤|보았){END}|"
                   rf"(?:그림|이미지|사진|일러스트|포스터|삽화|카드)(?:이|가|을|를|도)?\s[^.!?\n]{{0,60}}?"
                   rf"(?:만들(?:었|어\s?(?:드렸|냈|봤|보았))|(?:완성|수정|생성|제작|변경|추가|반영|포함|배치|준비)(?:했|하였|됐|되었|되어\s?있|해\s?드렸)|"
                   rf"바꿨|바꾸었|고쳤|넣었|들어갔|나왔){END}|"
                   r"\b(?:I(?:'ve| have)?|has been|is) (?:re)?(?:drawn|drew|painted|created|generated)\b", re.IGNORECASE)


def says_drawn(question: str, answer: str) -> bool:
    """그림을 만들거나 고쳐 달라는 질문에 그렸다고 한 답인지 알아낸다.

    '이 그림은 누가 그렸어?' · '고흐가 그렸습니다' 는 아니다.
    """
    return bool(CHANGE.search(question) and DRAWN.search(answer))


def with_pictures(messages: list[dict]) -> list[dict]:
    """지난 답변에서 그림을 그렸으면 그 앞에 그때의 '도구 요청 + 결과'를 되살린다.

    Args:
        messages: 화면이 보낸 대화. 그림을 그린 답변에는 picture 가 있다.

    Returns:
        그림 기록을 되살린 대화.
    """
    out = []
    for m in messages:
        if picture := m.pop("picture", None):
            out += [{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": PAINT_TOOL, "arguments": picture}}]},
                    {"role": "tool", "tool_name": PAINT_TOOL, "content": "그림을 그렸습니다."}]
        out.append(m)
    return out


def without_attachments(text: str) -> str:
    """질문에서 첨부 목록을 뺀 글."""
    return text.split(CONFIG.upload.attach_mark)[0].strip()


def prefixed_question(text: str, prefix: str) -> str | None:
    """'/bible 질문' 에서 '질문' 만 꺼낸다 (첨부 목록은 뺀다).

    Args:
        text: 사용자가 쓴 글.
        prefix: 찾을 머리말 (예: '/bible').

    Returns:
        머리말을 뗀 질문. prefix 로 시작하지 않으면 None.
    """
    m = re.match(rf"\s*{re.escape(prefix)}(?=\s|$)", text, re.IGNORECASE)
    return without_attachments(text[m.end():]) if m else None


@dataclass
class ModelReply:
    """모델 호출 한 번에서 받은 것."""
    thinking: str = ""
    content: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)       # 마지막 조각 (토큰 수 · 걸린 시간)


class AgentTurn:
    """질문 하나에 답하는 동안의 상태와 단계들.

    run() 이 화면에 보낼 이벤트(dict)를 차례로 낸다.
    """

    def __init__(self, req: ChatRequest, client: httpx.AsyncClient, user_id: str) -> None:
        self.req = req
        self.user_id = user_id                      # 누구의 대화 · 노트 · 첨부를 쓸지
        self.client = client
        self.model = req.model                      # 답변을 쓸 모델 (화면에서 고른 것)
        if self.outside:
            self.req = req.model_copy(update={"model": CONFIG.ollama.model})   # req.model = 짧은 검사와 점검을 할 모델 (늘 집 모델)
        self.started = time.monotonic()             # 걸린 시간을 재는 시작점
        self.system = ""                            # 시스템 프롬프트
        self.conversation = [m.model_dump(exclude_none=True) for m in req.messages]
        self.turn_start = max(len(self.conversation) - 1, 0)   # 지금 질문의 위치 (이 뒤로 도구 메시지가 붙는다)
        self.info_query = self.take_prefix(INFO.prefix)         # '/info 질문' 이면 질문, 아니면 None
        self.bible_query = self.take_prefix(BIBLE.prefix)       # '/bible 질문' 이면 질문, 아니면 None
        self.chat_pages: dict[int, tuple[str, str]] = {}        # 지금 대화의 답변들에 적힌 출처 (저장하는 질문일 때만 모은다)
        self.saving = self.take_saving_request()                # 지금 대화를 HTML 파일로 저장하는 질문인지
        self.must_draw = self.take_drawing_request()            # 인포그래픽을 꼭 그려야 하는지
        self.about_pictures = not self.saving and self.talks_about_pictures()
        self.can_paint = self.about_pictures and user_id == OWNER_ID   # 그림 그리기 도구를 줄지 (소유자만)
        self.restore_pictures()
        self.timing = timing_conditions(self.req) | {"model": self.model}   # 예상 시간을 어림할 때 쓰는 조건

        self.step = 0                               # 몇 번째 모델 호출인지
        self.reply = ModelReply()                   # 가장 최근 모델 호출의 결과
        self.used_tools: list[str] = []             # 부른 도구 이름들 (횟수 제한 · DB 기록용)
        self.downloads: list[str] = []              # 도구가 만든 내려받을 파일 이름들
        self.picture: dict | None = None            # 이번에 그린 그림의 도구 인자 (다음 질문 때 with_pictures 가 쓴다)
        self.paint_retries = 0                      # 그리지 않고 그렸다고 해서 다시 시킨 횟수
        self.sources = Sources()                    # 웹에서 찾은 페이지와 출처 번호
        self.dropped = 0                            # 자리가 모자라 빼고 보낸 옛 메시지 수
        self.bad_replies = 0                        # Ollama 가 처리하지 못한 답의 수
        self.retried_empty = False                  # 빈 답 때문에 다시 부른 적이 있는지
        self.lies: list[list[str]] = []             # 거짓말 검사에서 걸린 것 (검사할 때마다 하나씩. 빈 목록이면 통과)
        self.check: dict | None = None              # 점검 결과 {"status", "issues"} (안 했으면 None)
        self.check_why = ""                         # 자동으로 점검한 까닭 (사용자가 점검을 켰으면 빈 글)
        self.draft = ""                             # 다시 쓰라고 한 처음 답변 (고친 답이 안 나오면 쓴다)
        self.draft_notice = DRAFT_SHOWN             # 그 답변을 보여 줄 때 함께 알릴 말

    @property
    def outside(self) -> bool:
        """지금 외부 모델이 답하고 있는지."""
        return external.is_external(self.model)

    @property
    def is_last_step(self) -> bool:
        return self.step >= AGENT.max_steps

    async def run(self) -> AsyncIterator[dict]:
        """질문 하나에 답한다.

        준비 → (모델 호출 → 도구 실행 · 점검)을 답이 나올 때까지 되풀이 → 마무리.

        Yields:
            화면에 보낼 이벤트.

        Raises:
            OllamaError: 모델을 부르지 못했고, 대신 쓸 초안도 없을 때.
        """
        if problem := self.input_problem():
            yield {"error": problem}
            return
        async for event in self.prepare():
            yield event

        while True:
            self.step += 1
            try:
                async with aclosing(self.call_model()) as events:    # aclosing : 브라우저가 끊으면 Ollama 호출도 바로 닫는다
                    async for event in events:
                        yield event
            except external.ExternalError as e:
                if self.reply.content:
                    yield {"replace": ""}
                yield self.use_home(str(e))
                self.step -= 1
                continue
            except OllamaError as e:
                again = isinstance(e, BadReplyError) and self.bad_replies < BAD_REPLIES
                if not again and not self.draft:
                    raise
                if self.reply.content:
                    yield {"replace": ""}                             # 받다 만 글은 지운다
                if again:
                    log(f"[chat] 다시 부릅니다: {e}")
                    self.bad_replies += 1
                    self.step -= 1
                    continue
                log(f"[chat] 고쳐 쓰다 오류가 나 처음 답변을 씁니다: {e}")      # 다 쓴 답변까지 잃지 않게
                self.reply = ModelReply()                             # 빈 답 → finish 가 처음 답변(draft)을 쓴다
                break

            if self.reply.tool_calls and not self.is_last_step:
                async for event in self.run_tools():
                    yield event
                continue
            if self.needs_empty_retry():
                self.retried_empty = True
                self.add_user_note(PROMPTS.empty_retry)
                continue
            if self.needs_drawing():
                log("[chat] 그림을 그리지 않고 답해 다시 시킵니다")
                self.paint_retries += 1
                yield {"replace": ""}                                 # 그리지 않은 그림 이야기는 지운다
                self.conversation.append({"role": "assistant", "content": self.reply.content})
                self.add_user_note(render_prompt(PAINT.retry_prompt, "paint"))
                continue
            if self.lies_about_drawing():
                self.reply.content = NOT_DRAWN
                yield {"replace": NOT_DRAWN}
                break
            if self.needs_quick_check() and (not self.outside or await ollama.default_model_ready()):
                if lies := await self.find_lies():
                    if len(self.lies) == 1:
                        log(f"[chat] 거짓말 검사에 걸려 다시 답하게 합니다: {', '.join(lies)}")
                        yield {"replace": ""}
                        self.draft = self.reply.content + self.sources.missing_list(self.reply.content)
                        self.draft_notice = f"{DRAFT_SHOWN} {NOT_CONFIRMED}"
                        self.conversation.append({"role": "assistant", "content": self.reply.content})
                        self.add_user_note(PROMPTS.quick_retry.replace("{issues}", " ".join(QUICK_ISSUES[name] for name in lies)))
                        continue
                    yield {"notice": NOT_CONFIRMED}                   # 다시 답해도 걸리면 답은 두고 알리기만 한다
            if missing := self.sources.missing_list(self.reply.content):     # 점검자도 출처까지 보게 점검 전에 붙인다
                self.reply.content += missing
                yield {"content": missing}
            if self.needs_check():
                async for event in self.review():
                    yield event
                if self.check["status"] == "revise":
                    continue
            break

        async for event in self.finish():
            yield event

    # ── 준비 ──────────────────────────────────────────────────
    def input_problem(self) -> str:
        """'/info' · '/bible' 뒤에 쓸 내용이 빠졌는지 확인한다.

        Returns:
            빠졌으면 알려 줄 오류 글, 괜찮으면 빈 글.
        """
        if self.info_query == "" and not self.conversation[self.turn_start]["content"].strip():
            return f"{INFO.prefix} 뒤에 그릴 내용을 써 주세요. 예) {INFO.prefix} 물의 순환 과정"
        if self.bible_query == "":
            return f"{BIBLE.prefix} 뒤에 질문을 써 주세요. 예) {BIBLE.prefix} 원수를 사랑하라는 말씀은 어디에 있나요?"
        return ""

    async def prepare(self) -> AsyncIterator[dict]:
        """모델을 부르기 전에 할 일을 한다.

        예상 시간 · 시스템 프롬프트 · 성경 먼저 찾기 · 이미지를 못 보는 모델이면 이미지 빼기.

        Yields:
            화면에 보낼 이벤트.
        """
        if self.outside and not external.allowed(self.user_id, self.model):      # 웹 주소에서 이미 막는다 (models.is_usable). 여기서 한 번 더 막는다
            yield self.use_home("외부 모델을 쓸 수 없어")
        if self.outside:
            await ollama.default_model_ready()               # 거짓말 검사와 오류 때 쓸 집 모델을 미리 올려 둔다
        if expected := expectation(await db.recent_timings(), self.timing):
            yield expected
        self.system = await build_system_prompt(self.req, self.user_id, external.find(self.model), memory=not self.saving)
        if self.must_draw:
            if hub.active("infographic", self.req) and models.can(self.model, "tools"):
                self.system += "\n\n" + render_prompt(INFO.mode_prompt, "infographic")
            else:
                self.must_draw = False
                yield {"notice": "지금은 인포그래픽을 그릴 수 없어 글로만 답합니다 (그림 도구가 꺼져 있거나, 고른 모델이 도구를 쓰지 못합니다)."}
        if self.can_paint and hub.tool_enabled(PAINT_TOOL, self.req) and models.can(self.model, "tools"):
            self.system += "\n\n" + render_prompt(PAINT.mode_prompt, "paint")
        elif self.about_pictures and self.user_id != OWNER_ID:
            self.system += "\n\n" + render_prompt(PAINT.others_prompt)
        if calls := self.bible_first_calls():
            async for event in self.run_bible_first(calls):
                yield event
        if any(m.get("images") for m in self.conversation) and not await self.sees_images():
            self.conversation = [ollama.strip_images(m, self.model) for m in self.conversation]
            yield {"notice": f"지금 모델({self.model})은 이미지를 볼 수 없어 이미지를 빼고 보냈습니다. "
                             "이미지를 보려면 이미지를 볼 수 있는 모델을 고르세요."}

    # ── 외부 모델 ─────────────────────────────────────────────
    def use_home(self, reason: str) -> dict:
        """지금부터 집 모델이 답하게 한다.

        Args:
            reason: 바꾸는 까닭. '~해' · '~해서' 처럼 뒤에 '집 모델이…' 가 이어지는 글.

        Returns:
            화면에 보낼 안내 이벤트.
        """
        log(f"[외부 모델] {reason} 집 모델로 바꿉니다")
        self.model = self.req.model
        self.timing = {**self.timing, "model": self.model}
        for m in self.conversation:                          # 외부 모델에게만 필요한 값(id · _reasoning · _blocks)을 뗀다
            if m.get("tool_calls"):
                m["tool_calls"] = [{"function": call["function"]} for call in m["tool_calls"]]
        return {"notice": f"{reason} 집 모델({self.model})이 답합니다."}

    async def sees_images(self) -> bool:
        return self.outside or await ollama.model_sees_images(self.client, self.model)

    def stream_model(self, messages: list[dict], tools: list[dict], think: bool) -> AsyncIterator[dict]:
        """지금 모델을 스트리밍으로 부른다 (ollama.chat_stream 의 조각 모양)."""
        if self.outside:
            return external.chat_stream(self.client, self.model, messages, tools, think)
        return ollama.chat_stream(self.client, self.model, messages, tools, think)

    # ── ① 모델 호출 ───────────────────────────────────────────
    def choose_tools(self) -> list[dict]:
        """이번 호출에서 모델에게 줄 도구들을 고른다.

        Returns:
            도구 정의들. 마지막 단계이거나 도구를 못 쓰는 모델이면 없다.
        """
        if self.is_last_step or not models.can(self.model, "tools"):
            return []
        tools = hub.enabled_tools(self.req, self.used_tools)
        if self.saving:
            return [t for t in tools if t["function"]["name"] == HTML_TOOL]
        if not self.can_paint:
            tools = [t for t in tools if t["function"]["name"] != PAINT_TOOL]
        # 찾기만 하다 그릴 차례를 놓치지 않게, 끝이 가까우면 그림 도구만 준다
        if self.must_draw and not self.drawn and self.step >= AGENT.max_steps - 2:
            tools = [t for t in tools if t["function"]["name"] == INFO_TOOL]
        # 한 질문에 그림은 한 장. 점검에서 고치라고 했을 때만 다시 그린다
        revising = self.check is not None and self.check["status"] == "revise"
        if self.used_tools.count(INFO_TOOL) >= DRAW_TRIES or (self.drawn and not revising):
            tools = [t for t in tools if t["function"]["name"] != INFO_TOOL]
        return tools

    async def call_model(self) -> AsyncIterator[dict]:
        """모델을 한 번 부른다.

        글 조각은 바로 내보내고, 전체 결과는 self.reply 에 모은다.

        Yields:
            화면에 보낼 이벤트.
        """
        tools = self.choose_tools()
        think = self.req.think and models.can(self.model, "thinking")     # 못 하는 모델에 시키면 Ollama 가 오류를 낸다
        if self.is_last_step and self.conversation and self.conversation[-1]["role"] == "tool":
            self.add_user_note(PROMPTS.empty_retry)          # 도구 없이 지금까지의 결과로 답하라고 알린다
        spec = external.find(self.model)
        context = spec.context if spec else await models.context(self.client, self.model)
        room = room_for_messages(self.system, tools, context)
        messages, self.dropped = fit_messages(self.conversation, self.turn_start, room)
        messages = [{"role": "system", "content": self.system}, *messages]

        self.reply = reply = ModelReply()
        async with aclosing(self.stream_model(messages, tools, think)) as chunks:
            async for chunk in chunks:
                msg = chunk.get("message", {})
                reply.thinking += msg.get("thinking") or ""
                reply.content += msg.get("content") or ""
                reply.tool_calls += msg.get("tool_calls") or []
                if chunk.get("done"):
                    reply.stats = chunk
                if event := {k: msg[k] for k in ("thinking", "content") if msg.get(k)}:
                    yield event
        if reply.stats.get("done_reason") == "length":       # 길이 상한에 걸려 잘림 (같은 말 반복 등)
            key, limit = (("external.models 의 max_output_tokens", spec.max_output_tokens) if spec
                          else ("ollama.num_predict", CONFIG.ollama.num_predict))
            log(f"[chat] {self.step}단계 답변이 길이 상한({limit} 토큰)에 걸려 잘림")
            yield {"notice": f"답변이 길이 상한({limit:,} 토큰)에 걸려 잘렸습니다. 필요하면 config.json 의 {key} 를 늘리세요."}

    # ── ② 도구 실행 ───────────────────────────────────────────
    async def run_tools(self) -> AsyncIterator[dict]:
        """모델이 요청한 도구들을 차례로 실행하고 결과를 대화에 붙인다.

        Yields:
            화면에 보낼 이벤트.
        """
        # 모델의 '도구 요청'과 그때 쓴 글(생각)도 기록에 남겨야 다음 호출에서 맥락이 이어진다
        self.conversation.append({"role": "assistant", "content": self.reply.content,
                                  "thinking": self.reply.thinking, "tool_calls": self.reply.tool_calls})
        if self.outside and any(c["function"]["name"] == external.HISTORY_TOOL for c in self.reply.tool_calls):
            yield self.use_home("다른 대화를 찾아봐야 해서")
        for call in self.reply.tool_calls:
            fn = call.get("function", {})
            name, args = fn.get("name", ""), fn.get("arguments", {})
            # step : 화면이 같은 단계의 도구들을 한 항목으로 묶는 데 쓴다
            yield {"tool_call": {"name": name, "arguments": args, "step": self.step}}
            result = await (self.draw(args) if name == INFO_TOOL else self.call_tool(name, args))
            yield tool_result_event(name, result)
            if links := self.sources.new_links():
                yield {"sources": links}
            message = {"role": "tool", "tool_name": name, "content": result.text}
            if result.images:
                message["images"] = [b64 for _, b64 in result.images]
                if not await self.sees_images():
                    message = ollama.strip_images(message, self.model)
            self.conversation.append(message)

    async def call_tool(self, name: str, args: Any) -> ToolOutput:
        """도구를 실행하고, 부른 도구와 만든 파일을 적어 둔다.

        Args:
            name: 도구의 전체 이름 (예: docs__read_document).
            args: 모델이 준 도구 인자.

        Returns:
            도구 실행 결과. 웹 출처 번호는 이어지는 번호로 바꿔 둔다.
        """
        if name == HTML_TOOL and isinstance(content := (args := parse_args(args) or {}).get("content"), str):
            answers = [m["content"] for m in self.conversation[:self.turn_start] if m["role"] == "assistant" and m.get("content")]
            # 내려받는 파일에도 출처 목록을 넣는다
            args["content"] = add_list(content, self.chat_pages) if self.saving else content + self.sources.file_list(content, answers)
        result = await hub.call(name, args, self.req, self.user_id, self.used_tools)
        result.text = self.sources.renumber(name, result.text)
        self.used_tools.append(name)
        if any(is_picture(d) for d in result.downloads):         # 다시 그렸으면 새 그림만 남긴다
            self.downloads = [d for d in self.downloads if not is_picture(d)]
        self.downloads += result.downloads
        if name == PAINT_TOOL and result.downloads:
            self.picture = parse_args(args)
        return result

    # ── 대화를 HTML로 저장 ────────────────────────────────────
    def take_saving_request(self) -> bool:
        """지금 대화를 저장하라는 질문이면 스위치를 모두 끄고, 이 대화만 담으라는 말을 붙인다. 답변들의 출처도 모은다.

        DB 에는 사용자가 쓴 그대로 저장된다.

        Returns:
            저장하라는 질문이면 True. 앞에 나눈 대화가 없으면 False.
        """
        last = self.conversation[self.turn_start] if self.turn_start else {}
        if last.get("role") != "user" or "".join((last.get("content") or "").split()) != "".join(SAVE_CHAT.split()):
            return False
        answers = [m for m in self.conversation[:self.turn_start] if m["role"] == "assistant" and m.get("content")]
        texts, self.chat_pages = gather([m["content"] for m in answers])
        for m, text in zip(answers, texts):
            m["content"] = text
        last["content"] += f"\n\n{SAVE_NOTE}" + (f"\n{CITE_NOTE}" if self.chat_pages else "")
        self.req = self.req.model_copy(update={"switches": dict.fromkeys(hub.servers, False)})      # 웹 검색 · 성경 · 인포그래픽
        return True

    # ── 인포그래픽 ────────────────────────────────────────────
    def take_drawing_request(self) -> bool:
        """그려야 하는 질문이면 이 질문에서만 스위치를 켠 것으로 바꾼다.

        '/info' 만 썼으면 지금까지의 대화를 그린다.

        Returns:
            그려야 하는 질문이면 True.
        """
        last = self.conversation[self.turn_start] if self.conversation else {}
        wanted = self.info_query is not None or self.req.switches.get("infographic", False)
        if wanted or (last.get("role") == "user" and INFO.word in without_attachments(last.get("content") or "")):
            self.req = self.req.model_copy(update={"switches": {**self.req.switches, "infographic": True}})
        if self.info_query == "" and self.turn_start and not last["content"].strip():
            last["content"] = "이 대화에서 지금까지 묻고 답한 내용을 인포그래픽으로 정리해 주세요. (이전 대화 기록에 있는 다른 대화의 내용은 넣지 마세요.)"
        return wanted

    def talks_about_pictures(self) -> bool:
        """그림을 그려 달라는 말이 있었는지 알아낸다.

        '더 밝게 해 줘' 처럼 이어 부탁할 수 있게 앞의 질문까지 본다.
        """
        if self.req.switches.get("infographic"):
            return False
        asked = " ".join(without_attachments(m.get("content") or "") for m in self.conversation if m.get("role") == "user").lower()
        return any(word in asked for word in PAINT.words)

    def restore_pictures(self) -> None:
        """지난 답변의 그림 기록을 도구 요청으로 되살린다.

        이번에 그림 도구를 주지 않으면 기록만 뗀다.
        """
        if not self.can_paint:
            self.conversation = [{k: v for k, v in m.items() if k != "picture"} for m in self.conversation]
            return
        self.conversation = with_pictures(self.conversation)
        self.turn_start = max(len(self.conversation) - 1, 0)

    @property
    def question(self) -> str:
        return without_attachments(self.conversation[self.turn_start].get("content") or "")

    @property
    def drawn(self) -> bool:
        return any(map(is_picture, self.downloads))

    async def draw_answer(self, answer: str) -> AsyncIterator[dict]:
        """그림 없이 답만 나왔을 때 그림 도구를 부르게 한다.

        질문과 답변만 담은 새 대화로 부르고, 답변 글은 그대로 둔다.

        Args:
            answer: 이미 나온 답변.

        Yields:
            화면에 보낼 이벤트.
        """
        yield {"drawing": True}
        question = without_attachments(self.conversation[self.turn_start]["content"])
        messages = [{"role": "system", "content": render_prompt(INFO.draw_prompt, "infographic")},
                    {"role": "user", "content": f"[질문]\n{question}\n\n[답변]\n{answer}"}]
        tools = [t for t in hub.enabled_tools(self.req) if t["function"]["name"] == INFO_TOOL]
        for _ in range(DRAW_TRIES):
            calls = []
            try:
                async with aclosing(self.stream_model(messages, tools, False)) as chunks:
                    async for chunk in chunks:
                        calls += chunk.get("message", {}).get("tool_calls") or []
            except external.ExternalError as e:
                yield self.use_home(str(e))
                continue
            except OllamaError as e:                 # 그림 때문에 다 쓴 답변까지 잃지 않게
                log(f"[chat] 그림을 그리다 오류: {e}")
                continue
            call = next((c for c in calls if c.get("function", {}).get("name") == INFO_TOOL), None)
            if not call:
                continue
            result = await self.draw(call["function"].get("arguments", {}))
            yield tool_result_event(INFO_TOOL, result)
            messages += [{"role": "assistant", "content": "", "tool_calls": [call]},       # 오류면 읽고 고쳐 다시 부른다
                         {"role": "tool", "tool_name": INFO_TOOL, "content": result.text}]
            if self.drawn:
                return

    async def draw(self, args: object) -> ToolOutput:
        """그림 도구를 부른다.

        그림에 들어간 글은 나중에 고칠 수 없으므로 섞인 외국어를 먼저 고친다.
        두 번째부터는 틀린 블록만 빼고 그리게 한다 (skip_broken) → 블록 하나 때문에 그림이 안 나오는 일을 막는다.

        Args:
            args: 모델이 준 도구 인자.

        Returns:
            도구 실행 결과.
        """
        args = parse_args(args) or {}
        args["sections"] = parse_sections(args.get("sections"))
        args = await fix_words(self.client, self.req.model, await self.without_foreign(args))
        args["skip_broken"] = INFO_TOOL in self.used_tools
        return await self.call_tool(INFO_TOOL, args)

    async def without_foreign(self, value: Any) -> Any:
        """그림에 들어갈 글들에서 섞인 중국어 · 일본어를 고친다 (foreign.py)."""
        if isinstance(value, dict):
            return {k: v if k == "code" else await self.without_foreign(v) for k, v in value.items()}
        if isinstance(value, list):
            return [await self.without_foreign(v) for v in value]
        if isinstance(value, str) and (found := stray_lines(value, self.conversation)):
            return await remove_foreign(self.client, self.req.model, value, found)
        return value

    # ── '/bible 질문' : 성경부터 찾기 ─────────────────────────
    def take_prefix(self, prefix: str) -> str | None:
        """지금 질문에서 '/bible' 같은 머리말을 떼어, 모델에게는 질문만 보낸다.

        DB 에는 사용자가 쓴 그대로 저장된다 (db.save_turn 은 req 를 쓴다).

        Args:
            prefix: 찾을 머리말 (예: '/bible').

        Returns:
            머리말을 뗀 질문. prefix 로 시작하지 않으면 None.
        """
        last = self.conversation[-1] if self.conversation else None
        if not last or last.get("role") != "user" or (query := prefixed_question(last.get("content") or "", prefix)) is None:
            return None
        last["content"] = re.sub(rf"^\s*{re.escape(prefix)}\s*", "", last["content"], flags=re.IGNORECASE)
        return query

    def bible_first_calls(self) -> list[tuple[str, dict]]:
        """모델을 부르기 전에 실행할 성경 도구들을 고른다 (맨 위 설명의 ①②③).

        Returns:
            실행할 도구 요청들. 없으면 빈 목록.
        """
        if self.bible_query:                                              # ① /bible
            return [(BIBLE_SEARCH, {"query": self.bible_query})]
        last = self.conversation[self.turn_start] if self.conversation else {}
        question = without_attachments(last.get("content") or "")
        if last.get("role") != "user" or not question or not hub.available("bible"):
            return []
        if hub.switch_on("bible", self.req):                              # ② 성경 우선
            return [(BIBLE_SEARCH, {"query": question})]
        refs = dict.fromkeys(str(ref) for ref, _ in find_refs(question, full_names_only=True))   # ③ 장절 (같은 것은 한 번)
        return [(BIBLE_READ, {"reference": ref}) for ref in list(refs)[:MAX_AUTO_REFS]]

    async def run_bible_first(self, calls: list[tuple[str, dict]]) -> AsyncIterator[dict]:
        """성경 도구를 먼저 실행한다.

        모델이 직접 부른 것처럼 '도구 요청 + 결과'를 대화에 붙인다.

        Args:
            calls: bible_first_calls 가 고른 도구 요청들.

        Yields:
            화면에 보낼 이벤트.
        """
        if not hub.available("bible"):
            yield {"notice": f"성경 DB 를 쓸 수 없어 일반 답변으로 진행합니다 ({BIBLE.prefix} 검색 꺼짐)."}
            return
        self.system += "\n\n" + render_prompt(BIBLE.mode_prompt, "bible")
        self.conversation.append({"role": "assistant", "content": "",
                                  "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls]})
        for name, args in calls:
            yield {"tool_call": {"name": name, "arguments": args, "step": 0}}
            result = await self.call_tool(name, args)
            yield tool_result_event(name, result)
            self.conversation.append({"role": "tool", "tool_name": name, "content": result.text})

    # ── ③ 초안 확인 ───────────────────────────────────────────
    def lies_about_drawing(self) -> bool:
        """그림이 없는데 그렸다고 한 답인지."""
        return self.can_paint and not self.downloads and says_drawn(self.question, self.reply.content)

    def needs_drawing(self) -> bool:
        """그림 도구를 부르도록 다시 시킬지 정한다.

        그렸다고 하는 말은 여러 가지라 다 알아낼 수 없다 (실측) → 분명히 그려 달라고 했는데 도구를 한 번도 부르지 않았으면,
        무엇이라고 답했든 한 번은 다시 시킨다 (짧게 되묻는 답은 둔다).
        """
        if self.is_last_step or self.paint_retries >= PAINT_RETRIES or PAINT_TOOL not in self.tool_names():
            return False
        if self.lies_about_drawing():
            return True
        answer = self.reply.content.strip()
        asks_back = answer.endswith("?") and len(answer) < ASK_BACK_CHARS
        return (self.paint_retries == 0 and PAINT_TOOL not in self.used_tools and not self.downloads
                and bool(DRAW_NOW.search(self.question)) and not asks_back)

    def tool_names(self) -> list[str]:
        return [t["function"]["name"] for t in self.choose_tools()]

    def needs_empty_retry(self) -> bool:
        """빈 답이라 다시 부를지 정한다.

        gemma4 는 도구 결과를 받은 뒤 가끔 빈 답을 내고 끝난다 → 한 번만 다시 부른다.
        """
        return not self.reply.content.strip() and not self.retried_empty and not self.is_last_step

    def needs_quick_check(self) -> bool:
        """거짓말 검사를 할지 정한다.

        처음 답과, 걸려서 다시 쓴 답만 검사한다. 다시 답할 수 없는 마지막 단계에서는 하지 않는다.
        """
        return (AGENT.quick_check and bool(PROMPTS.quick_check) and bool(self.reply.content.strip())
                and not self.is_last_step and not self.check and (not self.lies or (len(self.lies) == 1 and bool(self.lies[0]))))

    async def find_lies(self) -> list[str]:
        lies = await quick_check(self.client, self.req.model, self.conversation, self.turn_start, self.reply.content)
        if self.must_draw:                # 그림은 답이 끝난 뒤에 그리기도 한다 (draw_answer) → 그렸다는 말이 거짓이 아니다
            lies = [name for name in lies if name != "undone"]
        self.lies.append(lies)
        return lies

    def needs_check(self) -> bool:
        """답변 점검을 할지 정한다.

        점검은 한 질문에 한 번만. 사용자가 켜지 않았으면 틀리기 쉬운 답만 한다.
        """
        if not self.reply.content.strip() or self.check or self.is_last_step:
            return False
        if check_enabled(self.req):
            return True
        self.check_why = auto_check_reason(self.conversation, self.turn_start, self.reply.content)
        return bool(self.check_why)

    async def review(self) -> AsyncIterator[dict]:
        """초안을 점검한다.

        고칠 점이 있으면 초안과 고칠 점을 대화에 붙여 모델이 다시 쓰게 한다.

        Yields:
            화면에 보낼 이벤트.
        """
        why = {"why": self.check_why} if self.check_why else {}
        yield {"check": {"status": "running", **why}}
        self.timing = {**self.timing, "check": True}         # 자동으로 점검한 답도 '점검한 답'의 시간으로 남긴다
        self.check = await check_answer(self.client, self.req, self.conversation, self.turn_start, self.reply.content) | why
        yield {"check": self.check}
        if self.check["status"] == "revise":
            self.draft, self.draft_notice = self.reply.content, DRAFT_SHOWN
            self.conversation.append({"role": "assistant", "content": self.draft})
            self.add_user_note(PROMPTS.check_retry.replace("{issues}", self.check["issues"]))

    def add_user_note(self, text: str) -> None:
        """모델에게만 하는 말을 대화에 붙인다.

        이번 질문 안에서만 쓰이고 화면 · DB 에는 남지 않는다.
        """
        self.conversation.append({"role": "user", "content": text})

    # ── 마무리 ────────────────────────────────────────────────
    async def finish(self) -> AsyncIterator[dict]:
        """답변을 저장하고 마지막 이벤트를 보낸다.

        답이 비었으면 다시 쓰기 전의 초안을, 그것도 없으면 오류를 보낸다.

        Yields:
            화면에 보낼 이벤트.
        """
        answer = self.reply.content
        if not answer.strip() and self.draft:
            answer = self.draft
            yield {"notice": self.draft_notice}
            yield {"content": answer}
        fixed = answer
        if found := stray_lines(fixed, self.conversation):       # 한국어 답에 섞인 중국어 · 일본어
            fixed = await remove_foreign(self.client, self.req.model, fixed, found)
        fixed = await fix_math(self.client, self.req.model, fixed)    # KaTeX 가 모르는 명령을 쓴 수식
        if fixed != answer:
            answer = fixed
            yield {"replace": answer}
        if answer.strip() and (visited := self.sources.visited_list(answer)):
            answer += visited
            yield {"content": visited}
        if self.must_draw and not self.drawn:
            if answer.strip():
                async with aclosing(self.draw_answer(answer)) as events:
                    async for event in events:
                        yield event
            if not self.drawn:
                yield {"notice": "인포그래픽을 그리지 못했습니다. 내용을 줄이거나 다시 요청해 주세요."}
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
                "lies": self.lies, "downloads": self.downloads, "picture": self.picture,
                "switches": {s: hub.switch_on(s, self.req) for s, c in hub.servers.items() if c.switch}}

    def done_event(self, saved: bool) -> dict:
        """마지막 이벤트를 만든다.

        Ollama 의 마지막 조각(stats)으로 실제 입력 토큰 수와 초당 토큰 수를 낸다.

        Args:
            saved: DB 에 정말 저장됐는지.

        Returns:
            {"done": true, …} 이벤트.
        """
        stats = self.reply.stats
        done = {"done": True, "steps": self.step, "saved": saved, "dropped": self.dropped}
        if self.picture:
            done["picture"] = self.picture
        if self.check:
            done["check_status"] = self.check["status"]
        if stats.get("prompt_eval_count"):
            done["prompt_tokens"] = stats["prompt_eval_count"]
        count, duration = stats.get("eval_count"), stats.get("eval_duration")   # duration 단위: ns
        if count and duration:
            done["tokens_per_sec"] = round(count / duration * 1e9, 1)
        return done


def tool_result_event(name: str, result: ToolOutput) -> dict:
    """도구 결과를 화면 이벤트로 바꾼다."""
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
    """AgentTurn 을 돌려 NDJSON 으로 흘려보낸다.

    Args:
        req: 화면이 보낸 질문과 대화.
        user_id: 질문한 사용자의 id.

    Yields:
        NDJSON 한 줄. 어떤 오류가 나도 예외 대신 {"error"} 이벤트로 알리고 끝낸다.
    """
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
