/* =====================================================================
   내 컴퓨터의 파일 : /file (보기) · /remote (고른 모델로 고치기)
   ---------------------------------------------------------------------
   Google 계정으로 로그인한 소유자만 쓴다 (CFG.local, 서버 chatbot/remote.py).
   여기서 주고받는 것은 대화 기록(chatHistory) · DB 에 남기지 않는다.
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
  else if (control) switchRemote((control[1] || "").trim());
  else askRemote(text);
  return true;
}

function addLocalNote(text) {
  const bubble = addMessage("assistant", text);
  scrollDown();
  return bubble;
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

/* /file 로 보는 코드의 색 : VS Code 의 Dark+.
   색칠 도구 Shiki 는 VS Code 와 같은 문법 파일을 쓴다. 코드 파일을 처음 열 때만 받는다. */
const CODE_LANGS = { py: "python", html: "html", css: "css", js: "javascript" };      // 확장자 → Shiki 의 언어 이름
const SHIKI = "https://cdn.jsdelivr.net/npm/@shikijs";
let painter = null;

function loadPainter() {
  painter ??= (async () => {
    const [core, engine, theme, ...langs] = await Promise.all([
      import(`${SHIKI}/core@4.8.3/+esm`),
      import(`${SHIKI}/engine-javascript@4.8.3/+esm`),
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

/** pre 의 글에 색을 입힌다. before 는 보여 주는 부분 앞의 줄들 : 여러 줄 글 · 주석의 중간부터 봐도 색이 맞는다. */
async function paintCode(pre, text, before, lang) {
  try {
    const shiki = await loadPainter();
    const lines = shiki.codeToTokensBase(text, { lang, theme: "dark-plus", grammarContextCode: before || undefined,
                                                 tokenizeMaxLineLength: 5000 });       // 아주 긴 줄은 색 없이
    const colored = document.createDocumentFragment();
    lines.forEach((line, i) => {
      if (i) colored.append("\n");
      for (const token of line) {
        const span = element("span", "", token.content);      // textContent : 파일 내용은 HTML 로 해석하지 않는다
        span.style.color = token.color;
        colored.appendChild(span);
      }
    });
    pre.replaceChildren(colored);
  } catch (e) {
    console.warn("코드에 색을 입히지 못했습니다.", e);        // 색 없이 글은 그대로 보인다
  }
}

/** /file : 폴더 목록이나 파일 내용을 그대로 보여 준다 (모델을 거치지 않는다). */
async function showFile(path) {
  const bubble = addLocalNote("");
  try {
    const data = await postJson("/api/local/file", { path });
    const code = element("pre", "local-code", data.text);
    bubble.append(element("div", "local-title", data.title), code);
    const lang = CODE_LANGS[data.title.match(/\.(py|html|css|js)$/i)?.[1].toLowerCase()];
    if (lang) {
      code.classList.add("dark");
      paintCode(code, data.text, data.before, lang);
    }
    if (data.note) bubble.appendChild(element("div", "meta", data.note));
    bubble.appendChild(makeCopyButton(data.text));
  } catch (e) {
    showError(bubble.appendChild(element("div")), e.message);
  }
  scrollDown();
}

/** /remote [폴더] : 켜기 · 폴더 바꾸기.  켜진 상태에서 그냥 치거나 off 를 붙이면 끝낸다. */
async function switchRemote(arg) {
  if (arg === "off" || (!arg && remote)) {
    addLocalNote(remote ? "원격 제어를 끝냈습니다." : "원격 제어 중이 아닙니다.");
    endRemote();
    return;
  }
  try {
    const { folder, full } = await postJson("/api/local/folder", { path: arg });
    remote = { folder, history: [], notes: [] };
    remoteBanner.querySelector("span").textContent = "원격 제어 중 · " + full;
    remoteBanner.hidden = false;
    addLocalNote("원격 제어를 시작합니다. 작업 폴더: " + full
      + "\n메뉴에서 고른 모델이 파일을 읽고 고칩니다. 고친 것은 '적용'을 눌러야 저장됩니다."
      + "\n끝내려면 /remote off");
  } catch (e) {
    addLocalNote(e.message);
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

/** 원격 제어 중의 질문. 대화는 remote.history 에만 둔다. */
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
                 folder: session.folder, request_id: newSessionId() };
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
    view.close();
    controller = null;
    showSendButton();
    if (!signal.aborted || signal.reason === STOP) input.focus();
  }
}

/** 모델이 준비한 수정 : 바뀌는 줄을 보여 주고 '적용' · '취소'(적용한 뒤에는 '되돌리기'). */
function showProposal(bubble, change, session) {
  const card = element("div", "proposal");
  card.appendChild(element("div", "local-title", (change.new ? "새 파일 · " : "수정 · ") + change.path));
  if (change.live) card.appendChild(element("div", "proposal-warn", "챗봇 자신의 파일입니다. 적용하면 서비스에 바로 반영됩니다."));
  const diff = element("pre", "local-code");
  for (const line of change.diff.split("\n")) {
    const kind = line.startsWith("+++") || line.startsWith("---") ? "" : line[0] === "+" ? "add" : line[0] === "-" ? "del" : "";
    diff.appendChild(element("span", kind, line + "\n"));
  }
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
  card.append(diff, buttons, status);
  bubble.appendChild(card);
  scrollDown();
}
