/* =====================================================================
   스위치 · 첫 화면
   ---------------------------------------------------------------------
   CFG.switches 의 스위치마다 메뉴 › 옵션에 체크박스를 하나씩 만든다.
   available=false (서버 연결 실패 · DB 없음) 면 끈 채로 막아 둔다.
   ===================================================================== */

/** 메뉴 › 옵션의 체크박스 하나. 처음 값은 mcp_servers.json 의 default (쓸 수 없는 스위치는 끔). */
function makeSwitch(sw) {
  switchOn[sw.id] = sw.available && sw.default;
  const label = document.createElement("label");
  label.title = sw.available ? sw.title : "서버에 연결되지 않아 쓸 수 없습니다";
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = switchOn[sw.id];
  box.disabled = !sw.available;
  box.addEventListener("change", () => { switchOn[sw.id] = box.checked; });
  label.append(box, " " + sw.label);
  return label;
}

function renderSwitches() {
  toolbarSwitches.replaceChildren(...CFG.switches.map(makeSwitch));
}

/** 첫 화면 : 안내 문구.  message 는 첫 줄 문구. */
function renderWelcome(message) {
  const empty = document.createElement("div");
  empty.className = "empty";
  empty.id = "empty";
  const lines = [
    message,
    "+ 버튼으로 이미지와 문서를 첨부하세요.",
    "왼쪽 메뉴의 옵션에서 더 많은 기능을 선택할 수 있습니다.",
  ];
  for (const line of lines) {
    const row = document.createElement("div");   // 줄마다 따로 묶어야 text-wrap: balance 가 줄 단위로 먹는다
    row.textContent = line;
    empty.appendChild(row);
  }
  const legal = document.createElement("p");
  legal.className = "legal";
  legal.innerHTML = '<a href="/privacy" target="_blank">개인정보처리방침</a> · <a href="/terms" target="_blank">서비스 약관</a>';
  empty.appendChild(legal);
  list.innerHTML = "";
  list.appendChild(empty);
}
