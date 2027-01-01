"""대화이력 : 목록 · 검색 · 열기 · 고정 · 삭제 · 전체 삭제 · 공유 (화면은 static/js/history.js · history_menu.js).

  GET    /api/history?before=시각   한 쪽씩 (최근 순). 고정한 대화는 첫 쪽에만 따로 담아 보낸다
  POST   /api/history/search       {text, before} 찾는 글이 들어 있는 대화만. 모양은 목록과 같다
  GET    /api/history/{id}         대화 하나
  DELETE /api/history/{id}         삭제 (공유 링크도 함께 사라진다)
  POST   /api/history/clear        전체 삭제. 고정한 대화는 남긴다
  PUT · DELETE /api/history/{id}/pin     고정 · 고정 해제
  POST · DELETE /api/history/{id}/share  공유 링크 만들기 · 없애기
  GET    /share/{token}            공유 화면 (로그인 없이 열린다 : auth.py 의 OPEN_PREFIX)

공유
- 링크를 아는 사람은 누구나 볼 수 있다. 주소의 token 은 추측할 수 없는 무작위 값이다.
- 공유를 누른 때까지의 대화만 보인다. 그 뒤에 나눈 대화는 다시 공유를 눌러야 같은 링크에 더해진다.
- '/file' · '/remote' 의 기록은 보이지 않는다. 그것만 있는 대화는 공유할 수 없다.
- 다른 사람이 쓴 글을 이 사이트의 주소로 보여 주는 화면이라, SHARE_POLICY 로 정해 둔 스크립트만 실행되게 한다.
"""

import json
import re
import unicodedata

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from chatbot.auth import User, current_user
from chatbot.database import ATTACH_MARK, db
from chatbot.jobs import jobs
from chatbot.latex import macros as math_macros
from chatbot.public_pages import fill, read_page, static_version
from config import CONFIG, user_folder

HISTORY_PAGE = 50      # 한 번에 몇 개씩 보낼지

# 공유 화면이 쓸 수 있는 것 : 이 사이트의 js · css 와, share.html 이 부르는 jsDelivr 의 정해진 파일
CDN = "https://cdn.jsdelivr.net"
SHARE_POLICY = "; ".join([
    "default-src 'none'",
    f"script-src 'self' {CDN}/npm/katex@0.16.11/dist/ {CDN}/npm/marked@12.0.2/ {CDN}/npm/dompurify@3.1.6/dist/",
    f"style-src 'self' 'unsafe-inline' {CDN}",        # KaTeX 는 수식마다 style 속성을 쓴다
    f"font-src {CDN}", "img-src 'self' data:", "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'",
])
SHARE_HEADERS = {
    "Content-Security-Policy": SHARE_POLICY,
    "Cache-Control": "no-store",                      # 공유를 취소하면 바로 안 보이게
    "Referrer-Policy": "no-referrer",                 # 대화 속 링크를 눌러도 공유 주소가 넘어가지 않게
    "X-Robots-Tag": "noindex, nofollow",
    "X-Content-Type-Options": "nosniff",
}


def require_db() -> None:
    if not db.available:
        raise HTTPException(503, "DB 에 연결되지 않아 대화이력을 쓸 수 없습니다.")


router = APIRouter(dependencies=[Depends(require_db)])


def found[T](value: T | None) -> T:
    """값이 비어 있으면(없거나 다른 사용자의 대화면) 404 로 끝낸다.

    Args:
        value: DB 가 돌려준 값.

    Returns:
        비어 있지 않은 value.

    Raises:
        HTTPException: 값이 비어 있을 때 (404).
    """
    if not value:
        raise HTTPException(404, "대화를 찾을 수 없습니다.")
    return value


# ── 자기 대화 ─────────────────────────────────────────────────
@router.get("/api/history")
async def history_list(before: AwareDatetime | None = None, user: User = Depends(current_user)) -> dict:
    """대화 목록을 한 쪽씩 돌려준다.

    Args:
        before: 이 시각보다 먼저 쓴 대화만. 비우면 첫 쪽.
        user: 로그인한 사용자.

    Returns:
        고정한 대화(pinned) · 대화들(sessions) · 다음 쪽이 있는지(more) · '전체 삭제'가 지울 대화 수(total. 첫 쪽에만 맞는 값).
        more 가 참이면 마지막 대화의 updated_at 을 before 로 다시 부른다.
    """
    rows = await db.list_sessions(user.id, before, HISTORY_PAGE + 1)     # 하나 더 읽어 다음 쪽이 있는지 안다
    pinned = [] if before else await db.list_pinned(user.id)
    total = 0 if before else len(await db.unpinned_ids(user.id))
    return {"pinned": pinned, "sessions": rows[:HISTORY_PAGE], "more": len(rows) > HISTORY_PAGE, "total": total}


