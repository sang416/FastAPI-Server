/* ==========================================================================
   챗봇 화면 동작
   --------------------------------------------------------------------------
   파일 나눔 (index.html 이 이 순서로 불러온다. 앞 파일의 함수 · 변수를 뒤 파일이 그대로 쓴다)
     state.js        DOM 요소 · 상태
     bubbles.js      말풍선 · 추론 상자 · 진행 과정(ReAct 단계 · 도구 상자 · 점검)
     markdown.js     마크다운 + LaTeX 수식 → 안전한 HTML
     attachments.js  첨부 (이미지 · 문서)
     switches.js     스위치 · 첫 화면
     app.js          스트림 읽기 · 메시지 전송 · 이벤트 연결 · 시작   ← 이 파일

   서버(agent_main.py)와 주고받는 것
     GET  /api/config     시작할 때 한 번 : { model, user{email,name}, attach_mark, doc_ext, reflect, db_available, switches[] }
                          switches[] 는 mcp_servers.json 의 'switch' 가 있는 서버들
                            { id, label, placement(toolbar|welcome), default, title, card_title,
                              description, requires, available, slider{label,min,max,default}|null }
     POST /api/chat       요청 { messages, think, reflect, session_id, switches{id:bool}, sliders{id:int} }
                          응답 NDJSON 스트림 (한 줄에 JSON 하나)
                            {expected_seconds} {thinking} {content} {tool_call} {tool_result} {check} {notice} {error}
                            tool_call   = { name, arguments, step }  — step 이 같으면 같은 단계
                            check       = { status: running | ok | revise | skipped, issues }
                            tool_result = { name, error, preview, images[data URL], files[{name, original, size}] }
                            {done, steps, saved, dropped, check_status, prompt_tokens, tokens_per_sec}
     POST /api/upload     문서 파일 → { name: 서버 저장 이름, original, size }
     GET  /api/db/status  { available, sessions, messages, last_at }  — 첫 화면 DB 카드 표시용

   한 번의 질문 흐름
     입력 · 첨부 → send() → /api/chat → readNdjson() 으로 한 줄씩 받으며 말풍선에 그린다 → history 에 기록

   말풍선 구성 (ReAct)
     ┌ 진행 과정 ─────────────────────────────┐  도구를 쓰거나 점검을 하면 생긴다
     │ 1단계  생각 : 도구를 부르며 모델이 쓴 글 · 추론   │
     │        행동 · 관찰 : 도구 사용 상자 (인자 → 결과)  │
     │ 2단계  …                                 │
     │ 점검   통과 / 고칠 점 → 처음 답변(접힘)          │
     └─────────────────────────────────────┘
     답변 (마크다운)                               도구를 부르지 않은 마지막 단계의 글
     시계 (경과 / 예상)  →  답변이 끝나면 정보 한 줄 (시간 · 토큰 · 점검 결과 · DB 저장)

   스위치
     스위치는 코드에 적혀 있지 않다. /api/config 의 switches 로 도구 막대(toolbar)와
     첫 화면 카드(welcome)를 만든다. 켜짐 상태 · 슬라이더 값은 기억하지 않고
     페이지를 열 때마다 mcp_servers.json 의 default 값으로 시작한다.
   ========================================================================== */

/* =====================================================================
   스트림 읽기 : 서버가 보내는 NDJSON 을 한 줄씩 객체로 꺼내 준다
   ---------------------------------------------------------------------
   네트워크 조각은 줄 경계와 상관없이 잘려서 도착한다.
     예) 1번 조각: '{"content":"안'   2번 조각: '녕"}\n{"done":true}\n'
   그래서 buf 에 이어 붙인 뒤 "\n" 으로 자르고, 마지막의 덜 끝난 줄은
   다음 조각이 올 때까지 buf 에 남겨 둔다.
   ===================================================================== */
async function* readNdjson(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });

    const lines = buf.split("\n");
    buf = lines.pop();                           // 아직 줄바꿈이 오지 않은 마지막 조각
    for (const line of lines) {
      if (line.trim()) yield JSON.parse(line);
    }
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
    messages: history,
    think: thinkBox.checked,
    reflect: reflectBox.checked,    // 답변 점검
    session_id: sessionId,          // DB 저장용 대화 id
    switches: { ...switchOn },      // 서버 이름 → 켜짐 여부
    sliders: { ...sliderVal },      // 서버 이름 → 슬라이더 값
  };
}

/** 실패한 응답(4xx · 5xx)에서 보여 줄 글을 꺼낸다. 입력 검사 오류(422)는 detail 이 글이 아니라 목록이다. */
async function errorText(res) {
  const { detail } = await res.json().catch(() => ({}));
  return (typeof detail === "string" ? detail : "서버가 요청을 처리하지 못했습니다") + " (HTTP " + res.status + ")";
}

