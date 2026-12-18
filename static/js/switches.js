/* =====================================================================
   스위치 · 첫 화면
   ---------------------------------------------------------------------
   CFG.switches 의 각 스위치를
     placement "toolbar" → 도구 막대의 체크박스 (+ 슬라이더)
     placement "welcome" → 첫 화면 카드의 체크박스 + 도구 막대 오른쪽의 켜짐/끔 배지
   로 그린다.  available=false (서버 연결 실패 · DB 없음) 면 끈 채로 막아 둔다.
   ===================================================================== */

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
  const legal = document.createElement("p");
  legal.className = "legal";
  legal.innerHTML = '<a href="/privacy" target="_blank">개인정보처리방침</a> · <a href="/terms" target="_blank">서비스 약관</a>';
  empty.appendChild(legal);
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
