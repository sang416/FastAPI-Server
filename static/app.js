/* ==========================================================================
   챗봇 화면 동작
   --------------------------------------------------------------------------
   서버(agent_main.py)와 주고받는 것
     POST /api/chat       요청 { messages, think, session_id, web_search, search_count, use_db }
                          응답 NDJSON 스트림 (한 줄에 JSON 하나)
                            {thinking} {content} {tool_call} {tool_result} {error} {done, steps, saved, tokens_per_sec}
     POST /api/upload     문서 파일 → { name: 서버 저장 이름, original, size }
     GET  /api/db/status  { available, sessions, messages, last_at }  — 첫 화면 표시용

   한 번의 질문 흐름
     입력 · 첨부 → send() → /api/chat → readNdjson() 으로 한 줄씩 받으며
     추론 상자 / 도구 사용 상자 / 답변(마크다운)을 말풍선에 그린다 → history 에 기록

   목차
     1. DOM 요소
     2. 상태
     3. 말풍선 · 추론 상자 · 도구 상자
     4. 마크다운 + LaTeX 수식 → 안전한 HTML
     5. 첨부 (이미지 · 문서)
     6. 첫 화면 · 설정 (이전 대화 참조 / 웹 검색)
     7. 스트림 읽기 (NDJSON)
     8. 메시지 전송
     9. 이벤트 연결
    10. 시작
   ========================================================================== */

/* =====================================================================
   1. DOM 요소
   ===================================================================== */
const chatBox    = document.getElementById("chat");       // 스크롤되는 대화 영역
const list       = document.getElementById("list");       // 말풍선이 쌓이는 곳
const form       = document.getElementById("form");
const input      = document.getElementById("input");
const sendBtn    = document.getElementById("send");
const clearBtn   = document.getElementById("clear");      // 새 대화
const thinkBox   = document.getElementById("think");      // "추론 과정 보기" 체크박스
const attachBtn  = document.getElementById("attach");     // + 버튼
const fileInput  = document.getElementById("file");       // 숨겨진 파일 선택 창
const previews   = document.getElementById("previews");   // 첨부 미리보기 영역
const webBox     = document.getElementById("web");        // 웹 검색 스위치
const countRange = document.getElementById("count");      // 검색 결과 참조 개수 슬라이더 (1~20)
const countLabel = document.getElementById("countLabel");
const rangeBox   = document.getElementById("rangeBox");
const dbBadge    = document.getElementById("dbBadge");    // 도구 막대의 'DB 참조' 표시


/* =====================================================================
   2. 상태
   ===================================================================== */
const DOC_EXT = [".pdf", ".docx", ".txt", ".json", ".md"];   // 서버 DOC_EXT 와 같게
const ATTACH_MARK = "[첨부 문서]";                            // 서버 ATTACH_MARK 와 같게

let history = [];          // 대화 기록 [{role, content, images?}] — 요청마다 통째로 서버에 보낸다
let controller = null;     // 진행 중인 fetch 를 취소하기 위한 AbortController

let pendingImages = [];    // 다음 전송에 함께 보낼 이미지 (base64, 접두어 없음)
let pendingDocs = [];      // 다음 전송에 함께 보낼 문서 [{name: 서버 저장 이름, original, loading}]
let uploading = 0;         // 업로드 진행 중인 문서 수 (끝나기 전에는 전송을 막는다)

let sessionId = newSessionId();   // 이 대화의 id — DB 에 이 id 로 묶여 저장된다
let useDb = false;                // 이전 대화(DB) 참조 여부 — 첫 화면에서 고른다
let dbAvailable = false;          // 서버가 PostgreSQL 에 연결되어 있는지


/* =====================================================================
   3. 말풍선 · 추론 상자 · 도구 상자
   ===================================================================== */

/** 대화 영역을 맨 아래로 스크롤한다. */
function scrollDown() {
  chatBox.scrollTop = chatBox.scrollHeight;
}

