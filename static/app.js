/* ==========================================================================
   챗봇 화면 동작
   --------------------------------------------------------------------------
   서버(agent_main.py)와 주고받는 것
     GET  /api/config     시작할 때 한 번 : { model, attach_mark, doc_ext, reflect, db_available, switches[] }
                          switches[] 는 mcp_servers.json 의 'switch' 가 있는 서버들
                            { id, label, placement(toolbar|welcome), default, title, card_title,
                              description, requires, available, slider{label,min,max,default}|null }
     POST /api/chat       요청 { messages, think, reflect, session_id, switches{id:bool}, sliders{id:int} }
                          응답 NDJSON 스트림 (한 줄에 JSON 하나)
                            {thinking} {content} {tool_call} {tool_result} {check} {notice} {error}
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
     정보 한 줄 (시간 · 토큰 · 점검 결과 · DB 저장)

   스위치
     스위치는 코드에 적혀 있지 않다. /api/config 의 switches 로 도구 막대(toolbar)와
     첫 화면 카드(welcome)를 만든다. 켜짐 상태 · 슬라이더 값은 기억하지 않고
     페이지를 열 때마다 mcp_servers.json 의 default 값으로 시작한다.

   목차
     1. DOM 요소
     2. 상태
     3. 말풍선 · 추론 상자 · 진행 과정(ReAct 단계 · 도구 상자 · 점검)
     4. 마크다운 + LaTeX 수식 → 안전한 HTML
     5. 첨부 (이미지 · 문서)
     6. 스위치 · 첫 화면
     7. 스트림 읽기 (NDJSON)
     8. 메시지 전송
     9. 이벤트 연결
    10. 시작
   ========================================================================== */

/* =====================================================================
   1. DOM 요소
   ===================================================================== */
const chatBox   = document.getElementById("chat");              // 스크롤되는 대화 영역
const list      = document.getElementById("list");              // 말풍선이 쌓이는 곳
const form      = document.getElementById("form");
const input     = document.getElementById("input");
const sendBtn   = document.getElementById("send");
const clearBtn  = document.getElementById("clear");             // 새 대화
const thinkBox  = document.getElementById("think");             // "추론 과정 보기" 체크박스
const reflectBox = document.getElementById("reflect");          // "답변 점검" 체크박스
const attachBtn = document.getElementById("attach");            // + 버튼
const fileInput = document.getElementById("file");              // 숨겨진 파일 선택 창
const previews  = document.getElementById("previews");          // 첨부 미리보기 영역
const toolbarSwitches = document.getElementById("toolbarSwitches");  // 도구 막대 왼쪽 : 스위치들
const badges    = document.getElementById("badges");            // 도구 막대 오른쪽 : 켜짐/끔 배지


/* =====================================================================
   2. 상태
   ===================================================================== */
let CFG = null;            // /api/config 응답 (10. 시작에서 채운다)

// 로그인이 풀렸으면(서버가 401) 로그인 화면으로 보낸다 — 모든 fetch 에 적용
const rawFetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const res = await rawFetch(...args);
  if (res.status === 401) location.href = "/login";
  return res;
};

let history = [];          // 대화 기록 [{role, content, images?}] — 요청마다 통째로 서버에 보낸다
let controller = null;     // 진행 중인 fetch 를 취소하기 위한 AbortController

let pendingImages = [];    // 다음 전송에 함께 보낼 이미지 (base64, 접두어 없음)
let pendingDocs = [];      // 다음 전송에 함께 보낼 문서 [{name: 서버 저장 이름, original, loading}]
let uploading = 0;         // 업로드 진행 중인 문서 수 (끝나기 전에는 전송을 막는다)

let sessionId = newSessionId();   // 이 대화의 id — DB 에 이 id 로 묶여 저장된다
const switchOn = {};              // 서버 이름 → 스위치 켜짐 여부
const sliderVal = {};             // 서버 이름 → 슬라이더 값


/* =====================================================================
   3. 말풍선 · 추론 상자 · 진행 과정(ReAct 단계 · 도구 상자 · 점검)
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

/** 말풍선 안, 답변(answer) 앞에 '진행 과정' 목록을 만들고 그 <ol> 을 돌려준다. */
function createSteps(bubble, answer) {
  const box = document.createElement("div");
  box.className = "steps";
  const title = document.createElement("div");
  title.className = "steps-title";
  title.textContent = "진행 과정 · 생각 → 행동 → 관찰";
  const ol = document.createElement("ol");
  box.append(title, ol);
  bubble.insertBefore(box, answer);
  return ol;
}

