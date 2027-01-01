/* =====================================================================
   내 컴퓨터의 파일 : /file (보기) · /remote (고른 모델로 고치기)
   ---------------------------------------------------------------------
   Google 계정으로 로그인한 소유자만 쓴다 (CFG.local, 서버 chatbot/remote.py).
   여기서 주고받는 것은 대화이력(DB)에 남지만, 모델에게 보내는 기록(chatHistory)에는 넣지 않는다
   → 보통 질문을 하거나 외부 모델을 골라도 파일 내용이 딸려 가지 않는다.
   원격 제어 중에 모델이 고친 것은 '적용'을 눌러야 저장된다.
   ===================================================================== */
let remote = null;                       // 원격 제어 중이면 { folder, history: [], notes: [] }
const remoteBanner = document.getElementById("remoteBanner");

/** 전송한 글이 파일 명령이거나 원격 제어 중이면 여기서 처리하고 true. */
function handleLocal(text, images, docs) {
  const file = text.match(/^\/file(?:\s+([\s\S]*))?$/);
  const control = text.match(/^\/remote(?:-control)?(?:\s+([\s\S]*))?$/);      // 예전 이름 /remote-control 도 받는다
  if (!file && !control && !remote) return false;
  if (images.length || docs.length) { alert("파일 보기 · 원격 제어에서는 첨부를 쓸 수 없습니다. 첨부를 지우고 보내 주세요."); return true; }
  input.value = "";
  addMessage("user", text);
  if (!CFG.local) addLocalNote("Google 계정으로 로그인한 소유자만 쓸 수 있는 명령입니다.");
  else if (file) showFile((file[1] || "").trim());
  else if (control) switchRemote((control[1] || "").trim(), text);
  else askRemote(text);
  return true;
}

function addLocalNote(text) {
  const bubble = addMessage("assistant", text);
  scrollDown();
  return bubble;
}

/** 서버를 거치지 않고 화면이 바로 답한 명령을 대화이력에 남긴다. 남기지 못해도 명령은 그대로 된다. */
async function saveNote(text, answer) {
  try {
    await postJson("/api/local/note", { text, answer, session_id: sessionId });
    refreshHistory();                                 // history.js
  } catch (e) {
    console.warn("대화이력에 남기지 못했습니다.", e);
  }
}

/** 원격 제어 중에 쓴 다른 명령어(/web off · /html …)도 남긴다. 답은 방금 화면에 나온 말풍선이다. */
function saveRemoteCommand(text) {
  if (remote) saveNote(text, list.lastElementChild.querySelector(".bubble").textContent);
}

async function postJson(url, body) {
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  if (!res.ok) throw new Error(await errorText(res));
  return res.json();
}

function element(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;      // 파일 내용은 HTML 로 해석하지 않는다
  return el;
}

/* /file 화면과 /remote 의 수정 상자 색 : VS Code 의 Dark+. 바탕은 언제나 어둡고, 아래 종류의 파일은 글자에도 색을 입힌다.
   색칠 도구 Shiki 는 VS Code 와 같은 문법 파일을 쓴다. 코드 파일을 처음 열 때만 받는다 (받아 둔 파일 : chatbot/vendor.py). */
const CODE_LANGS = { py: "python", html: "html", css: "css", js: "javascript", json: "json", md: "markdown" };      // 확장자 → Shiki 의 언어 이름
const SHIKI = "/static/vendor/@shikijs";
let painter = null;

function loadPainter() {
  painter ??= (async () => {
    const [core, engine, theme, ...langs] = await Promise.all([
      import(`${SHIKI}/core@4.8.3/dist/index.mjs`),
      import(`${SHIKI}/engine-javascript@4.8.3/dist/index.mjs`),
      import(`${SHIKI}/themes@4.8.3/dist/dark-plus.mjs`),
      ...Object.values(CODE_LANGS).map((name) => import(`${SHIKI}/langs@4.8.3/dist/${name}.mjs`)),
    ]);
    return core.createHighlighterCore({
      themes: [theme.default],
      langs: langs.map((module) => module.default),
      engine: engine.createJavaScriptRegexEngine(),
    });
  })().catch((e) => { painter = null; throw e; });
  return painter;
}

/** 파일 이름에 맞는 Shiki 의 언어 이름. 색을 입히지 않는 종류면 undefined. */
function codeLang(path) {
  return CODE_LANGS[path.match(/\.(\w+)$/)?.[1].toLowerCase()];
}

/** 글을 줄마다 색 조각의 목록으로 나눈다. before 는 text 앞의 줄들 : 여러 줄 글 · 주석의 중간부터 봐도 색이 맞는다. */
async function codeTokens(text, lang, before) {
  const shiki = await loadPainter();
  return shiki.codeToTokensBase(text, { lang, theme: "dark-plus", grammarContextCode: before || undefined,
                                        tokenizeMaxLineLength: 5000 });       // 아주 긴 줄은 색 없이
}

