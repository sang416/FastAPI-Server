/* =====================================================================
   대화이력 : 메뉴 자리에 지난 대화 목록을 보여 주고, 고른 대화를 연다
   ---------------------------------------------------------------------
   GET /api/history?before=시각  { pinned, sessions: [{id, title, updated_at, shared}], more, total }   title = 첫 질문의 앞부분, shared = 공유 중인지
                                 pinned = 고정한 대화 (모양은 sessions 와 같다. 첫 쪽에만 온다) → 목록 위에 늘 보인다
   POST /api/history/search      { text, before } → 위와 같은 모양 (total 없음). 제목이나 질문 · 답변에 text 가 들어 있는 대화만
   GET /api/history/{id}         { messages: [{role, content, images, downloads, picture, local}] }   images = 붙였던 이미지 수
                                 local = '/file' · '/remote' 의 기록 (local.js 가 그린다. 이어서 물어도 모델에게 보내지 않는다)
   고정 · 공유 · 삭제 메뉴와 '전체 삭제'는 history_menu.js
   연 대화는 이어서 질문할 수 있다 (같은 대화 id 로 저장된다).
   ===================================================================== */
const historyView = document.getElementById("historyView");
const historyList = document.getElementById("historyList");
const historyPinned = document.getElementById("historyPinned");
const historyHead = document.getElementById("historyHead");
const historySearchBtn = document.getElementById("historySearchBtn");
const historySearch = document.getElementById("historySearch");
const historyQuery = document.getElementById("historyQuery");
let searchText = "";         // 지금 목록을 거른 글. 비어 있으면 모두 보인다
let searchTimer = null;
let listTurn = 0;            // 목록을 새로 받을 때마다 1씩 늘린다 → 늦게 온 옛 응답을 버린다
let openTurn = 0;            // 대화를 열거나 바꿀 때마다 (새 대화 · 질문 전송도) → 늦게 온 대화가 화면을 덮지 않게

/** 메뉴 내용과 대화이력을 맞바꾼다. */
function showHistory(open) {
  menuMain.hidden = open;
  historyView.hidden = !open;
  if (!open) setSearch(false);
  document.dispatchEvent(new Event("menuchange"));
  if (open) loadHistory();
}
/** 펼쳐 둔 대화이력이 있으면 목록을 새로 받는다. */
function refreshHistory() {
  if (!historyView.hidden) loadHistory();
}
document.getElementById("historyOpen").addEventListener("click", () => showHistory(true));
document.getElementById("historyBack").addEventListener("click", () => showHistory(false));

/* ----- 검색 : '검색'을 누르면 입력칸이 나오고, 쓰는 대로(또는 Enter) 그 글이 들어 있는 대화만 보인다 ----- */
function setSearch(open) {
  historySearch.hidden = !open;
  historyHead.classList.toggle("searching", open);
  historySearchBtn.textContent = open ? "닫기" : "검색";
  historySearchBtn.setAttribute("aria-expanded", String(open));
  if (open) return historyQuery.focus();
  historyQuery.value = "";
  runSearch();                                   // 전체 목록으로 돌아간다
}
function runSearch() {
  clearTimeout(searchTimer);
  const text = historyQuery.value.trim();
  if (text === searchText) return;
  searchText = text;
  refreshHistory();
}
historySearchBtn.addEventListener("click", () => setSearch(historySearch.hidden));
historyQuery.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(runSearch, 300);      // 글자마다 찾지 않고, 잠깐 멈추면 찾는다
});
historySearch.addEventListener("submit", (e) => {
  e.preventDefault();
  runSearch();
});
historyQuery.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !e.isComposing) setSearch(false);
});

/** 목록의 한 쪽을 받는다. */
function fetchHistory(before) {
  if (!searchText) return fetch("/api/history" + (before ? "?before=" + encodeURIComponent(before) : ""));
  return fetch("/api/history/search", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text: searchText, before }),
  });
}

/** 오늘이면 시각, 올해면 월 · 일, 아니면 연도까지 */
function whenText(iso) {
  const at = new Date(iso);
  const now = new Date();
  if (at.toDateString() === now.toDateString()) {
    return at.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit", hour12: false });
  }
  const year = at.getFullYear() === now.getFullYear() ? undefined : "2-digit";
  return at.toLocaleDateString("ko-KR", { year, month: "numeric", day: "numeric" });
}

function historyNote(text) {
  const note = document.createElement("p");
  note.className = "note-line";
  note.textContent = text;
  return note;
}

/** 목록의 한 줄 : 질문 앞부분(넘치면 …) + 날짜 + ⋯ (추가 메뉴. 마우스가 없는 기기에서는 줄을 길게 누른다) */
function makeHistoryItem(session) {
  const item = document.createElement("div");
  item.className = "history-item";
  item.dataset.id = session.id;
  item.dataset.at = session.updated_at;
  item.title = session.title;
  item.classList.toggle("shared", session.shared);              // 추가 메뉴에 '공유 취소'가 나온다
  const open = document.createElement("button");
  open.type = "button";
  open.className = "open";
  const title = document.createElement("span");
  title.className = "title";
  title.textContent = session.title;
  const when = document.createElement("span");
  when.className = "when";
  when.textContent = whenText(session.updated_at);
  open.append(title, when);
  open.addEventListener("click", () => openConversation(session.id));
  const dots = document.createElement("button");
  dots.type = "button";
  dots.className = "dots";
  dots.textContent = "⋯";
  dots.setAttribute("aria-label", "추가 메뉴");
  dots.addEventListener("click", () => {
    const { left, bottom } = dots.getBoundingClientRect();
    openHistoryMenu(item, left, bottom - 4);     // history_menu.js
  });
  item.append(open, dots);
  return item;
}

