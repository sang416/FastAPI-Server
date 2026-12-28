"""대표 질문을 실제 에이전트(chatbot/agent.py)에게 묻고, 답과 도구 결과 전문을 받는다."""

import asyncio
import base64
import json
import shutil
import time
from collections.abc import Callable
from contextlib import AsyncExitStack, aclosing
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from chatbot import external, ollama
from chatbot.agent import INFO_TOOL, AgentTurn
from chatbot.database import db
from chatbot.mcp_hub import hub
from chatbot.schema import ChatRequest, Message
from chatbot.tool_result import ToolOutput
from chatbot.uploads import save_upload
from config import CONFIG, user_folder

HERE = Path(__file__).parent
FILES = HERE / "files"
USER = "eval"                 # 채점용 사용자 id. 진짜 사용자(owner · g-…)와 겹치지 않는다
LIMIT_SEC = 420               # 질문 하나를 기다리는 최대 시간
WEEKDAYS = "월화수목금토일"


def load_questions(only: list[str] | None = None, core: bool = False) -> list[dict]:
    questions = json.loads((HERE / "questions.json").read_text(encoding="utf-8"))["questions"]
    if unknown := set(only or ()) - {q["id"] for q in questions}:
        raise SystemExit(f"없는 질문입니다: {', '.join(sorted(unknown))}")
    return [q for q in questions if (not only or q["id"] in only) and (not core or q.get("core"))]


def make_request(q: dict, model: str, think: bool, reflect: bool) -> ChatRequest:
    """질문을 화면이 보내는 것과 같은 요청으로 바꾼다.

    session_id 가 없으므로 DB 에 저장되지 않는다.
    """
    text = q["question"]
    if names := q.get("attach"):
        saved = [save_upload(USER, (FILES / n).read_bytes(), n, Path(n).suffix) for n in names]
        text += f"\n\n{CONFIG.upload.attach_mark}\n" + "\n".join(f"- {s['name']}  (원래 이름: {s['original']})" for s in saved)
    images = [base64.b64encode((FILES / q["image"]).read_bytes()).decode()] if q.get("image") else None
    before = [Message(role=role, content=said) for turn in q.get("history", []) for role, said in zip(("user", "assistant"), turn)]
    return ChatRequest(messages=[*before, Message(role="user", content=text, images=images)],
                       model=model, think=think, reflect=reflect, switches=q.get("switches", {}))


async def ask_one(client: httpx.AsyncClient, q: dict, req: ChatRequest, pictures: Path) -> dict:
    """질문 하나를 묻고 답과 걸린 시간, 도구 결과를 받는다.

    Args:
        client: Ollama 를 부를 HTTP 클라이언트.
        q: 대표 질문 (questions.json 의 항목).
        req: 보낼 요청.
        pictures: 그린 그림을 모아 둘 폴더.

    Returns:
        답과 측정값. 오류가 나도 예외 대신 error 에 적는다.
    """
    calls: list[dict] = []
    real_call = hub.call

    async def recorded_call(name: str, args: object, *rest: Any, **more: Any) -> ToolOutput:
        """화면 이벤트에는 결과의 앞부분만 있어서 전문을 여기서 적는다."""
        result = await real_call(name, args, *rest, **more)
        calls.append({"name": name, "args": args, "error": result.error, "text": result.text})
        return result

    now = datetime.now()
    out = {"id": q["id"], "answer": "", "raw": "", "first_sec": None, "error": "", "notices": [],
           "date": f"{now.month}월 {now.day}일", "weekday": WEEKDAYS[now.weekday()] + "요일"}
    turn, start, text, raw, downloads = AgentTurn(req, client, USER), time.monotonic(), "", None, []
    hub.call = recorded_call
    try:
        async with asyncio.timeout(LIMIT_SEC), aclosing(turn.run()) as events:
            async for e in events:
                if "past_seconds" in e:                       # 예상 시간 (이 이벤트의 check 는 점검 결과가 아니라 켰는지다)
                    continue
                if e.get("content"):
                    out["first_sec"] = out["first_sec"] or round(time.monotonic() - start, 2)
                    text += e["content"]
                elif "replace" in e:
                    raw, text = (text if e["replace"] else None), e["replace"]
                elif "tool_call" in e or "check" in e and e["check"]["status"] == "revise":
                    text = ""                                 # 도구를 부르기 전에 한 말 · 고치기 전 초안은 답이 아니다
                elif "tool_result" in e:
                    downloads += e["tool_result"]["downloads"]
                elif "notice" in e:
                    out["notices"].append(e["notice"])
                elif "error" in e:
                    out["error"] = e["error"]
                elif e.get("done"):
                    out |= {k: e.get(k) for k in ("steps", "tokens_per_sec", "prompt_tokens")}
    except TimeoutError:
        out["error"] = f"{LIMIT_SEC}초 안에 끝나지 않음"
    except Exception as e:                                    # 질문 하나 때문에 나머지를 멈추지 않는다
        out["error"] = repr(e)
    finally:
        hub.call = real_call
    out |= {"seconds": round(time.monotonic() - start, 2), "answer": text.strip(),
            "raw": (text if raw is None else raw).strip(), "calls": calls, "picture": None}
    if images := [d for d in downloads if d.endswith(".png")]:
        pictures.mkdir(parents=True, exist_ok=True)
        shutil.copy(user_folder(CONFIG.tools.files.path, USER) / images[-1], pictures / f"{q['id']}.png")
        out["picture"] = next(c["args"] for c in reversed(calls) if c["name"] == INFO_TOOL and not c["error"])
    return out


def clean_up() -> None:
    """채점하면서 만든 첨부 · 그림 · 노트를 지운다 (사용자 'eval' 의 폴더만)."""
    for base in (CONFIG.upload.path, CONFIG.tools.files.path, CONFIG.tools.notes.path):
        shutil.rmtree(user_folder(base, USER), ignore_errors=True)


async def ask_all(questions: list[dict], model: str, think: bool, reflect: bool, pictures: Path,
                  save: Callable[[dict], object]) -> None:
    """질문들을 차례로 묻는다.

    Args:
        questions: 대표 질문들.
        model: 답할 모델.
        think: 추론을 켤지.
        reflect: 답변 점검을 켤지.
        pictures: 그린 그림을 모아 둘 폴더.
        save: 질문 하나가 끝날 때마다 답을 받는 함수.
    """
    if external.is_external(model):
        external.USERS.add(USER)                              # 없으면 집 모델이 대신 답해 채점이 틀린다
    await db.connect()                                        # 성경 검색에 쓴다
    try:
        async with AsyncExitStack() as stack, httpx.AsyncClient(timeout=ollama.TIMEOUT) as client:
            await hub.connect(stack)
            # 모델을 올리는 시간(30초쯤)과 시스템 프롬프트를 처음 읽는 시간이 첫 질문의 속도에 들어가지 않게 한 번 불러 둔다
            await ask_one(client, {"id": "warm-up"}, ChatRequest(messages=[Message(role="user", content="안녕")], model=model, think=False), pictures)
            for number, q in enumerate(questions, 1):
                answer = await ask_one(client, q, make_request(q, model, think, reflect), pictures)
                save(answer)
                print(f"[{number}/{len(questions)}] {q['id']:<16} {answer['seconds']:6.1f}초  도구 {len(answer['calls'])}번"
                      f"{'  그림' if answer['picture'] else ''}{'  오류: ' + answer['error'] if answer['error'] else ''}", flush=True)
    finally:
        hub.clear()
        await db.close()
        clean_up()