/** 한 줄의 색 조각을 화면에 넣을 span 들로 바꾼다. */
function tokenSpans(line) {
  return line.map((token) => {
    const span = element("span", "", token.content);      // textContent : 파일 내용은 HTML 로 해석하지 않는다
    span.style.color = token.color;
    if (token.fontStyle & 1) span.style.fontStyle = "italic";      // Shiki 의 표시 : 1 기울임, 2 굵게 (마크다운의 제목 등)
    if (token.fontStyle & 2) span.style.fontWeight = "bold";
    return span;
  });
}

/** pre 의 글에 색을 입힌다. */
async function paintCode(pre, text, before, lang) {
  try {
    const lines = await codeTokens(text, lang, before);
    pre.replaceChildren(...lines.flatMap((line, i) => (i ? ["\n", ...tokenSpans(line)] : tokenSpans(line))));
  } catch (e) {
    console.warn("코드에 색을 입히지 못했습니다.", e);        // 색 없이 글은 그대로 보인다
  }
}

/** /file : 폴더 목록이나 파일 내용을 그대로 보여 준다 (모델을 거치지 않는다). */
async function showFile(path) {
  const bubble = addLocalNote("");
  try {
    drawFile(bubble, await postJson("/api/local/file", { path, session_id: sessionId }));
  } catch (e) {
    showError(bubble.appendChild(element("div")), e.message);
  }
  refreshHistory();
  scrollDown();
}

function drawFile(bubble, { title, text, note, before }) {
  const code = element("pre", "local-code dark", text);
  bubble.append(element("div", "local-title", title), code);
  const lang = codeLang(title);
  if (lang) paintCode(code, text, before, lang);
  if (note) bubble.appendChild(element("div", "meta", note));
  bubble.appendChild(makeCopyButton(text));
}

/** 대화이력에서 연 /file · /remote 의 답을 다시 그린다 (local 의 모양은 chatbot/remote.py 의 keep). */
function showSavedLocal(content, local) {
  if (local.kind === "note") return addMessage("assistant", content);
  const bubble = addMessage("assistant", "");
  if (local.kind === "file") return drawFile(bubble, { title: local.name, text: content, note: local.note });
  bubble.dataset.safe = "1";                     // askRemote 와 같게 : 이미지 · 링크를 뺀다
  const answer = bubble.appendChild(element("div", "md"));
  answer.innerHTML = renderMarkdown(content, {}, true);
  for (const change of local.proposals || []) {
    const card = bubble.appendChild(element("div", "proposal"));
    card.append(element("div", "local-title", (change.new ? "새 파일 · " : "수정 · ") + change.path), diffBox(change),
                element("div", "meta", "그때 제안한 수정입니다. 여기서는 적용할 수 없습니다."));
  }
}

/** /remote [폴더] : 켜기 · 폴더 바꾸기.  켜진 상태에서 그냥 치거나 off 를 붙이면 끝낸다. */
async function switchRemote(arg, text) {
  const answer = (note) => { addLocalNote(note); saveNote(text, note); };
  if (arg === "off" || (!arg && remote)) {
    answer(remote ? "원격 제어를 끝냈습니다." : "원격 제어 중이 아닙니다.");
    endRemote();
    return;
  }
  try {
    const { folder, full } = await postJson("/api/local/folder", { path: arg });
    remote = { folder, history: [], notes: [] };
    remoteBanner.querySelector("span").textContent = "원격 제어 중 · " + full;
    remoteBanner.hidden = false;
    answer("원격 제어를 시작합니다. 작업 폴더: " + full
      + "\n메뉴에서 고른 모델이 파일을 읽고 고칩니다. 고친 것은 '적용'을 눌러야 저장됩니다."
      + "\n끝내려면 /remote off");
  } catch (e) {
    answer(e.message);
  }
}

function endRemote() {
  remote = null;
  remoteBanner.hidden = true;
}

remoteBanner.querySelector("button").addEventListener("click", () => {
  controller?.abort();
  endRemote();
  addLocalNote("원격 제어를 끝냈습니다.");
});