/** 진행 과정에 단계 하나를 붙인다.
 *  thought : 이 단계에서 모델이 도구를 부르며 쓴 글,  thinkEl : 이 단계의 추론 상자(있으면 이리로 옮긴다) */
function createStepItem(ol, n, thought, thinkEl) {
  const li = document.createElement("li");
  li.className = "step";
  const head = document.createElement("div");
  head.className = "step-head";
  head.textContent = n + "단계";
  li.appendChild(head);
  if (thinkEl) li.appendChild(thinkEl);
  if (thought.trim()) {
    const t = document.createElement("div");
    t.className = "thought md";
    t.innerHTML = renderMarkdown(thought.trim());
    li.appendChild(t);
  }
  ol.appendChild(li);
  return li;
}

/** 점검 항목을 만들거나 고친다.  check : {status, issues},  draft : 고치기 전 답변 (revise 일 때만) */
function renderCheck(ol, li, check, draft) {
  if (!li) {
    li = document.createElement("li");
    li.className = "step check";
    ol.appendChild(li);
  }
  li.dataset.status = check.status;
  li.textContent = "";
  const head = document.createElement("div");
  head.className = "step-head";
  head.textContent = "점검";
  const body = document.createElement("div");
  body.className = "check-text";
  body.textContent = {
    running: "답변을 확인하는 중…",
    ok: "통과 — 질문 · 도구 결과와 어긋나는 점이 없습니다.",
    revise: "고칠 점: " + (check.issues || "") + " → 답변을 다시 씁니다.",
    skipped: "점검하지 못해 처음 답변을 그대로 씁니다.",
  }[check.status] || check.status;
  li.append(head, body);
  if (check.status === "revise" && draft) {          // 고치기 전 답변은 접어서 남겨 둔다
    const old = document.createElement("details");
    old.className = "draft";
    old.innerHTML = "<summary>처음 답변 보기</summary>";
    const md = document.createElement("div");
    md.className = "md";
    md.innerHTML = renderMarkdown(draft);
    old.appendChild(md);
    li.appendChild(old);
  }
  return li;
}

/** 단계 항목(parent) 안에 '도구 사용' 접이식 상자를 붙인다 (행동 = 인자, 관찰 = 결과). 결과가 오면 fillToolBox 로 채운다. */
function createToolBox(parent, call) {
  const box = document.createElement("details");
  box.className = "tool";
  const summary = document.createElement("summary");
  summary.textContent = "도구 사용: " + call.name + " … 실행 중";
  const pre = document.createElement("pre");
  pre.textContent = "인자: " + JSON.stringify(call.arguments, null, 2);
  box.append(summary, pre);
  parent.appendChild(box);
  return box;
}

/** 도구 결과로 상자를 채운다 : 결과 글(앞부분) + 이미지 썸네일 + 저장된 파일 칩.
 *  이미지 · 파일이 있으면 바로 보이도록 상자를 펼친다. */
function fillToolBox(box, result) {
  const images = result.images || [], files = result.files || [];
  const extra = [images.length && "이미지 " + images.length + "장", files.length && "파일 " + files.length + "개"]
    .filter(Boolean).join(" · ");
  box.querySelector("summary").textContent =
    "도구 사용: " + result.name + (result.error ? " … 실패" : " … 완료") + (extra ? " (" + extra + ")" : "");
  if (result.error) box.classList.add("fail");
  box.querySelector("pre").textContent += "\n\n결과:\n" + result.preview;

  if (images.length) {
    const wrap = document.createElement("div");
    wrap.className = "imgs";
    for (const src of images) {
      if (!src.startsWith("data:image/")) continue;   // 서버가 만든 data URL 만 그린다
      const img = document.createElement("img");
      img.src = src;
      img.title = "클릭하면 크게 보기";
      img.onclick = () => {                         // 새 탭에 원본 크기로 (data URL 은 주소창으로 열 수 없어 직접 그린다)
        const w = window.open();
        if (!w) return;
        const big = w.document.createElement("img");
        big.src = src;
        w.document.body.appendChild(big);
      };
      wrap.appendChild(img);
    }
    box.appendChild(wrap);
  }
  if (files.length) {
    const wrap = document.createElement("div");
    wrap.className = "docs";
    for (const f of files) wrap.appendChild(makeChip(f.original));
    box.appendChild(wrap);
  }
  if (images.length || files.length) box.open = true;
}

/** 답변이 끝나면 말풍선 아래에 정보 한 줄을 붙인다.
 *  예) "3.2초 · 41.7 tok/s · 모델 호출 2회 · 입력 5,120토큰 · 옛 메시지 4개 제외 · 점검 통과 · DB 저장됨"
 *  done : 서버의 마지막 이벤트 {steps, saved, dropped, check_status, prompt_tokens, tokens_per_sec} */
