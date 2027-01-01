/* ==========================================================================
   챗봇 화면 동작
   --------------------------------------------------------------------------
   파일 나눔 (index.html 이 이 순서로 불러온다. 앞 파일의 함수 · 변수를 뒤 파일이 그대로 쓴다)
     state.js        DOM 요소 · 상태
     bubbles.js      말풍선 · 추론 상자 · 진행 과정(ReAct 단계 · 도구 상자 · 점검)을 만드는 함수
     eta.js          답변 예상 시간 어림 (진행 막대의 길이)
     answer.js       답변 말풍선 (AnswerView) : 서버 이벤트 → 화면
     markdown.js     마크다운 + LaTeX 수식 → 안전한 HTML
     attachments.js  첨부 (이미지 · 문서)
     switches.js     스위치 · 옵션 명령어(/web · /web off …) · 첫 화면
     models.js       모델 고르기
     menu.js         왼쪽 메뉴 (햄버거 단추) : 열고 닫기 · 항목 펼치기
     history.js      대화이력 : 지난 대화 목록 · 열기
     history_menu.js 대화이력의 추가 메뉴 : 고정 · 공유 · 삭제 · 전체 삭제
     voice.js        음성으로 묻고 듣기 (마이크 단추)
     local.js        내 컴퓨터의 파일 : /file · /remote (소유자)
     app.js          스트림 읽기 · 메시지 전송 · 이벤트 연결 · 시작   ← 이 파일
     thermal.js      컴퓨터 온도 · 팬 속도 · 소비전력 · 메모리 (1초마다 갱신)
     room.js         방 온도 · 습도 · 조도 · 접근 경보

   share.js 는 이 화면이 아니라 공유된 대화 화면(public/share.html)의 것이다.

   서버(agent_main.py)와 주고받는 것
     GET  /api/config     시작할 때 한 번 : { model, user{email,name,is_owner}, attach_mark, doc_ext, reflect, math_macros, switches[], voice, room_sec }
                          switches[] 는 mcp_servers.json 의 'switch' 가 있는 서버들
                            { id, label, title, command, default, available }
     GET  /api/models     { models[이름], external }  — 맨 앞이 기본 모델. external 은 소유자의 외부 모델 정보 (없으면 null)
     POST /api/chat       요청 { messages, model, think, reflect, session_id, request_id, switches{id:bool} }
                          응답 NDJSON 스트림 (한 줄에 JSON 하나)
                          이벤트의 모양은 agent_main.py 맨 위의 [/api/chat 가 보내는 NDJSON 이벤트] 에만 적는다
     GET  /api/chat/{request_id}?after=N   끊긴 답변 이어 받기 (N = 받은 이벤트 수)
     POST /api/chat/{request_id}/cancel    답변 그만 만들기 (중지 · 새 대화)
     POST /api/local/...  /file · /remote (chatbot/remote.py, local.js)
     POST /api/upload     문서 파일 → { name: 서버 저장 이름, original, size }
     POST /api/voice/ready · listen · speak   음성 (chatbot/voice.py)
     GET  /api/thermal    { available, cpu_max, gpu_max, fan_rpm, power_w, mem_used_gb, mem_total_gb }  — 1초마다, 소유자만
     GET  /api/room       { available, temp, humidity, lux }  — room_sec 초마다
     GET  /api/room/alert { available, at, ago }  — 2초마다, 소유자만
     GET  /api/history?before=시각   { pinned[], sessions[{id, title, updated_at}], more }  — 대화이력 (최근 순)
     GET  /api/history/{id}         { messages[{role, content, images}] }       — 지난 대화 하나
     POST /api/history/search       { text, before } → 목록과 같은 모양    — 찾는 글이 들어 있는 대화만
     POST /api/history/clear        전체 삭제 (고정한 대화는 남는다)
     DELETE /api/history/{id} · PUT · DELETE …/pin · POST · DELETE …/share   삭제 · 고정 · 공유 (chatbot/history.py)

   한 번의 질문 흐름
     입력 · 첨부 → send() → /api/chat → readNdjson() 으로 한 줄씩 받아 AnswerView 가 그린다 → chatHistory 에 기록

   말풍선 구성 (ReAct)
     ┌ 진행 과정 ─────────────────────────────┐  도구를 쓰거나 점검을 하면 생긴다
     │ 1단계  생각 : 도구를 부르며 모델이 쓴 글 · 추론   │
     │        행동 · 관찰 : 도구 사용 상자 (인자 → 결과)  │
     │ 2단계  …                                 │
     │ 점검   통과 / 고칠 점 → 처음 답변(접힘)          │
     └─────────────────────────────────────┘
     답변 (마크다운)                               도구를 부르지 않은 마지막 단계의 글
     시계 (경과 + 진행 막대)  →  답변이 끝나면 정보 한 줄 (시간 · 토큰 · 점검 결과 · DB 저장)

   스위치
     스위치는 코드에 적혀 있지 않다. /api/config 의 switches 로 메뉴 › 옵션의 체크박스를 만든다.
     켜짐 상태는 기억하지 않고, 페이지를 열 때마다 mcp_servers.json 의 default 값으로 시작한다.
   ========================================================================== */