/** 말풍선 하나를 만들어 목록에 붙이고, 그 말풍선 요소를 돌려준다.
 *  role: "user" | "assistant",  images: base64 배열,  docs: [{original}] */
function addMessage(role, text, images, docs) {
  document.getElementById("empty")?.remove();   // 첫 메시지면 첫 화면 제거

  const row = document.createElement("div");
  row.className = "msg " + role;
  const bubble = document.createElement("div");
  bubble.className = "bubble";

  if (images && images.length) {                // 첨부 이미지를 글 위에 표시
    const box = document.createElement("div");
    box.className = "imgs";
    for (const b64 of images) {
      const img = document.createElement("img");
      img.src = "data:image/jpeg;base64," + b64;
      box.appendChild(img);
    }
    bubble.appendChild(box);
  }
  if (docs && docs.length) {                    // 첨부 문서를 파일 이름 칩으로 표시
    const box = document.createElement("div");
    box.className = "docs";
    for (const d of docs) box.appendChild(makeChip(d.original));
    bubble.appendChild(box);
  }
  if (text) bubble.appendChild(document.createTextNode(text));   // HTML 로 해석하지 않으므로 안전

  row.appendChild(bubble);
  list.appendChild(row);
  scrollDown();
  return bubble;
}

/** 말풍선 안, 답변(answer) 앞에 접이식 '추론 과정' 상자를 만든다.
 *  { box: <details>, text: 추론 글이 쌓일 <div> } 를 돌려준다. */
function createThinkBox(bubble, answer) {
  const box = document.createElement("details");
  box.className = "think";
  box.open = true;                               // 추론 중에는 펼쳐 둔다
  box.innerHTML = "<summary>추론 과정</summary>";
  const text = document.createElement("div");
  box.appendChild(text);
  bubble.insertBefore(box, answer);
  return { box, text };
}

/** 말풍선 끝에 '도구 사용' 접이식 상자를 붙인다. 결과가 오면 fillToolBox 로 채운다. */
function createToolBox(bubble, call) {
  const box = document.createElement("details");
  box.className = "tool";
  const summary = document.createElement("summary");
  summary.textContent = "도구 사용: " + call.name + " … 실행 중";
  const pre = document.createElement("pre");
  pre.textContent = "인자: " + JSON.stringify(call.arguments, null, 2);
  box.append(summary, pre);
  bubble.appendChild(box);
  return box;
}

function fillToolBox(box, result) {
  box.querySelector("summary").textContent =
    "도구 사용: " + result.name + (result.error ? " … 실패" : " … 완료");
  if (result.error) box.classList.add("fail");
  box.querySelector("pre").textContent += "\n\n결과:\n" + result.preview;
}

/** 답변이 끝나면 "걸린 시간 · 초당 토큰 수 · 모델 호출 수 · DB 저장" 줄을 말풍선 아래에 붙인다. */
function addMeta(bubble, startedAt, tokensPerSec, steps, saved) {
  const sec = ((Date.now() - startedAt) / 1000).toFixed(1);
  const meta = document.createElement("div");
  meta.className = "meta";
  meta.textContent = sec + "초"
                   + (tokensPerSec ? " · " + tokensPerSec + " tok/s" : "")
                   + (steps > 1 ? " · 모델 호출 " + steps + "회" : "")
                   + (saved ? " · DB 저장됨" : "");
  bubble.appendChild(meta);
}

/** 요소에 빨간 오류 문구를 표시한다. */
function showError(el, message) {
  el.textContent = message;
  el.className = "error";
}


/* =====================================================================
   4. 마크다운 + LaTeX 수식 → 안전한 HTML
   ---------------------------------------------------------------------
   marked 가 수식 안의 _ \ * 등을 마크다운 문법으로 망가뜨리지 않도록
   ① 코드 블록 → ② 수식을 자리표시자로 빼 두고, 마크다운 변환 후 되돌린다.
   ===================================================================== */