/** 답변 칸에 마크다운을 그리는 일을 묶어서 한다.
 *  글 조각이 올 때마다 답변 전체를 다시 그리면, 답변이 길어질수록 한 번 그리는 데 드는 시간이
 *  조각이 오는 간격(약 20ms)보다 길어져 화면이 점점 밀린다 (8,000자 답변에서 실측 21초).
 *  → 조각이 오면 글만 기억해 두고, 다음 그리기는 '지난번 그리는 데 걸린 시간의 2배' 뒤에 한 번만 한다.
 *    그리기가 무거워질수록 자동으로 덜 자주 그리므로 밀리지 않는다.
 *  set(text) : 그릴 글을 바꾼다   flush() : 기다리는 것을 바로 그린다   cancel() : 기다리는 것을 버린다
 *  (답변 칸에 다른 글을 직접 쓰기 전에는 cancel() — 늦게 온 그리기가 덮어쓰지 않게) */
function markdownPainter(el) {
  let text = "";
  let timer = null;
  let cost = 0;                                  // 지난번 그리는 데 걸린 시간 (ms)
  function paint() {
    timer = null;
    const t0 = performance.now();
    el.innerHTML = renderMarkdown(text);         // 마크다운 + 수식 렌더링
    cost = performance.now() - t0;
    scrollDown();
  }
  return {
    set(t) {
      text = t;
      if (!timer) timer = setTimeout(paint, Math.max(16, cost * 2));
    },
    flush() { if (timer) { clearTimeout(timer); paint(); } },
    cancel() { clearTimeout(timer); timer = null; },
  };
}

async function send(text, images = [], docs = []) {
  // (1) 사용자 메시지를 기록하고 화면에 표시
  //     이미지는 Ollama 형식대로 메시지의 images 필드에 넣는다 → 모델이 글+이미지를 함께 본다.
  //     기록(history)에 남겨 두므로 다음 질문에서도 같은 이미지·문서를 계속 참고할 수 있다.
  const userMsg = { role: "user", content: withAttachmentList(text, docs) };
  if (images.length) userMsg.images = images;
  history.push(userMsg);
  addMessage("user", text, images, docs);

  // (2) 모델의 말풍선 : [진행 과정] + [답변]. 처음에는 답변 칸에 "생각 중..." 표시
  const bubble = addMessage("assistant", "");
  const answer = document.createElement("div");
  answer.className = "md";                        // 마크다운 렌더링 영역
  answer.textContent = "생각 중...";
  bubble.appendChild(answer);
  const painter = markdownPainter(answer);

  let think = null;          // 지금 단계의 추론 상자 { box, text }
  let answerText = "";       // 지금 단계에서 받은 글. 도구를 부르면 그 단계의 '생각'으로 옮겨 가고, 아니면 최종 답변
  let steps = null;          // 진행 과정 목록 <ol> (첫 도구 호출이나 점검 때 만든다)
  let stepItem = null;       // 지금 단계의 항목 { step: 서버 단계 번호, li }
  let stepCount = 0;         // 화면에 보이는 단계 번호 (빈 답 재시도 등으로 서버 번호가 건너뛸 수 있어 따로 센다)
  let toolBox = null;        // 결과를 기다리는 도구 상자
  let checkItem = null;      // 점검 항목
  let failed = false;        // 서버가 오류를 보냈는지
  let finished = false;      // 마지막 조각(done)까지 받았는지
  const startedAt = Date.now();
  const timer = startTimer(bubble, startedAt);   // 답변 칸 아래의 시계 (경과 / 예상)

  sendBtn.disabled = true;
  controller = new AbortController();

  try {
    // (3) 서버에 대화 전체를 보내고 스트림을 한 줄씩 처리
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(chatRequestBody()),
      signal: controller.signal,
    });
    if (!res.ok) throw new Error(await errorText(res));

    for await (const d of readNdjson(res)) {
      if (d.expected_seconds) {                  // 예상 시간 (지난 답변들로 어림한 값)
        timer.setExpected(d.expected_seconds);
        continue;
      }
      if (d.notice) {                            // 서버가 보낸 안내 (예: 모델이 이미지를 볼 수 없음) → 답변 위에 표시
        const note = document.createElement("div");
        note.className = "notice";
        note.textContent = d.notice;
        answer.before(note);
        continue;
      }
      if (d.error) {                             // 서버가 보낸 오류
        failed = true;
        painter.cancel();
        showError(answer, d.error);
        continue;
      }
      if (d.thinking) {                          // 추론 조각 → 답변 바로 위 추론 상자에
        if (!think) {
          think = createThinkBox(bubble, answer);
          think.node = think.text.appendChild(document.createTextNode(""));
          if (!answerText) { painter.cancel(); answer.textContent = ""; }   // "생각 중..." 지우기
        }
        think.node.appendData(d.thinking);       // 이어 붙이기 (textContent += 는 매번 전체를 다시 만든다)
      }
      if (d.content) {                           // 글 조각 (도구를 부르면 생각, 아니면 답변이 된다)
        if (!answerText && think) think.box.open = false;   // 글이 시작되면 추론 상자를 접는다
        answerText += d.content;
        painter.set(answerText);                             // 바로 그리지 않고 묶어서 그린다
      }
      if (d.tool_call) {                         // [행동] 모델이 도구를 요청함
        if (!steps) steps = createSteps(bubble, answer);
        if (!stepItem || stepItem.step !== d.tool_call.step) {
          // 새 단계 : 지금까지 받은 글 · 추론을 이 단계의 '생각'으로 옮긴다
          if (think) think.box.open = false;
          stepItem = { step: d.tool_call.step,
                       li: createStepItem(steps, ++stepCount, answerText, think && think.box) };
          answerText = "";
          think = null;
        }
        toolBox = createToolBox(stepItem.li, d.tool_call);
        painter.cancel();
        answer.textContent = "도구 결과를 읽는 중...";
      }
      if (d.tool_result && toolBox) {            // [관찰] 도구 실행 결과
        fillToolBox(toolBox, d.tool_result);
        toolBox = null;
      }
      if (d.check) {                             // 답변 점검
        painter.flush();                         // 점검 받는 초안을 끝까지 그려 둔다
        if (!steps) steps = createSteps(bubble, answer);
        checkItem = renderCheck(steps, checkItem, d.check, answerText);
        if (d.check.status === "revise") {       // 초안은 점검 항목 안에 접어 두고, 고쳐 쓴 답을 새로 받는다
          if (think) { checkItem.appendChild(think.box); think.box.open = false; think = null; }
          answerText = "";
          painter.cancel();
          answer.textContent = "답변을 고쳐 쓰는 중...";
          stepItem = null;
        }
      }
      if (d.done) {                              // 마지막 조각
        finished = true;
        painter.flush();                         // 남은 글을 마저 그린다
        timer.stop();
        addMeta(bubble, startedAt, d);
      }
      scrollDown();
    }

    if (!finished && !failed) throw new Error("답변이 끝나기 전에 연결이 끊겼습니다.");

    // (4) 답변을 끝까지 받았으면 기록에 남기고, 아니면 방금 질문을 기록에서 뺀다
    //     진행 과정(생각 · 도구 · 점검)은 서버가 한 질문 안에서만 쓰고, 기록에는 최종 답변 글만 남긴다
    if (answerText && !failed) history.push({ role: "assistant", content: answerText });
    else history.pop();

  } catch (e) {
    // "새 대화"로 직접 취소한 경우(AbortError)는 오류로 표시하지 않는다
    painter.cancel();
    if (e.name !== "AbortError") showError(answer, "요청 실패: " + e.message);
    history.pop();

  } finally {
    timer.stop();                                // 오류 · 취소로 끝난 경우
    sendBtn.disabled = false;
    controller = null;
    input.focus();
  }
}