function addMeta(bubble, startedAt, done) {
  const parts = [((Date.now() - startedAt) / 1000).toFixed(1) + "초"];
  if (done.tokens_per_sec) parts.push(done.tokens_per_sec + " tok/s");
  if (done.steps > 1)      parts.push("모델 호출 " + done.steps + "회");
  if (done.prompt_tokens)  parts.push("입력 " + done.prompt_tokens.toLocaleString() + "토큰");
  if (done.dropped)        parts.push("옛 메시지 " + done.dropped + "개 제외");   // 토큰 예산 초과로 빼고 보냄
  if (done.check_status)   parts.push({ ok: "점검 통과", revise: "점검 후 고쳐 씀", skipped: "점검 못 함" }[done.check_status] || "");
  if (done.saved)          parts.push("DB 저장됨");
  const meta = document.createElement("div");
  meta.className = "meta";
  meta.textContent = parts.join(" · ");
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

// 답변 속 링크(출처 등)는 새 탭에서 연다 → 눌러도 대화 화면이 사라지지 않는다.
// 정화(sanitize)가 끝난 뒤 붙이므로 target 을 허용 목록에 넣을 필요가 없다. noopener 로 새 탭이 이 창을 건드리지 못하게 한다.
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A" && node.getAttribute("href")) {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
});


/* =====================================================================
   5. 첨부 : 이미지(base64 로 바로 전송) · 문서(서버에 업로드 후 이름만 전송)
   ===================================================================== */

/** 확장자 → MIME. 파일 선택 창의 accept 에 둘 다 적어야 휴대폰에서도 문서가 보인다. */
const DOC_MIME = {
  ".pdf":  "application/pdf",
  ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  ".txt":  "text/plain",
  ".json": "application/json",
  ".md":   "text/markdown",
};

/** 파일 선택 창에서 고를 수 있는 형식 : 이미지 + config 의 doc_ext (확장자 · MIME). */
function fileAccept() {
  const mimes = CFG.doc_ext.map((e) => DOC_MIME[e]).filter(Boolean);
  return ["image/*", ...CFG.doc_ext, ...mimes].join(",");
}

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

/** 확장자로 첨부 문서인지 판단한다 (config 의 doc_ext). */
function isDoc(file) {
  const lower = file.name.toLowerCase();
  return CFG.doc_ext.some((e) => lower.endsWith(e));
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
        throw new Error(file.name + ": 지원하지 않는 형식입니다 (이미지, " + CFG.doc_ext.join(", ") + ")");
      }
    } catch (e) {
      alert(e.message);
    }
    renderPreviews();
  });
  await Promise.all(jobs);
}


/* =====================================================================
   6. 스위치 · 첫 화면
   ---------------------------------------------------------------------
   CFG.switches 의 각 스위치를
     placement "toolbar" → 도구 막대의 체크박스 (+ 슬라이더)
     placement "welcome" → 첫 화면 카드의 체크박스 + 도구 막대 오른쪽의 켜짐/끔 배지
   로 그린다.  available=false (서버 연결 실패 · DB 없음) 면 끈 채로 막아 둔다.
   ===================================================================== */

/** 대화 id 만들기. crypto.randomUUID 는 https 나 localhost 에서만 있으므로 대신할 방법도 둔다. */
function newSessionId() {
  if (window.crypto?.randomUUID) return crypto.randomUUID();
  return Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
}

/** 예전 버전이 localStorage 에 기억해 두던 스위치 · 슬라이더 값을 지운다 (지금은 기억하지 않는다). */
function forgetOldSettings() {
  for (const key of Object.keys(localStorage)) {
    if (key.startsWith("switch:") || key.startsWith("slider:") || ["web", "count", "useDb"].includes(key)) {
      localStorage.removeItem(key);
    }
  }
}

/** 슬라이더 값을 min~max 로 맞춘다. */
function clampSlider(slider, value) {
  return Math.min(slider.max, Math.max(slider.min, Number(value)));
}

/** 시작할 때 : 스위치 · 슬라이더를 기본값(mcp_servers.json 의 default)으로 맞춘다 (쓸 수 없는 스위치는 끔). */
function loadSwitchState() {
  for (const sw of CFG.switches) {
    switchOn[sw.id] = sw.available && sw.default;
    if (sw.slider) sliderVal[sw.id] = clampSlider(sw.slider, sw.slider.default);
  }
}

