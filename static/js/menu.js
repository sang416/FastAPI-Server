/* =====================================================================
   왼쪽 메뉴 : 햄버거 단추(MENU)로 열고 닫는다
   ---------------------------------------------------------------------
     새 대화     app.js      누르면 바로 새 대화
     옵션        switches.js  아래로 펼쳐 체크박스를 고른다
     모델        models.js    아래로 펼쳐 모델을 고른다
     대화이력     history.js   메뉴 내용이 지워지고 그 자리에 지난 대화 목록이 나온다
     서버정보     thermal.js   아래로 펼쳐 온도 · 팬 속도 · 소비전력 · 메모리 · 켜진 시간을 본다 (다시 누를 때까지 펼친 채로 둔다)
     (그 아래 줄)  room.js      방 온도 · 습도. 메뉴를 열면 늘 보인다
   넓은 화면에서는 대화 옆에 자리를 차지하고, 휴대폰에서는 대화 위에 겹쳐 뜬다.
   열 때 왼쪽에서 서서히 나오는 움직임은 style.css 의 menu-push · menu-slide.
   ===================================================================== */
const menu       = document.getElementById("menu");
const menuBtn    = document.getElementById("menuToggle");
const menuShade  = document.getElementById("menuShade");     // 휴대폰 : 메뉴 옆 어두운 곳. 누르면 닫힌다
const menuMain   = document.getElementById("menuMain");
const optionsBtn = document.getElementById("optionsToggle");
const modelBtn   = document.getElementById("modelToggle");
const phoneSize  = window.matchMedia("(max-width: 760px)");  // style.css 의 메뉴 규칙과 같은 너비

/** 메뉴 항목(aria-controls 로 이어진 칸)을 펼치거나 접는다. */
function setSection(button, open) {
  button.setAttribute("aria-expanded", String(open));
  document.getElementById(button.getAttribute("aria-controls")).hidden = !open;
  document.dispatchEvent(new Event("menuchange"));           // 서버정보 · 방 온도가 보이게 됐는지 thermal.js · room.js 가 다시 본다
}

function setMenuOpen(open) {
  menu.hidden = menuShade.hidden = !open;
  menuBtn.setAttribute("aria-expanded", String(open));
  if (!open) {                                   // 다음에 열면 처음 모습으로 (서버정보는 펼친 채로 둔다)
    setSection(optionsBtn, false);
    setSection(modelBtn, false);
    showHistory(false);                          // history.js
  }
  document.dispatchEvent(new Event("menuchange"));
}

/** 새 대화 · 질문 전송 · 지난 대화 열기 뒤 : 옵션을 접고, 대화를 가리는 휴대폰에서는 메뉴도 닫는다. */
function leaveMenu() {
  setSection(optionsBtn, false);
  if (phoneSize.matches) setMenuOpen(false);
}

menuBtn.addEventListener("click", () => setMenuOpen(menu.hidden));
menuShade.addEventListener("click", () => setMenuOpen(false));
for (const button of menuMain.querySelectorAll("button[aria-controls]")) {
  button.addEventListener("click", () => setSection(button, button.getAttribute("aria-expanded") !== "true"));
}