class HistorySearch(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=200)          # 단어나 문구. 빈칸까지 쓴 그대로 찾는다 (대문자 · 소문자는 가리지 않는다)
    before: AwareDatetime | None = None


# 찾는 글을 주소에 넣지 않으려고 POST 로 받는다 (주소는 여러 곳의 접속 기록에 남는다)
@router.post("/api/history/search")
async def history_search(req: HistorySearch, user: User = Depends(current_user)) -> dict:
    """제목이나 질문 · 답변에 찾는 글이 들어 있는 대화를 한 쪽씩 돌려준다."""
    text = unicodedata.normalize("NFC", req.text)            # 맥에서 복사한 파일 이름은 한글 자모가 풀려 있다
    rows = await db.list_sessions(user.id, req.before, HISTORY_PAGE + 1, text)
    pinned = [] if req.before else await db.list_pinned(user.id, text)
    return {"pinned": pinned, "sessions": rows[:HISTORY_PAGE], "more": len(rows) > HISTORY_PAGE}


# DELETE /api/history 로 하지 않는다 : 대화 하나를 지우는 주소에서 id 가 빠지면 전체가 지워진다
@router.post("/api/history/clear")
async def history_clear(user: User = Depends(current_user)) -> dict:
    """고정하지 않은 대화를 모두 지운다. 아직 저장되지 않은 대화(첫 답을 만드는 중)는 그대로 둔다."""
    await jobs.cancel_conversation(user.id, *await db.unpinned_ids(user.id))
    return {"deleted": await db.clear_sessions(user.id)}


@router.get("/api/history/{session_id}")
async def history_open(session_id: str, user: User = Depends(current_user)) -> dict:
    messages = found(await db.load_session(user.id, session_id))
    folder = user_folder(CONFIG.tools.files.path, user.id)
    for m in messages:                           # 오래돼 지워진 파일은 뺀다 (tools.files.keep)
        m["downloads"] = [name for name in m["downloads"] if (folder / name).is_file()]
    return {"messages": messages}


@router.delete("/api/history/{session_id}")
async def history_delete(session_id: str, user: User = Depends(current_user)) -> dict:
    await jobs.cancel_conversation(user.id, session_id)   # 만드는 중인 답이 나중에 저장되면 지운 대화가 되살아난다
    found(await db.delete_session(user.id, session_id))
    return {"ok": True}


@router.put("/api/history/{session_id}/pin")
async def history_pin(session_id: str, user: User = Depends(current_user)) -> dict:
    found(await db.set_pinned(user.id, session_id, True))
    return {"ok": True}


@router.delete("/api/history/{session_id}/pin")
async def history_unpin(session_id: str, user: User = Depends(current_user)) -> dict:
    found(await db.set_pinned(user.id, session_id, False))
    return {"ok": True}


@router.post("/api/history/{session_id}/share")
async def history_share(session_id: str, user: User = Depends(current_user)) -> dict:
    token = found(await db.share_session(user.id, session_id))
    if not await db.load_shared(token):
        await db.unshare_session(user.id, session_id)
        raise HTTPException(400, "/file 과 /remote 의 내용은 공유할 수 없습니다. 이 대화에는 그 밖의 대화가 없습니다.")
    return {"path": "/share/" + token}


@router.delete("/api/history/{session_id}/share")
async def history_unshare(session_id: str, user: User = Depends(current_user)) -> dict:
    found(await db.unshare_session(user.id, session_id))
    return {"ok": True}


# ── 공유 화면 ─────────────────────────────────────────────────
def shared_message(message: dict) -> dict:
    """메시지를 공유 화면에 보낼 모양으로 바꾼다.

    첨부 문서는 원래 이름만 남긴다 (서버에 저장한 파일 이름은 뺀다).
    """
    text, docs = message["content"], []
    if message["role"] == "user":
        text, _, names = text.partition(f"\n\n{ATTACH_MARK}\n")
        docs = re.findall(r"\(원래 이름: (.+)\)$", names, re.MULTILINE)
    return {"role": message["role"], "text": text, "docs": docs, "images": message["images"]}


@router.get("/share/{token}", response_class=HTMLResponse)
async def share_page(token: str) -> HTMLResponse:
    messages = await db.load_shared(token)
    data = {"messages": [shared_message(m) for m in messages or []], "math_macros": math_macros()}
    # '<' 를 바꿔 두면 대화에 '</script>' 가 있어도 데이터 칸이 끝나지 않는다
    page = fill(read_page("share.html"), "공유된 대화", VERSION=static_version(),
                DATA=json.dumps(data, ensure_ascii=False).replace("<", "\\u003c"))
    page.status_code = 200 if messages else 404
    page.headers.update(SHARE_HEADERS)
    return page