/* =====================================================================
   스트림 읽기 : 서버가 보내는 NDJSON 을 한 줄씩 객체로 꺼내 준다
   ---------------------------------------------------------------------
   네트워크 조각은 줄 경계와 상관없이 잘려서 도착한다.
     예) 1번 조각: '{"content":"안'   2번 조각: '녕"}\n{"done":true}\n'
   그래서 buf 에 이어 붙인 뒤 "\n" 으로 자르고, 마지막의 덜 끝난 줄은
   다음 조각이 올 때까지 buf 에 남겨 둔다.
   ===================================================================== */
async function* readNdjson(response, onData) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    onData?.();                                  // 빈 줄만 와도 '연결이 살아 있음'
    buf += decoder.decode(value, { stream: true });

    const lines = buf.split("\n");
    buf = lines.pop();                           // 아직 줄바꿈이 오지 않은 마지막 조각
    for (const line of lines) {
      if (line.trim()) yield JSON.parse(line);
    }
  }
}


/* =====================================================================
   답변 받기 : 연결이 끊기면 이어 받는다
   ---------------------------------------------------------------------
   휴대폰은 화면을 떠나거나 다른 앱을 띄우면 연결을 끊는다. 서버는 답변을 계속 만들고 있으므로
   (chatbot/jobs.py) 화면에 돌아오면 받은 개수(after) 다음부터 이어 받는다.
   ===================================================================== */
const SILENT_MS = 20000;     // 서버는 5초마다 빈 줄이라도 보낸다 → 이만큼 조용하면 죽은 연결
const RETRY_MS = 1500;       // 다시 붙기 전에 쉬는 시간
const MAX_RETRIES = 8;       // 아무것도 못 받은 시도가 이만큼 이어지면 포기

/** 화면이 보일 때까지 기다린다 (안 보이는 동안 다시 붙어 봐야 또 끊긴다). */
function whenVisible() {
  return new Promise((resolve) => {
    if (!document.hidden) return resolve();
    const check = () => {
      if (document.hidden) return;
      document.removeEventListener("visibilitychange", check);
      resolve();
    };
    document.addEventListener("visibilitychange", check);
  });
}

/** 연결 하나를 열어 이벤트를 차례로 낸다. 조용한 연결은 끊는다 (돌아온 뒤 끝없이 기다리는 일이 없게). */
async function* openStream(url, options, userSignal) {
  const attempt = new AbortController();
  const stop = () => attempt.abort();
  userSignal.addEventListener("abort", stop);
  let heardAt = Date.now();
  const heard = () => { heardAt = Date.now(); };
  const watchdog = setInterval(() => { if (Date.now() - heardAt > SILENT_MS) stop(); }, 2000);
  try {
    const res = await fetch(url, { ...options, signal: attempt.signal });
    if (!res.ok) throw Object.assign(new Error(await errorText(res)), { status: res.status });
    yield* readNdjson(res, heard);
  } finally {
    clearInterval(watchdog);
    userSignal.removeEventListener("abort", stop);
  }
}

