/* =====================================================================
   대화이력의 추가 메뉴 : 고정 · 공유 · 공유 취소(공유 중인 대화만) · 삭제, 그리고 제목 줄의 '전체 삭제'
   ---------------------------------------------------------------------
   마우스   줄에 올리면 시간 오른쪽에 ⋯ 이 보이고, 누르면 열린다 (단추는 history.js 의 makeHistoryItem)
   손가락   줄을 길게 누르면(HOLD_MS) 열린다
   서버 주소는 chatbot/history.py 맨 위.
   ===================================================================== */
const historyMenu = document.getElementById("historyMenu");  // <dialog> : 바깥을 누르거나 Esc 로 닫힌다
const toast       = document.getElementById("toast");
const HOLD_MS = 500;
let menuRow = null;          // 추가 메뉴를 연 줄

/** (x, y) 옆에 추가 메뉴를 연다. 화면을 벗어나면 안쪽으로 옮긴다. */
function openHistoryMenu(row, x, y) {
  menuRow = row;
  row.classList.add("menu-open");
  historyMenu.querySelector("[data-do=pin] span").textContent = isPinned(row) ? "고정 해제" : "고정";
  historyMenu.querySelector("[data-do=unshare]").hidden = !row.classList.contains("shared");
  historyMenu.showModal();
  const { width, height } = historyMenu.getBoundingClientRect();
  historyMenu.style.left = Math.max(8, Math.min(x, innerWidth - width - 8)) + "px";
  historyMenu.style.top = Math.max(8, y + height + 8 > innerHeight ? y - height - 8 : y + 8) + "px";
}
historyMenu.addEventListener("close", () => menuRow.classList.remove("menu-open"));
historyMenu.addEventListener("click", (e) => {
  const action = e.target.closest("button")?.dataset.do;
  if (!action && e.target !== historyMenu) return;
  historyMenu.close();
  if (action) historyActions[action](menuRow);
});


/* ----- 길게 누르기 ----- */
let holdTimer = null;        // 누르고 있는 동안만 값이 있다
let holdAt = null;           // 누르기 시작한 곳 {row, x, y}
let held = false;            // 길게 눌러 메뉴를 열었다 → 손을 뗄 때 생기는 click 은 버린다

function stopHold() {
  clearTimeout(holdTimer);
  holdTimer = null;
}
function finishHold() {
  stopHold();
  held = true;
  openHistoryMenu(holdAt.row, holdAt.x, holdAt.y);
}
document.addEventListener("pointerdown", (e) => {
  stopHold();
  held = false;
  const row = e.pointerType !== "mouse" && e.isPrimary && e.target.closest(".history-item");
  if (!row) return;
  holdAt = { row, x: e.clientX, y: e.clientY };
  holdTimer = setTimeout(finishHold, HOLD_MS);
}, true);
document.addEventListener("pointermove", (e) => {            // 목록을 끌어 올리는 중이면 길게 누르기가 아니다
  if (holdTimer && Math.hypot(e.clientX - holdAt.x, e.clientY - holdAt.y) > 10) stopHold();
});
document.addEventListener("pointerup", stopHold);
document.addEventListener("pointercancel", stopHold);
document.addEventListener("click", (e) => {
  if (!held) return;
  held = false;
  e.preventDefault();
  e.stopPropagation();
}, true);
historyView.addEventListener("contextmenu", (e) => {         // 안드로이드는 길게 누르면 글자 선택 메뉴를 띄운다
  if (!holdTimer && !held) return;                           // 마우스 오른쪽 단추는 그대로 둔다
  e.preventDefault();
  if (holdTimer) finishHold();
});


/* ----- 화면 아래에 잠깐 뜨는 안내 ----- */
let toastTimer = null;
/** action : 안내 옆의 단추 { label, run } (없어도 된다) */
function showToast(text, action) {
  toast.replaceChildren(text);
  if (action) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = action.label;
    button.addEventListener("click", () => { toast.hidden = true; action.run(); });
    toast.append(button);
  }
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, action ? 8000 : 3000);
}


/* ----- 고정 · 공유 · 삭제 ----- */
async function callHistory(method, row, path = "") {
  const res = await fetch("/api/history/" + encodeURIComponent(row.dataset.id) + path, { method });
  if (!res.ok) throw new Error(await errorText(res));
  return res.json();
}