/** 스위치를 켜거나 끄고, 화면(배지 · 슬라이더)을 맞춘다. */
function setSwitch(id, on) {
  switchOn[id] = on;
  updateBadges();
  document.getElementById("range-" + id)?.classList.toggle("off", !on);
  const range = document.querySelector(`#range-${id} input`);
  if (range) range.disabled = !on;
}

/** 슬라이더 문구 : label 의 {n} 을 현재 값으로. */
function sliderText(sw) {
  return sw.slider.label.replace("{n}", sliderVal[sw.id]);
}

/** 도구 막대 체크박스 하나 (+ 슬라이더가 있으면 그 뒤에). */
function makeToolbarSwitch(sw) {
  const group = document.createElement("span");
  group.className = "switch-group";

  const label = document.createElement("label");
  label.title = sw.available ? sw.title : "서버에 연결되지 않아 쓸 수 없습니다";
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = switchOn[sw.id];
  box.disabled = !sw.available;
  box.addEventListener("change", () => setSwitch(sw.id, box.checked));
  label.append(box, " " + sw.label);
  group.appendChild(label);

  if (sw.slider) {
    const wrap = document.createElement("span");
    wrap.className = "range" + (switchOn[sw.id] ? "" : " off");   // 꺼져 있으면 흐리게
    wrap.id = "range-" + sw.id;
    const range = document.createElement("input");
    range.type = "range";
    range.min = sw.slider.min;
    range.max = sw.slider.max;
    range.step = 1;
    range.value = sliderVal[sw.id];
    range.disabled = !switchOn[sw.id];
    const text = document.createElement("span");
    text.textContent = sliderText(sw);
    range.addEventListener("input", () => {
      sliderVal[sw.id] = Number(range.value);
      text.textContent = sliderText(sw);
    });
    wrap.append(range, text);
    group.appendChild(wrap);
  }
  return group;
}

/** 도구 막대 : 왼쪽 toolbar 스위치들, 오른쪽 welcome 스위치들의 배지. */
function renderToolbar() {
  toolbarSwitches.innerHTML = "";
  badges.innerHTML = "";
  for (const sw of CFG.switches) {
    if (sw.placement === "toolbar") {
      toolbarSwitches.appendChild(makeToolbarSwitch(sw));
    } else {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.id = "badge-" + sw.id;
      badges.appendChild(badge);
    }
  }
  updateBadges();
}

/** welcome 스위치 배지 글자 · 색을 지금 상태에 맞춘다. */
function updateBadges() {
  for (const sw of CFG.switches) {
    const badge = document.getElementById("badge-" + sw.id);
    if (!badge) continue;
    const on = switchOn[sw.id];
    badge.textContent = !sw.available ? sw.label + " 불가" : sw.label + (on ? " 켬" : " 끔");
    badge.classList.toggle("on", on);
  }
}

/** 첫 화면 카드 하나 : 제목 · 상태 글 · 체크박스. */
function makeWelcomeCard(sw) {
  const card = document.createElement("div");
  card.className = "switch-card" + (sw.available ? "" : " disabled");

  const title = document.createElement("div");
  title.className = "title";
  title.textContent = sw.card_title;

  const info = document.createElement("div");
  info.className = "info";
  info.id = "info-" + sw.id;
  if (!sw.available) {
    info.textContent = sw.requires === "db" ? "DB 에 연결되지 않아 쓸 수 없습니다." : "서버에 연결되지 않아 쓸 수 없습니다.";
  } else if (sw.requires === "db") {
    info.textContent = "DB 상태 확인 중…";               // loadDbStatus 가 채운다
  }

  const label = document.createElement("label");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = switchOn[sw.id];
  box.disabled = !sw.available;
  box.addEventListener("change", () => setSwitch(sw.id, box.checked));
  label.append(box, " " + sw.description);

  card.append(title, info, label);
  return card;
}

/** 첫 화면 : 안내 문구 + welcome 스위치 카드들.  message 는 첫 줄 문구. */
function renderWelcome(message) {
  const empty = document.createElement("div");
  empty.className = "empty";
  empty.id = "empty";
  const lines = [
    message,
    '예) "지금 몇 시야?" · "RAG 개념을 정리해서 rag-basics.md 로 저장해 줘"',
    "+ 버튼: 이미지 · " + CFG.doc_ext.map((e) => e.slice(1).toUpperCase()).join(" · ")
      + " 첨부 · Enter: 전송 · Shift+Enter: 줄바꿈",
  ];
  for (const line of lines) {
    empty.append(line, document.createElement("br"));
  }
  for (const sw of CFG.switches.filter((s) => s.placement === "welcome")) {
    empty.appendChild(makeWelcomeCard(sw));
  }
  list.innerHTML = "";
  list.appendChild(empty);
  loadDbStatus();
}