/** 질문(body)의 답변 이벤트를 처음부터 끝까지 show 에 넘긴다. isOver() 가 참이면 다 받은 것.
 *  base : 질문을 보내는 주소 (원격 제어는 local.js 가 다른 주소를 쓴다). */
async function receiveAnswer(body, userSignal, show, isOver, base = "/api/chat") {
  const post = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  let received = 0;          // 받은 이벤트 수
  let resume = false;        // 이어 받기인지
  let failures = 0;
  while (true) {
    const before = received;
    let problem = null;
    try {
      const url = resume ? `${base}/${body.request_id}?after=${received}` : base;
      for await (const event of openStream(url, resume ? {} : post, userSignal)) {
        received++;
        show(event);
      }
    } catch (e) {
      problem = e;
    }
    if (userSignal.aborted) throw new DOMException("취소", "AbortError");
    if (isOver()) return;

    if (problem?.status === 404 && resume) {
      if (received) throw new Error("서버가 다시 시작되어 답변이 중단됐습니다. 다시 질문해 주세요.");
      resume = false;                            // 서버가 질문을 받지 못했다 → 다시 보낸다
    } else if (problem?.status && problem.status < 500) {
      throw problem;                             // 거절된 요청은 다시 보내도 같다
    } else {
      resume = true;                             // 연결이 끊겼거나 서버가 잠깐 안 된다
    }
    failures = received > before || document.hidden ? 0 : failures + 1;
    if (failures >= MAX_RETRIES) throw problem || new Error("답변이 끝나기 전에 연결이 끊겼습니다.");
    await whenVisible();
    await new Promise((resolve) => setTimeout(resolve, RETRY_MS));
    if (userSignal.aborted) throw new DOMException("취소", "AbortError");      // 쉬는 동안 중지를 눌렀다
  }
}


/* =====================================================================
   메시지 전송 : 요청 → 스트림 수신 → 화면 갱신 → 기록 정리
   ===================================================================== */

/** 모델에게 보낼 사용자 메시지 글.  문서는 내용 대신 '서버에 저장된 파일 이름' 목록만 붙인다
 *  → 모델이 docs 서버의 도구로 필요한 만큼 읽는다 (어떤 도구를 쓸지는 서버 프롬프트가 알려 준다). */
function withAttachmentList(text, docs) {
  if (!docs.length) return text;
  return text + "\n\n" + CFG.attach_mark + "\n"
       + docs.map((d) => "- " + d.name + "  (원래 이름: " + d.original + ")").join("\n");
}

/** /api/chat 요청 본문 (서버의 ChatRequest 와 같은 모양). */
function chatRequestBody() {
  return {
    messages: chatHistory,
    model: chosenModel,            // 메뉴에서 고른 모델
    think: thinkBox.checked,
    reflect: reflectBox.checked,    // 답변 점검
    request_id: newSessionId(),     // 끊긴 답변을 이어 받을 때 쓰는 이 질문의 id
    session_id: sessionId,          // DB 저장용 대화 id
    switches: { ...switchOn },      // 서버 이름 → 켜짐 여부
  };
}

/** 실패한 응답(4xx · 5xx)에서 보여 줄 글을 꺼낸다. 입력 검사 오류(422)는 detail 이 글이 아니라 목록이다. */
async function errorText(res) {
  const { detail } = await res.json().catch(() => ({}));
  return (typeof detail === "string" ? detail : "서버가 요청을 처리하지 못했습니다") + " (HTTP " + res.status + ")";
}