function isPinned(row) {
  return row.parentElement === historyPinned;
}

/** 대화를 공유했거나 취소했다. 그새 목록을 새로 받았을 수 있어 줄을 id 로 찾는다. */
function markShared(id, shared) {
  for (const item of historyView.querySelectorAll(".history-item")) {
    if (item.dataset.id === id) item.classList.toggle("shared", shared);
  }
}

/** 줄을 고정 칸의 맨 아래로, 또는 고정을 풀어 목록의 제 날짜 자리로 옮긴다. */
function placeRow(row, pin) {
  if (pin) {
    historyPinned.append(row);
  } else {
    const older = [...historyList.children].find((el) => el.dataset.at && new Date(el.dataset.at) < new Date(row.dataset.at));
    const more = historyList.querySelector(".history-more");
    if (older) older.before(row);
    else if (more) row.remove();                 // 아직 받지 않은 쪽에 있을 대화다 → '더 보기'를 누르면 나온다
    else historyList.append(row);
  }
  showIfEmpty();
}

function emptyNote() {
  return historyNote(searchText ? "검색된 대화가 없습니다." : "저장된 대화가 없습니다.");
}

function removeRow(row) {
  row.remove();
  showIfEmpty();
}

/** 목록이 비었으면 안내를 보여 주고, 아니면 지운다. */
function showIfEmpty() {
  historyList.querySelector(".note-line")?.remove();
  if (!historyView.querySelector(".history-item, .history-more")) historyList.append(emptyNote());
}

/** 지금 열려 있는 대화를 목록에서 표시한다. */
function markCurrent() {
  for (const item of historyView.querySelectorAll(".history-item")) {
    item.classList.toggle("current", item.dataset.id === sessionId);
  }
}

/** 목록을 받는다. before 가 있으면 그보다 오래된 것을 이어 붙인다. */
async function loadHistory(before) {
  const turn = ++listTurn;
  if (!before) historyList.replaceChildren(historyNote("불러오는 중…"));
  const tail = historyList.lastElementChild;     // "불러오는 중…" 또는 "더 보기" → 받은 것으로 바꾼다
  let items;
  let pinnedItems = null;
  try {
    const res = await fetchHistory(before);
    if (!res.ok) throw new Error(await errorText(res));
    const { pinned, sessions, more } = await res.json();
    if (!before) pinnedItems = pinned.map(makeHistoryItem);
    items = sessions.map(makeHistoryItem);
    if (more) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "history-more";
      button.textContent = "더 보기";
      button.addEventListener("click", () => {
        button.disabled = true;
        loadHistory(sessions.at(-1).updated_at);
      });
      items.push(button);
    }
    if (!items.length && !before && !pinned.length) items = [emptyNote()];
  } catch (e) {
    items = [historyNote("대화이력을 불러오지 못했습니다: " + e.message)];
    if (before) {                                // 이어 받기 실패 → 단추를 남겨 다시 누를 수 있게
      tail.disabled = false;
      items.push(tail);
    }
  }
  if (turn !== listTurn) return;
  if (pinnedItems) historyPinned.replaceChildren(...pinnedItems);
  historyList.querySelectorAll(".note-line").forEach((note) => note !== tail && note.remove());
  if (tail.isConnected) tail.replaceWith(...items);
  else historyList.append(...items);
  markCurrent();
}

/** 저장된 질문 글 → { text, docs }  (app.js 의 withAttachmentList 가 붙인 첨부 목록을 떼어 낸다) */
function splitAttachments(content) {
  const [text, names] = content.split("\n\n" + CFG.attach_mark + "\n");
  const docs = (names || "").split("\n").map((line) => line.match(/\(원래 이름: (.+)\)$/)).filter(Boolean);
  return { text, docs: docs.map((m) => ({ original: m[1] })) };
}

/** 저장된 메시지 하나를 말풍선으로 그린다. */
function showSavedMessage({ role, content, images, downloads = [], local }) {
  if (local) {
    if (role === "user") addMessage("user", content);
    else showSavedLocal(content, local);         // local.js
  } else if (role === "user") {
    const { text, docs } = splitAttachments(content);
    const bubble = addMessage("user", text, [], docs);
    if (images) {
      const note = document.createElement("div");
      note.className = "lost-images";
      note.textContent = `이미지 ${images}장 (저장되지 않음)`;
      bubble.prepend(note);
    }
  } else {
    const answer = document.createElement("div");
    answer.className = "md";
    answer.innerHTML = renderMarkdown(content);
    addMessage("assistant", "").append(answer, ...downloads.map(makeDownloadLink));      // bubbles.js
  }
}

/** 지난 대화를 화면에 열고, 이어서 질문할 수 있게 한다. */
async function openConversation(id) {
  if (id === sessionId) return leaveMenu();      // 이미 열려 있다
  const turn = ++openTurn;
  let messages;
  try {
    const res = await fetch("/api/history/" + encodeURIComponent(id));
    if (!res.ok) throw new Error(await errorText(res));
    messages = (await res.json()).messages;
  } catch (e) {
    if (turn === openTurn) alert("대화를 열지 못했습니다: " + e.message);
    return;
  }
  if (turn !== openTurn) return;                 // 그새 다른 대화를 골랐거나 질문을 보냈다
  if (controller && !confirm("답변을 만드는 중입니다. 멈추고 이 대화를 열까요?")) return;
  switchConversation(id, messages.filter((m) => !m.local).map(({ role, content, picture }) => ({ role, content, picture })));   // app.js
  list.replaceChildren();
  messages.forEach(showSavedMessage);
  scrollDown();
  for (const image of list.querySelectorAll(".picture img")) image.addEventListener("load", scrollDown, { once: true });   // 그림이 늦게 와 밀린 만큼 다시
  leaveMenu();
}