/** 원격 제어 중의 질문. 모델에게 보낼 기록은 remote.history 에만 둔다 (대화이력에는 서버가 남긴다). */
async function askRemote(text) {
  const session = remote;
  const content = [...session.notes.splice(0), text].join("\n");       // 적용 · 취소한 일을 모델에게 알린다
  session.history.push({ role: "user", content });
  const view = new AnswerView();
  view.bubble.dataset.safe = "1";                // 답변에서 이미지 · 링크처럼 밖으로 요청이 나가는 것을 뺀다 (markdown.js)
  controller = new AbortController();
  sentAt = Date.now();
  showSendButton();
  const body = { messages: session.history.slice(-19), model: chosenModel, think: thinkBox.checked,
                 folder: session.folder, request_id: newSessionId(), text, session_id: sessionId };
  const signal = controller.signal;
  signal.addEventListener("abort", () => {
    fetch(`/api/local/chat/${body.request_id}/cancel`, { method: "POST", keepalive: true }).catch(() => {});
  });
  try {
    const show = (event) => {
      view.show(event);
      if (event.proposal) showProposal(view.bubble, event.proposal, session);
    };
    await receiveAnswer(body, signal, show, () => view.finished || view.failed, "/api/local/chat");
    if (view.text && !view.failed) session.history.push({ role: "assistant", content: view.text });
    else session.history.pop();
  } catch (e) {
    if (signal.reason === STOP) view.showStopped();
    view.close();
    if (e.name !== "AbortError") showError(view.answer, "요청 실패: " + e.message);
    session.history.pop();
  } finally {
    refreshHistory();
    view.close();
    controller = null;
    showSendButton();
    if (!signal.aborted || signal.reason === STOP) input.focus();
  }
}

/** 바뀌는 줄을 보여 주는 상자 : 지우는 줄은 빨강, 넣는 줄은 초록 바탕 (VS Code 의 비교 화면). */
function diffBox(change) {
  const box = element("pre", "local-code dark");
  const list = box.appendChild(element("div", "diff"));
  const rows = [];                                    // 코드 줄 : 몇 번째 줄인지 알아야 색을 찾는다
  let oldLine = 0, newLine = 0;
  change.diff.split("\n").forEach((line, i) => {
    const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    if (i < 2 || hunk) {                              // 맨 앞의 파일 이름 두 줄 · 줄 번호
      if (hunk) [oldLine, newLine] = [Number(hunk[1]), Number(hunk[2])];
      list.appendChild(element("div", "head", line));
      return;
    }
    const mark = line[0], text = line.slice(1);
    const row = list.appendChild(element("div", mark === "+" ? "add" : mark === "-" ? "del" : "", mark));
    const code = row.appendChild(element("span", "", text));
    rows.push({ code, text, old: mark === "-", at: (mark === "-" ? oldLine : newLine) - 1 });
    if (mark !== "+") oldLine++;
    if (mark !== "-") newLine++;
  });
  const lang = codeLang(change.path);
  if (lang && (change.before || change.after)) paintDiff(rows, change, lang);
  return box;
}

/** 고치기 전과 후의 파일 전체에 색을 정한 뒤, 상자에 보이는 줄만 칠한다. */
async function paintDiff(rows, change, lang) {
  try {
    const [before, after] = await Promise.all([codeTokens(change.before, lang), codeTokens(change.after, lang)]);
    for (const { code, text, old, at } of rows) {
      const line = (old ? before : after)[at];
      if (line?.map((token) => token.content).join("") === text) code.replaceChildren(...tokenSpans(line));      // 줄이 어긋나면 색 없이
    }
  } catch (e) {
    console.warn("코드에 색을 입히지 못했습니다.", e);
  }
}

/** 모델이 준비한 수정 : 바뀌는 줄을 보여 주고 '적용' · '취소'(적용한 뒤에는 '되돌리기'). */
function showProposal(bubble, change, session) {
  const card = element("div", "proposal");
  card.appendChild(element("div", "local-title", (change.new ? "새 파일 · " : "수정 · ") + change.path));
  if (change.live) card.appendChild(element("div", "proposal-warn", "챗봇 자신의 파일입니다. 적용하면 서비스에 바로 반영됩니다."));
  const apply = element("button", "", "적용");
  const other = element("button", "", "취소");
  const status = element("div", "meta", "아직 저장하지 않았습니다.");
  apply.type = other.type = "button";
  let applied = false;

  async function run(action) {
    apply.disabled = other.disabled = true;
    try {
      const { message } = await postJson(`/api/local/changes/${change.id}/${action}`);
      applied = action === "apply";
      status.textContent = message;
      session.notes.push(`(소유자가 ${change.path} 의 수정을 ${applied ? "적용했습니다" : "되돌렸습니다"}.)`);
    } catch (e) {
      status.textContent = e.message;
    }
    apply.hidden = applied;
    other.textContent = applied ? "되돌리기" : "취소";
    apply.disabled = other.disabled = false;
  }
  apply.onclick = () => run("apply");
  other.onclick = () => {
    if (applied) return run("undo");
    apply.hidden = other.hidden = true;
    status.textContent = "취소했습니다. 저장하지 않았습니다.";
    session.notes.push(`(소유자가 ${change.path} 의 수정을 취소했습니다.)`);
  };

  const buttons = element("div", "proposal-buttons");
  buttons.append(apply, other);
  card.append(diffBox(change), buttons, status);
  bubble.appendChild(card);
  scrollDown();
}