/** 전송 단추 ↔ 중지 단추.  답변을 만드는 동안(controller 가 있는 동안) 중지가 된다. */
const STOP = "stop";               // controller.abort 의 까닭 : 중지 단추 (다른 대화로 옮긴 것과 나눈다)
const DOUBLE_CLICK_MS = 500;       // 전송을 두 번 누른 것이 중지가 되지 않게
let sentAt = 0;
function showSendButton() {
  sendBtn.type = controller ? "button" : "submit";       // 중지일 때는 폼을 보내지 않는다
  sendBtn.textContent = controller ? "중지" : "전송";
  sendBtn.classList.toggle("stop", Boolean(controller));
}
sendBtn.addEventListener("click", () => {
  if (controller && Date.now() - sentAt > DOUBLE_CLICK_MS) controller.abort(STOP);
});

async function send(text, images = [], docs = [], reader = null) {     // reader : 답변을 읽어 줄 AnswerReader (없으면 읽지 않는다)
  // (1) 사용자 메시지를 기록하고 화면에 표시
  //     이미지는 Ollama 형식대로 메시지의 images 필드에 넣는다 → 모델이 글+이미지를 함께 본다.
  //     기록(chatHistory)에 남겨 두므로 다음 질문에서도 같은 이미지·문서를 계속 참고할 수 있다.
  const userMsg = { role: "user", content: withAttachmentList(text, docs) };
  if (images.length) userMsg.images = images;
  const history = chatHistory;                 // 답을 받는 동안 다른 대화를 열면 chatHistory 가 바뀐다 → 이 대화의 기록을 쥐고 있는다
  history.push(userMsg);
  addMessage("user", text, images, docs);

  // (2) 모델의 말풍선을 만들고, 서버에 대화 전체를 보내 이벤트를 하나씩 그린다
  const view = new AnswerView();               // answer.js
  controller = new AbortController();
  sentAt = Date.now();
  showSendButton();

  const body = chatRequestBody();
  const signal = controller.signal;
  // 중지 단추나 "새 대화"로 취소하면 서버의 답변 작업도 멈춘다 (화면을 떠나는 것은 취소가 아니다)
  signal.addEventListener("abort", () => {
    fetch(`/api/chat/${body.request_id}/cancel`, { method: "POST", keepalive: true }).catch(() => {});
  });

  try {
    await receiveAnswer(body, signal, (event) => { view.show(event); reader?.hear(view); }, () => view.finished || view.failed);

    // (3) 답변을 끝까지 받았으면 기록에 남기고, 아니면 방금 질문을 기록에서 뺀다
    //     진행 과정(생각 · 도구 · 점검)은 서버가 한 질문 안에서만 쓰고, 기록에는 최종 답변 글만 남긴다
    //     그림을 그렸으면 그 기록(picture)도 남긴다 → 없으면 모델이 다음에는 그리지 않고 그렸다고만 한다
    if (view.text && !view.failed) history.push({ role: "assistant", content: view.text, picture: view.picture });
    else { history.pop(); reader?.stop(); }
    refreshHistory();                            // 펼쳐 둔 대화이력에 방금 대화를 올린다 (history.js)

  } catch (e) {
    // 중지 · "새 대화" · 지난 대화 열기로 직접 취소한 경우(AbortError)는 오류로 표시하지 않는다
    const stopped = signal.reason === STOP;
    if (stopped) view.showStopped();
    view.close();
    if (e.name !== "AbortError") showError(view.answer, "요청 실패: " + e.message);
    // 중지하기 전까지 나온 답이 있으면 기록에 남긴다 → "계속해 줘"처럼 이어서 물을 수 있다
    if (stopped && view.text) history.push({ role: "assistant", content: view.text });
    else history.pop();
    reader?.stop();

  } finally {
    view.close();
    controller = null;
    showSendButton();
    if (!signal.aborted || signal.reason === STOP) input.focus();
  }
}


/* =====================================================================
   이벤트 연결
   ===================================================================== */

const SAVE_HTML = "지금까지 대화내용을 HTML로 저장해줘";      // '/html' 만 쓰면 대신 보내는 말. 서버는 이 문장이면 지금 대화만 담는다 (chatbot/agent.py 의 SAVE_CHAT 과 같아야 한다)

