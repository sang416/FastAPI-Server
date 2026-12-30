/* =====================================================================
   스위치 · 옵션 명령어 · 첫 화면
   ---------------------------------------------------------------------
   CFG.switches 의 스위치마다 메뉴 › 옵션에 체크박스를 하나씩 만든다.
   available=false (서버 연결 실패 · DB 없음) 면 끈 채로 막아 둔다.
   ===================================================================== */

/** 메뉴 › 옵션의 체크박스 하나. 처음 값은 mcp_servers.json 의 default (쓸 수 없는 스위치는 끔). */
function makeSwitch(sw) {
  switchOn[sw.id] = sw.available && sw.default;
  const label = document.createElement("label");
  label.title = !sw.available ? "서버에 연결되지 않아 쓸 수 없습니다" : sw.title + (sw.command ? ` (/${sw.command} · /${sw.command} off)` : "");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = switchOn[sw.id];
  box.disabled = !sw.available;
  box.addEventListener("change", () => { switchOn[sw.id] = box.checked; });
  if (sw.command) optionCommands.set(sw.command, { label: sw.label, box });
  label.append(box, " " + sw.label);
  return label;
}

function renderSwitches() {
  toolbarSwitches.replaceChildren(...CFG.switches.map(makeSwitch));
}

/* 옵션 명령어 : 채팅창에 '/web' 을 쓰면 켜고 '/web off' 를 쓰면 끈다. 메뉴 › 옵션의 체크박스를 대신 눌러 주는 것이다.
   스위치의 명령어는 mcp_servers.json 의 switch.command 이고, 아래 셋은 스위치가 아닌 옵션이다. */
const optionCommands = new Map([
  ["check", { label: "답변 점검", box: reflectBox }],
  ["view", { label: "추론 과정 보기", box: thinkBox }],
  ["voice", { label: "음성 출력", box: document.getElementById("readAloud") }],
]);
const ASK_COMMANDS = ["bible", "info"];      // '/bible 질문' 은 그 질문에만 쓴다 (서버의 chatbot/agent.py 가 알아듣는다)

/** 전송한 글이 옵션 명령어면 여기서 처리하고 true. 모델에게 보내지 않고 대화 기록에도 남기지 않는다. */
function handleOption(text) {
  const [, name, rest] = text.match(/^\/([a-z]+)(?:\s+([\s\S]*))?$/i) || [];
  const command = name?.toLowerCase();
  const option = optionCommands.get(command);
  if (!option) return false;
  const arg = (rest || "").trim().toLowerCase();
  const known = ["", "on", "off"].includes(arg);
  if (!known && ASK_COMMANDS.includes(command)) return false;

  addMessage("user", text);
  if (!known) {                                                // 쓴 글은 입력창에 남겨 고쳐 보낼 수 있게 한다
    addMessage("assistant", `/${command} 은 ${option.label} 켜기, /${command} off 는 끄기입니다. 질문은 따로 보내 주세요.`);
    return true;
  }
  input.value = "";
  const { box, label } = option;
  if (box.disabled || (command === "voice" && !CFG.voice)) {
    addMessage("assistant", `${label}: 지금은 쓸 수 없습니다.`);
    return true;
  }
  box.checked = arg !== "off";
  box.dispatchEvent(new Event("change"));                      // 메뉴에서 누른 것과 같게 (상태 저장)
  if (command === "voice" && !box.checked) stopVoice();        // 읽고 있던 답변도 멈춘다
  addMessage("assistant", box.checked ? `${label}: 켜짐 (끄려면 /${command} off)` : `${label}: 꺼짐 (켜려면 /${command})`);
  return true;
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