/** DB 가 필요한 카드에 저장된 대화 수를 표시한다 (/api/db/status). */
async function loadDbStatus() {
  const dbCards = CFG.switches.filter((s) => s.placement === "welcome" && s.requires === "db" && s.available);
  if (!dbCards.length) return;
  let text;
  try {
    const st = await (await fetch("/api/db/status")).json();
    if (!st.available) {
      text = "DB 에 연결되지 않아 대화가 저장되지 않습니다.";
    } else if (!st.messages) {
      text = "아직 저장된 대화가 없습니다. 이번 대화부터 저장됩니다.";
    } else {
      const last = new Date(st.last_at).toLocaleString("ko-KR", { dateStyle: "short", timeStyle: "short" });
      text = `저장된 대화 ${st.sessions}개 · 메시지 ${st.messages}개 · 마지막 ${last}`;
    }
  } catch (e) {
    text = "DB 상태를 확인하지 못했습니다.";
  }
  for (const sw of dbCards) {
    const info = document.getElementById("info-" + sw.id);   // 그새 대화가 시작돼 카드가 없을 수 있다
    if (info) info.textContent = text;
  }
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

  let think = null;          // 지금 단계의 추론 상자 { box, text }
  let answerText = "";       // 지금 단계에서 받은 글. 도구를 부르면 그 단계의 '생각'으로 옮겨 가고, 아니면 최종 답변
  let steps = null;          // 진행 과정 목록 <ol> (첫 도구 호출이나 점검 때 만든다)
  let stepItem = null;       // 지금 단계의 항목 { step: 서버 단계 번호, li }
  let stepCount = 0;         // 화면에 보이는 단계 번호 (빈 답 재시도 등으로 서버 번호가 건너뛸 수 있어 따로 센다)
  let toolBox = null;        // 결과를 기다리는 도구 상자
  let checkItem = null;      // 점검 항목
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
      if (d.notice) {                            // 서버가 보낸 안내 (예: 모델이 이미지를 볼 수 없음) → 답변 위에 표시
        const note = document.createElement("div");
        note.className = "notice";
        note.textContent = d.notice;
        answer.before(note);
        continue;
      }
      if (d.error) {                             // 서버가 보낸 오류
        showError(answer, d.error);
        continue;
      }
      if (d.thinking) {                          // 추론 조각 → 답변 바로 위 추론 상자에
        if (!think) {
          think = createThinkBox(bubble, answer);
          if (!answerText) answer.textContent = "";   // "생각 중..." 지우기
        }
        think.text.textContent += d.thinking;
      }
      if (d.content) {                           // 글 조각 (도구를 부르면 생각, 아니면 답변이 된다)
        if (!answerText && think) think.box.open = false;   // 글이 시작되면 추론 상자를 접는다
        answerText += d.content;
        answer.innerHTML = renderMarkdown(answerText);       // 마크다운 + 수식 렌더링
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
        answer.textContent = "도구 결과를 읽는 중...";
      }
      if (d.tool_result && toolBox) {            // [관찰] 도구 실행 결과
        fillToolBox(toolBox, d.tool_result);
        toolBox = null;
      }
      if (d.check) {                             // 답변 점검
        if (!steps) steps = createSteps(bubble, answer);
        checkItem = renderCheck(steps, checkItem, d.check, answerText);
        if (d.check.status === "revise") {       // 초안은 점검 항목 안에 접어 두고, 고쳐 쓴 답을 새로 받는다
          if (think) { checkItem.appendChild(think.box); think.box.open = false; think = null; }
          answerText = "";
          answer.textContent = "답변을 고쳐 쓰는 중...";
          stepItem = null;
        }
      }
      if (d.done) addMeta(bubble, startedAt, d);   // 마지막 조각
      scrollDown();
    }

    // (4) 답변을 받았으면 기록에 남기고, 못 받았으면 방금 질문을 기록에서 뺀다
    //     진행 과정(생각 · 도구 · 점검)은 서버가 한 질문 안에서만 쓰고, 기록에는 최종 답변 글만 남긴다
    if (answerText) history.push({ role: "assistant", content: answerText });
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


/* =====================================================================
   10. 시작 : 설정 받기 → 스위치 상태 복원 → 도구 막대 · 첫 화면 그리기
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
  reflectBox.checked = CFG.reflect;              // 답변 점검의 처음 값 (config.json 의 agent.reflect)
  forgetOldSettings();
  loadSwitchState();
  renderToolbar();
  renderWelcome("무엇이든 물어보세요. 필요하면 MCP 도구를 씁니다.");
}

init();