// 전송 버튼 / 폼 제출
form.addEventListener("submit", (e) => {
  e.preventDefault();                            // 페이지 새로고침 막기
  if (!CFG) return;                              // 설정을 아직 못 받았으면 무시
  const spoken = askedByVoice;                   // 음성으로 물었는지 (voice.js)
  askedByVoice = false;
  let text = input.value.trim();
  const images = pendingImages;
  const docs = pendingDocs;
  if (uploading) { alert("첨부 준비가 끝난 뒤 전송하세요."); return; }
  if ((!text && !images.length && !docs.length) || controller) return;   // 보낼 것이 없거나 응답 중이면 무시

  openTurn++;                                    // 열고 있던 지난 대화가 늦게 와도 이 질문을 덮지 않게 (history.js)
  leaveMenu();                                   // menu.js
  if (handleOption(text)) { saveRemoteCommand(text); return; }      // /web · /check off … (switches.js). 첨부는 다음 질문에 쓰게 그대로 둔다
  if (/^\/html$/i.test(text)) {
    if (remote || !chatHistory.length) {         // 원격 제어에는 HTML 도구가 없다 (local.js)
      input.value = "";
      addMessage("user", text);
      addMessage("assistant", remote ? "원격 제어 중에는 쓸 수 없습니다. /remote off 로 끝낸 뒤 다시 써 주세요." : "아직 저장할 대화가 없습니다.");
      saveRemoteCommand(text);
      return;
    }
    text = SAVE_HTML;
  }
  if (handleLocal(text, images, docs)) return;   // /file · /remote (local.js)
  input.value = "";
  pendingImages = [];
  pendingDocs = [];
  renderPreviews();

  // 글 없이 첨부만 보낸 경우의 기본 질문
  const defaultQ = docs.length ? "첨부한 문서를 읽고 핵심 내용을 정리해 주세요."
                               : "이 이미지를 설명해 주세요.";
  stopVoice();                                   // 앞 답변을 읽고 있었으면 멈춘다
  const aloud = spoken || (CFG.voice && readAloudBox.checked);      // 음성으로 물었거나, 메뉴 › 옵션의 '음성 출력'을 켰다
  send(text || defaultQ, images, docs, aloud ? readAnswer() : null);
});

// Enter = 전송, Shift+Enter = 줄바꿈. 손가락으로 쓰는 기기(휴대폰 · 태블릿)에서는 Enter 도 줄바꿈이고, 전송 버튼으로만 보낸다
// isComposing: 한글 조합 중 Enter 는 글자 확정용이므로 전송하지 않는다
const touchDevice = window.matchMedia("(pointer: coarse)");
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !touchDevice.matches) {
    e.preventDefault();
    form.requestSubmit();
  }
});

// + 버튼 → 숨겨진 파일 선택 창 열기 → 고른 파일 처리
attachBtn.addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", async () => {
  const files = [...fileInput.files];
  fileInput.value = "";                          // 같은 파일을 다시 골라도 change 가 일어나도록
  await addFiles(files);
  input.focus();
});

// 클립보드 붙여넣기 : 이미지가 있으면 첨부 (스크린샷, '이미지 복사' 등)
//   글(text/plain)도 함께 있으면 글 붙여넣기로 둔다 — 엑셀 · 워드에서 복사하면 글과 함께 그림판이 딸려 오기 때문
input.addEventListener("paste", (e) => {
  const data = e.clipboardData;
  if (!data || data.getData("text/plain")) return;
  const images = [...data.files].filter((f) => f.type.startsWith("image/"));
  if (!images.length) return;
  e.preventDefault();
  addFiles(images);
});

/** 대화를 바꾼다 : 진행 중인 요청을 취소하고 기록 · 첨부를 비운다. 화면은 부른 쪽이 그린다. */
function switchConversation(id, history) {
  openTurn++;
  stopVoice();                                   // voice.js
  controller?.abort();
  endRemote();                                   // 새 대화 · 지난 대화를 열면 원격 제어를 끝낸다 (local.js)
  chatHistory = history;
  pendingImages = [];
  pendingDocs = [];
  renderPreviews();
  sessionId = id;                                // 질문과 답변은 DB 에 이 id 로 묶여 저장된다
  markCurrent();                                 // history.js
}