/** 아직 오지 않은 글(promise)을 클립보드에 넣는다. 성공하면 true.
 *  사파리는 단추를 누른 바로 그때만 복사를 허락한다 → 자리를 먼저 잡아 두고 글은 오는 대로 넣는다. */
async function copyWhenReady(promise) {
  try {
    const blob = promise.then((text) => new Blob([text], { type: "text/plain" }));
    await navigator.clipboard.write([new ClipboardItem({ "text/plain": blob })]);
    return true;
  } catch (e) {
    return copyText(await promise);              // bubbles.js
  }
}

const historyActions = {
  async pin(row) {
    const pin = !isPinned(row);
    try {
      await callHistory(pin ? "PUT" : "DELETE", row, "/pin");
      placeRow(row, pin);                        // history.js
    } catch (e) {
      showToast((pin ? "고정하지 못했습니다: " : "고정을 풀지 못했습니다: ") + e.message);
    }
  },

  async share(row) {
    const link = callHistory("POST", row, "/share").then(({ path }) => {
      markShared(row.dataset.id, true);          // history.js. 링크를 복사하지 못해도 공유는 된 것이다
      return location.origin + path;
    });
    try {
      if (await copyWhenReady(link)) {
        showToast("공유 링크를 복사했습니다. 링크를 아는 사람은 누구나 이 대화를 볼 수 있습니다.",
                  { label: "공유 취소", run: () => historyActions.unshare(row) });
      } else {                                   // 복사를 막는 브라우저 : 링크를 보여 주고 다시 누르게 한다
        const url = await link;
        showToast(url, { label: "복사", run: async () => showToast((await copyText(url)) ? "공유 링크를 복사했습니다." : url) });
      }
    } catch (e) {
      showToast("공유하지 못했습니다: " + e.message);
    }
  },

  async unshare(row) {
    try {
      await callHistory("DELETE", row, "/share");
      markShared(row.dataset.id, false);
      showToast("공유를 취소했습니다. 링크가 더는 열리지 않습니다.");
    } catch (e) {
      showToast("공유를 취소하지 못했습니다: " + e.message);
    }
  },

  async delete(row) {
    if (!confirm(`'${row.title}' 대화를 삭제할까요?\n삭제하면 되돌릴 수 없고, 공유한 링크도 열리지 않습니다.`)) return;
    try {
      await callHistory("DELETE", row);
      removeRow(row);                            // history.js
      if (row.dataset.id === sessionId) startNewConversation();      // app.js : 보고 있던 대화를 지웠다
    } catch (e) {
      showToast("삭제하지 못했습니다: " + e.message);
    }
  },
};


/* ----- 전체 삭제 (고정한 대화는 남긴다) ----- */
const historyClear = document.getElementById("historyClear");

async function clearHistory() {
  const res = await fetch("/api/history");       // 몇 개를 지울지 지금 다시 센다 (목록은 한 쪽씩 받아 전체 수를 모른다)
  if (!res.ok) throw new Error(await errorText(res));
  const { pinned, total } = await res.json();
  if (!total) return showToast(pinned.length ? "지울 대화가 없습니다. 고정한 대화는 지우지 않습니다." : "지울 대화가 없습니다.");
  const kept = pinned.length ? `\n고정한 대화 ${pinned.length}개는 남습니다.` : "";
  if (!confirm(`대화 ${total}개를 모두 지울까요?\n지우면 되돌릴 수 없고, 공유한 링크도 열리지 않습니다.${kept}`)) return;
  const done = await fetch("/api/history/clear", { method: "POST" });
  if (!done.ok) throw new Error(await errorText(done));
  const { deleted } = await done.json();
  if (deleted.includes(sessionId)) startNewConversation();           // app.js : 보고 있던 대화도 지웠다
  refreshHistory();                              // history.js
  showToast(`대화 ${deleted.length}개를 지웠습니다.`);
}
historyClear.addEventListener("click", async () => {
  historyClear.disabled = true;                  // 두 번 눌리지 않게
  try {
    await clearHistory();
  } catch (e) {
    showToast("지우지 못했습니다: " + e.message);
  } finally {
    historyClear.disabled = false;
  }
});
