/* =====================================================================
   말풍선 · 추론 상자 · 진행 과정(ReAct 단계 · 도구 상자 · 점검)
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
  if (role === "user" && text) row.appendChild(makeCopyButton(text));   // 내가 쓴 글은 다시 복사해 쓸 수 있게
  list.appendChild(row);
  scrollDown();
  return bubble;
}

/** 글을 클립보드에 넣는다. 성공하면 true.
 *  navigator.clipboard 는 https · localhost 에서만 있고 일부 앱 속 브라우저는 막는다 → 옛 방식(execCommand)으로 한 번 더. */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (e) {
    const area = document.createElement("textarea");
    area.value = text;
    area.readOnly = true;                        // 휴대폰 자판이 올라오지 않게
    area.style.cssText = "position:fixed;opacity:0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  }
}

/** 말풍선 아래의 '복사' 버튼. 누르면 text 를 복사하고 잠깐 결과를 보여 준다. */
function makeCopyButton(text) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "copy";
  button.textContent = "⧉ 복사";
  let timer = null;
  button.addEventListener("click", async () => {
    button.textContent = (await copyText(text)) ? "✓ 복사됨" : "복사 실패";
    clearTimeout(timer);
    timer = setTimeout(() => { button.textContent = "⧉ 복사"; }, 1500);
  });
  return button;
}

/** 챗봇이 만든 파일의 '내려받기' 버튼. name = 서버 저장 이름 (앞의 시각은 버튼 글에서 뺀다). 그림이면 위에 미리 보여 준다. */
function makeDownloadLink(name) {
  const link = document.createElement("a");
  link.className = "download";
  link.href = "/api/files/" + encodeURIComponent(name);
  link.download = name;
  link.textContent = "⬇ " + name.replace(/^\d{8}-\d{6}_/, "") + " 내려받기";
  if (!/\.(png|jpg)$/.test(name)) return link;
  const box = document.createElement("div");
  box.className = "picture";
  const image = document.createElement("img");
  image.src = link.href;
  image.alt = name.endsWith(".jpg") ? "AI가 그린 그림" : "인포그래픽";
  image.addEventListener("click", () => box.classList.toggle("large"));      // 누르면 크게 · 작게
  box.append(image, link);
  return box;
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
    t.innerHTML = renderMarkdown(thought.trim(), {}, Boolean(ol.closest("[data-safe]")));
    li.appendChild(t);
  }
  ol.appendChild(li);
  return li;
}

/** 점검 항목을 만들거나 고친다.  check : {status, issues, why},  draft : 고치기 전 답변 (revise 일 때만) */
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
  head.textContent = check.why ? `자동 점검 (${check.why})` : "점검";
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

/** 초 → "분:초:100분의 1초" (예: 72.5 → "01:12:50") */
function clockText(seconds) {
  const cs = Math.floor(seconds * 100);
  const two = (n) => String(n).padStart(2, "0");
  return two(Math.floor(cs / 6000)) + ":" + two(Math.floor(cs / 100) % 60) + ":" + two(cs % 100);
}

/** 답변을 기다리는 동안 답변 칸 아래에서 흐르는 시계 : "경과 00:03:27 [■■■■□□]".
 *  막대 = 경과 ÷ 예상 (예상은 eta.js 의 EtaEstimator 가 시간 · 받은 글자에 따라 고쳐 잡는다).
 *  예상이 늘어도 막대는 줄지 않고, 경과가 따라잡을 때까지 그 자리에서 기다린다.
 *  참고할 지난 기록이 없으면 막대에 흐르는 무늬만 보인다. 예상 값은 막대에 마우스를 올리면 보인다.
 *  답변이 끝나면 stop() 으로 지우고, 그 자리에 addMeta 의 정보 한 줄이 들어간다. */
function startTimer(bubble, startedAt) {
  const el = document.createElement("div");
  el.className = "meta timer";
  const clock = document.createElement("span");
  const bar = document.createElement("span");
  bar.className = "eta-bar unknown";
  bar.setAttribute("role", "progressbar");
  bar.setAttribute("aria-label", "예상 시간 대비 경과");
  const fill = document.createElement("span");
  bar.appendChild(fill);
  el.append(clock, bar);
  bubble.appendChild(el);

  const eta = new EtaEstimator();
  let left = null;                               // 화면에 쓰는 '남은 시간' (갑자기 튀지 않게 천천히 따라간다)
  let filled = 0;                                // 지금 막대 길이 (0~1, 줄지 않는다)
  let last = 0;
  let frame = 0;
  function tick(now) {                           // 화면을 그릴 때마다 (다른 탭을 보는 동안은 저절로 쉰다)
    const elapsed = (Date.now() - startedAt) / 1000;
    clock.textContent = "경과 " + clockText(elapsed);
    const total = eta.total(elapsed);
    if (total !== null) {
      const dt = Math.min(1, ((now || 0) - last) / 1000);
      const goal = Math.max(0, total - elapsed);
      left = left === null ? goal : left + (goal - left) * Math.min(1, dt / 0.8);
      const shown = elapsed + left;
      filled = Math.max(filled, Math.min(0.98, elapsed / Math.max(shown, 0.1)));   // 끝나기 전에는 꽉 채우지 않는다
      fill.style.width = (filled * 100).toFixed(1) + "%";
      bar.classList.remove("unknown");
      bar.setAttribute("aria-valuenow", Math.round(filled * 100));
      bar.title = "예상 약 " + clockText(shown) + " · " + eta.basis();
    }
    last = now || 0;
    frame = requestAnimationFrame(tick);
  }
  tick();
  return {
    setPast(event) { eta.setPast(event); },
    answerChars(n) { eta.answerChars(n, (Date.now() - startedAt) / 1000); },
    stop() { cancelAnimationFrame(frame); el.remove(); },
  };
}

/** 요소에 빨간 오류 문구를 표시한다. */
function showError(el, message) {
  el.textContent = message;
  el.className = "error";
}