// 새 대화
function startNewConversation() {
  switchConversation(newSessionId(), []);
  if (CFG) renderWelcome("새 대화를 시작하세요.");
}
clearBtn.addEventListener("click", () => {
  startNewConversation();
  leaveMenu();
  input.focus();
});

// 새 대화 단축키 (버튼을 누른 것과 같다)
//   Ctrl + N         : 맥용 (맥에서는 ⌘N 이 새 창이라 Ctrl+N 이 비어 있다)
//   Ctrl + Shift + O : Windows 용 (Windows 브라우저는 Ctrl+N 을 먼저 가로채 새 창을 연다)
//   e.code 로 본다 — 한글 입력 중이면 e.key 가 'ㅜ' · 'ㅐ' 로 오기 때문
document.addEventListener("keydown", (e) => {
  if (!e.ctrlKey || e.metaKey || e.altKey) return;
  if ((!e.shiftKey && e.code === "KeyN") || (e.shiftKey && e.code === "KeyO")) {
    e.preventDefault();
    clearBtn.click();
  }
});


// 휴대폰에서 화면을 아래로 당겨 새로고침하는 것을 막는다 (새로고침하면 보고 있던 대화가 지워진다)
//   CSS 의 overscroll-behavior 를 따르지 않는 브라우저(주로 iPhone)를 위한 것.
//   '더 위로 올릴 것이 없는 곳'을 아래로 당길 때만 막으므로 대화 · 입력창 스크롤과 두 손가락 확대는 그대로 된다.
function blockPullToRefresh() {
  let startX = 0;
  let startY = 0;
  document.addEventListener("touchstart", (e) => {
    startX = e.touches[0].clientX;
    startY = e.touches[0].clientY;
  }, { passive: true });

  document.addEventListener("touchmove", (e) => {
    const down = e.touches[0].clientY - startY;
    const side = Math.abs(e.touches[0].clientX - startX);
    const zoomed = (window.visualViewport?.scale ?? 1) > 1.01;      // 확대한 화면은 끌어서 옮길 수 있어야 한다
    if (!e.cancelable || e.touches.length > 1 || zoomed || down <= side) return;
    for (let el = e.target; el instanceof Element; el = el.parentElement) {
      if (el.scrollTop > 0) return;                                  // 아직 위로 올릴 것이 남아 있다 → 보통 스크롤
    }
    e.preventDefault();
  }, { passive: false });                                            // passive 면 preventDefault 가 무시된다
}
blockPullToRefresh();


/* =====================================================================
   시작 : 설정 받기 → 스위치 상태 복원 → 메뉴 · 첫 화면 그리기
   ===================================================================== */
async function init() {
  try {
    const res = await fetch("/api/config");
    if (!res.ok) throw new Error("HTTP " + res.status);
    CFG = await res.json();
  } catch (e) {
    list.textContent = "서버 설정을 불러오지 못했습니다: " + e.message;
    return;
  }
  fileInput.accept = fileAccept();
  document.getElementById("logout").title = CFG.user.email || CFG.user.name;     // 로그인한 계정
  document.getElementById("thermal").hidden = !CFG.user.is_owner;                 // 서버정보는 소유자에게만
  if (CFG.room_sec) watchRoom();                 // 방 온도 · 습도 · 조도는 모두에게 (room.js). config.json 의 room.show 가 false 면 null
  if (CFG.user.is_owner) watchAlert();           // 접근 경보는 소유자에게만 (room.js)
  showVoiceOptions();                            // voice.js
  micBtn.hidden = !CFG.voice;                    // 음성을 쓸 수 있는 사용자에게만 (chatbot/voice.py 의 screen_options)
  reflectBox.checked = CFG.reflect;              // 답변 점검의 처음 값 (config.json 의 agent.reflect)
  renderSwitches();
  loadModels();
  renderWelcome("무엇이든 물어보세요.");
}

init();