function renderMarkdown(src) {
  const codes = [], maths = [];

  // ① 코드(```...``` / `...`) 안의 $ 는 수식이 아니므로 먼저 보호
  let text = src.replace(/```[\s\S]*?(?:```|$)|`[^`\n]*`/g, (m) => {
    codes.push(m);
    return "\u0000CODE" + (codes.length - 1) + "\u0000";
  });

  // ② 수식: $$...$$, \[...\] (블록) / \(...\), $...$ (인라인)
  text = text.replace(
    /\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$(?!\s)([^$\n]+?)(?<!\s)\$/g,
    (m, d1, d2, i1, i2) => {
      const display = d1 !== undefined || d2 !== undefined;
      const tex = d1 ?? d2 ?? i1 ?? i2;
      let html;
      try {
        html = katex.renderToString(tex.trim(), { displayMode: display, throwOnError: false });
      } catch (e) {
        return m;                                   // 렌더 실패 시 원문 유지
      }
      maths.push(html);
      // 블록 수식은 앞뒤를 빈 줄로 감싸 독립 문단이 되게 한다
      const ph = "MATHPH" + (maths.length - 1) + "X";
      return display ? "\n\n" + ph + "\n\n" : ph;
    }
  );

  // ③ 코드 되돌리기 → 마크다운 변환 → 수식 되돌리기 → 정화(XSS 방지)
  text = text.replace(/\u0000CODE(\d+)\u0000/g, (_, i) => codes[i]);
  let html = marked.parse(text, { breaks: true, gfm: true });
  html = html.replace(/<p>\s*MATHPH(\d+)X\s*<\/p>|MATHPH(\d+)X/g,
                      (_, a, b) => maths[a ?? b]);
  return DOMPurify.sanitize(html);
}


/* =====================================================================
   5. 첨부 : 이미지(base64 로 바로 전송) · 문서(서버에 업로드 후 이름만 전송)
   ===================================================================== */

/** 이미지 파일을 읽어 (긴 변 최대 1280px 로 줄인 뒤) JPEG base64 문자열로 돌려준다.
 *  휴대폰 사진은 수 MB 라서 그대로 보내면 느리고, 모델도 어차피 작게 줄여 본다.
 *  Ollama 는 'data:image/jpeg;base64,' 접두어 없는 순수 base64 를 받는다. */
function fileToBase64(file, maxSide = 1280) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      const scale = Math.min(1, maxSide / Math.max(img.width, img.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(img.width * scale);
      canvas.height = Math.round(img.height * scale);
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#fff";                        // 투명 PNG 배경을 흰색으로
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      URL.revokeObjectURL(url);
      resolve(canvas.toDataURL("image/jpeg", 0.9).split(",")[1]);
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("이미지를 읽을 수 없습니다: " + file.name)); };
    img.src = url;
  });
}

/** 확장자로 첨부 문서인지 판단한다. */
function isDoc(file) {
  const lower = file.name.toLowerCase();
  return DOC_EXT.some((e) => lower.endsWith(e));
}

/** 문서 파일을 서버(/api/upload)에 올리고 {name, original, size} 를 돌려받는다. */
async function uploadDoc(file) {
  const fd = new FormData();
  fd.append("file", file);
  const res = await fetch("/api/upload", { method: "POST", body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(file.name + ": " + (data.detail || "업로드 실패 " + res.status));
  return data;
}

/** 파일 이름 칩(확장자 + 이름) 요소를 만든다. */
function makeChip(filename) {
  const chip = document.createElement("div");
  chip.className = "chip";
  chip.title = filename;
  const ext = document.createElement("span");
  ext.className = "ext";
  ext.textContent = filename.split(".").pop();
  const name = document.createElement("span");
  name.className = "name";
  name.textContent = filename;
  chip.append(ext, name);
  return chip;
}

/** 미리보기 모서리의 첨부 취소(×) 버튼을 만든다. */
function makeRemoveButton(onRemove) {
  const del = document.createElement("button");
  del.type = "button";
  del.textContent = "×";
  del.title = "첨부 취소";
  del.onclick = onRemove;
  return del;
}

/** 첨부 대기 중인 문서(pendingDocs) 칩과 이미지(pendingImages) 썸네일을 입력창 위에 다시 그린다. */
function renderPreviews() {
  previews.innerHTML = "";
  pendingDocs.forEach((d, i) => {
    const chip = makeChip(d.original);
    if (d.loading) {                             // 업로드 중에는 취소 버튼 없이 흐리게
      chip.classList.add("loading");
      chip.querySelector(".name").textContent = d.original + " (업로드 중…)";
    } else {
      chip.appendChild(makeRemoveButton(() => { pendingDocs.splice(i, 1); renderPreviews(); }));
    }
    previews.appendChild(chip);
  });
  pendingImages.forEach((b64, i) => {
    const wrap = document.createElement("div");
    wrap.className = "thumb";
    const img = document.createElement("img");
    img.src = "data:image/jpeg;base64," + b64;
    wrap.append(img, makeRemoveButton(() => { pendingImages.splice(i, 1); renderPreviews(); }));
    previews.appendChild(wrap);
  });
}

/** 고른 파일들을 처리한다 : 이미지 → pendingImages, 문서 → 업로드 후 pendingDocs. */
async function addFiles(files) {
  const jobs = files.map(async (file) => {
    try {
      if (file.type.startsWith("image/")) {
        pendingImages.push(await fileToBase64(file));
      } else if (isDoc(file)) {
        const slot = { name: "", original: file.name, loading: true };   // 업로드 중 자리부터 표시
        pendingDocs.push(slot);
        uploading++;
        renderPreviews();
        try {
          Object.assign(slot, await uploadDoc(file), { loading: false });
        } catch (e) {
          pendingDocs = pendingDocs.filter((d) => d !== slot);           // 실패하면 자리 제거
          throw e;
        } finally {
          uploading--;
        }
      } else {
        throw new Error(file.name + ": 지원하지 않는 형식입니다 (이미지, " + DOC_EXT.join(", ") + ")");
      }
    } catch (e) {
      alert(e.message);
    }
    renderPreviews();
  });
  await Promise.all(jobs);
}


/* =====================================================================
   6. 첫 화면 · 설정 (이전 대화 참조 / 웹 검색)
   ===================================================================== */

/** 대화 id 만들기. crypto.randomUUID 는 https 나 localhost 에서만 있으므로 대신할 방법도 둔다. */
function newSessionId() {
  if (window.crypto?.randomUUID) return crypto.randomUUID();
  return Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
}

/** 첫 화면 : 안내 문구 + '이전 대화(DB) 참조' 선택 상자를 그리고, DB 상태를 서버에서 받아 채운다.
 *  message 는 코드 안의 고정 문구만 넘긴다 (innerHTML 로 들어가므로 사용자 입력을 넘기지 말 것). */
function renderWelcome(message) {
  list.innerHTML = `
    <div class="empty" id="empty">
      ${message}<br>
      예) "지금 몇 시야?" · "RAG 개념을 정리해서 rag-basics.md 로 저장해 줘"<br>
      + 버튼: 이미지 · PDF · DOCX · TXT · JSON · MD 첨부 · Enter: 전송 · Shift+Enter: 줄바꿈<br>
      <div class="dbcard" id="dbcard">
        <div class="title">이전 대화 기록 (PostgreSQL)</div>
        <div class="info" id="dbinfo">DB 상태 확인 중…</div>
        <label><input type="checkbox" id="useDb"> 이전 대화를 참조해서 답변하기</label>
      </div>
    </div>`;
  const box = document.getElementById("useDb");
  box.checked = useDb;
  box.addEventListener("change", () => {
    useDb = box.checked;
    localStorage.setItem("useDb", useDb ? "1" : "0");
    updateDbBadge();
  });
  loadDbStatus();
}

/** /api/db/status 로 저장된 대화 수를 받아 첫 화면 상자에 표시한다. DB 가 없으면 선택을 막는다. */
async function loadDbStatus() {
  const info = document.getElementById("dbinfo");
  const card = document.getElementById("dbcard");
  const box  = document.getElementById("useDb");
  try {
    const st = await (await fetch("/api/db/status")).json();
    dbAvailable = st.available;
    if (!info) return;                               // 그새 대화가 시작돼 첫 화면이 사라진 경우
    if (!st.available) {
      info.textContent = "DB 에 연결되지 않아 대화가 저장되지 않습니다.";
    } else if (!st.messages) {
      info.textContent = "아직 저장된 대화가 없습니다. 이번 대화부터 저장됩니다.";
    } else {
      const last = new Date(st.last_at).toLocaleString("ko-KR", { dateStyle: "short", timeStyle: "short" });
      info.textContent = `저장된 대화 ${st.sessions}개 · 메시지 ${st.messages}개 · 마지막 ${last}`;
    }
  } catch (e) {
    dbAvailable = false;
    if (info) info.textContent = "DB 상태를 확인하지 못했습니다.";
  }
  if (!dbAvailable && box) {
    box.disabled = true; box.checked = false; useDb = false;
    card.classList.add("disabled");
  }
  updateDbBadge();
}

/** 도구 막대 오른쪽의 '이전 대화 참조 켬/끔' 표시를 갱신한다. */
function updateDbBadge() {
  const on = useDb && dbAvailable;
  dbBadge.textContent = on ? "이전 대화 참조 켬" : (dbAvailable ? "이전 대화 참조 끔" : "DB 연결 안 됨");
  dbBadge.classList.toggle("on", on);
}

/** 웹 검색 스위치 · 슬라이더 상태를 화면에 반영하고 다음 접속을 위해 저장한다. */
function updateSearchUi() {
  countLabel.textContent = countRange.value;
  countRange.disabled = !webBox.checked;
  rangeBox.classList.toggle("off", !webBox.checked);
  localStorage.setItem("web", webBox.checked ? "1" : "0");
  localStorage.setItem("count", countRange.value);
}


/* =====================================================================
   7. 스트림 읽기 : 서버가 보내는 NDJSON 을 한 줄씩 객체로 꺼내 준다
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
   8. 메시지 전송 : 요청 → 스트림 수신 → 화면 갱신 → 기록 정리
   ===================================================================== */

/** 모델에게 보낼 사용자 메시지 글.  문서는 내용 대신 '서버에 저장된 파일 이름' 목록만 붙인다
 *  → 모델이 MCP 도구(notes__read_document)로 필요한 만큼 읽는다. */
function withAttachmentList(text, docs) {
  if (!docs.length) return text;
  return text + "\n\n" + ATTACH_MARK + " (notes__read_document 도구의 name 으로 사용)\n"
       + docs.map((d) => "- " + d.name + "  (원래 이름: " + d.original + ")").join("\n");
}

/** /api/chat 요청 본문 (서버의 ChatRequest 와 같은 모양). */
function chatRequestBody() {
  return {
    messages: history,
    think: thinkBox.checked,
    session_id: sessionId,                   // DB 저장용 대화 id
    web_search: webBox.checked,              // 웹 검색 사용 여부
    search_count: Number(countRange.value),  // 참조할 검색 결과 수 (1~20)
    use_db: useDb && dbAvailable,            // 이전 대화(DB) 참조 여부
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

  // (2) 모델의 빈 말풍선을 먼저 만들어 두고 "생각 중..." 표시
  const bubble = addMessage("assistant", "");
  let answer = document.createElement("div");     // 도구 호출이 끼면 새 답변 칸으로 바뀌므로 let
  answer.className = "md";                        // 마크다운 렌더링 영역
  answer.textContent = "생각 중...";
  bubble.appendChild(answer);

  let think = null;          // 추론 상자 { box, text } — 단계마다 새로 만든다
  let answerText = "";       // 지금 단계에서 받은 답변
  let full = "";             // 앞 단계들에서 받은 답변 (도구 호출 전 "확인해 볼게요" 같은 말)
  let toolBox = null;        // 결과를 기다리는 도구 상자
  const startedAt = Date.now();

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

    for await (const d of readNdjson(res)) {
      if (d.error) {                             // 서버가 보낸 오류
        showError(answer, d.error);
        continue;
      }
      if (d.thinking) {                          // 추론 조각
        if (!think) {
          think = createThinkBox(bubble, answer);
          answer.textContent = "";               // "생각 중..." 지우기
        }
        think.text.textContent += d.thinking;
      }
      if (d.content) {                           // 답변 조각
        if (!answerText && think) think.box.open = false;   // 답변이 시작되면 추론 상자를 접는다
        answerText += d.content;
        answer.innerHTML = renderMarkdown(answerText);       // 마크다운 + 수식 렌더링
      }
      if (d.tool_call) {                         // 모델이 도구를 요청함
        if (think) think.box.open = false;
        if (answerText) { full += answerText + "\n\n"; answerText = ""; }
        else answer.remove();                    // 비어 있는 "생각 중..." 칸은 치운다
        toolBox = createToolBox(bubble, d.tool_call);
        answer = document.createElement("div");  // 도구 상자 아래에 새 답변 칸
        answer.className = "md";
        answer.textContent = "도구 결과를 읽는 중...";
        bubble.appendChild(answer);
        think = null;                            // 다음 단계의 추론은 새 상자에
      }
      if (d.tool_result && toolBox) {            // 도구 실행 결과
        fillToolBox(toolBox, d.tool_result);
        toolBox = null;
      }
      if (d.done) addMeta(bubble, startedAt, d.tokens_per_sec, d.steps, d.saved);   // 마지막 조각
      scrollDown();
    }

    // (4) 답변을 받았으면 기록에 남기고, 못 받았으면 방금 질문을 기록에서 뺀다
    //     도구 호출 과정은 서버가 한 질문 안에서만 쓰고, 기록에는 최종 답변 글만 남긴다
    if (full || answerText) history.push({ role: "assistant", content: full + answerText });
    else history.pop();

  } catch (e) {
    // "새 대화"로 직접 취소한 경우(AbortError)는 오류로 표시하지 않는다
    if (e.name !== "AbortError") showError(answer, "요청 실패: " + e.message);
    history.pop();

  } finally {
    sendBtn.disabled = false;
    controller = null;
    input.focus();
  }
}


/* =====================================================================
   9. 이벤트 연결
   ===================================================================== */

// 전송 버튼 / 폼 제출
form.addEventListener("submit", (e) => {
  e.preventDefault();                            // 페이지 새로고침 막기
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

// 웹 검색 스위치 · 슬라이더
webBox.addEventListener("change", updateSearchUi);
countRange.addEventListener("input", updateSearchUi);

// 새 대화 : 진행 중인 요청을 취소하고 기록과 화면을 비운다
clearBtn.addEventListener("click", () => {
  controller?.abort();
  history = [];
  pendingImages = [];
  pendingDocs = [];
  renderPreviews();
  sessionId = newSessionId();                    // 새 대화는 DB 에서도 새 묶음으로 저장
  renderWelcome("새 대화를 시작하세요.");
  input.focus();
});


/* =====================================================================
   10. 시작 : 지난번 설정 복원 → 첫 화면 그리기
   ===================================================================== */
webBox.checked = localStorage.getItem("web") === "1";
countRange.value = localStorage.getItem("count") || "5";
useDb = localStorage.getItem("useDb") === "1";
updateSearchUi();
renderWelcome("무엇이든 물어보세요. 필요하면 MCP 도구를 씁니다.");