/* =====================================================================
   이벤트 연결
   ===================================================================== */

// 전송 버튼 / 폼 제출
form.addEventListener("submit", (e) => {
  e.preventDefault();                            // 페이지 새로고침 막기
  if (!CFG) return;                              // 설정을 아직 못 받았으면 무시
  const text = input.value.trim();
  const images = pendingImages;
  const docs = pendingDocs;
  if (uploading) { alert("문서 업로드가 끝난 뒤 전송하세요."); return; }
  if ((!text && !images.length && !docs.length) || sendBtn.disabled) return;   // 보낼 것이 없거나 응답 중이면 무시

  input.value = "";
  pendingImages = [];
  pendingDocs = [];
  renderPreviews();

  // 글 없이 첨부만 보낸 경우의 기본 질문
  const defaultQ = docs.length ? "첨부한 문서를 읽고 핵심 내용을 정리해 주세요."
                               : "이 이미지를 설명해 주세요.";
  send(text || defaultQ, images, docs);
});

// Enter = 전송, Shift+Enter = 줄바꿈
// isComposing: 한글 조합 중 Enter 는 글자 확정용이므로 전송하지 않는다
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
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

// 새 대화 : 진행 중인 요청을 취소하고 기록과 화면을 비운다
clearBtn.addEventListener("click", () => {
  controller?.abort();
  history = [];
  pendingImages = [];
  pendingDocs = [];
  renderPreviews();
  sessionId = newSessionId();                    // 새 대화는 DB 에서도 새 묶음으로 저장
  if (CFG) renderWelcome("새 대화를 시작하세요.");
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
   시작 : 설정 받기 → 스위치 상태 복원 → 도구 막대 · 첫 화면 그리기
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
  const userName = document.getElementById("userName");     // 로그인한 계정
  userName.textContent = CFG.user.email || CFG.user.name;
  userName.title = CFG.user.email;
  reflectBox.checked = CFG.reflect;              // 답변 점검의 처음 값 (config.json 의 agent.reflect)
  forgetOldSettings();
  loadSwitchState();
  renderToolbar();
  renderWelcome("무엇이든 물어보세요. 필요하면 MCP 도구를 씁니다.");
}

init();
