/* =====================================================================
   DOM 요소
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
const toolbarSwitches = document.getElementById("toolbarSwitches");  // 메뉴 › 옵션의 스위치들 (답변 점검 위)
const badges    = document.getElementById("badges");            // 메뉴 › 옵션 : 켜짐/끔 배지


/* =====================================================================
   상태
   ===================================================================== */
let CFG = null;            // /api/config 응답 (app.js 의 init 이 채운다)

// 로그인이 풀렸으면(서버가 401) 로그인 화면으로 보낸다 — 모든 fetch 에 적용
const rawFetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const res = await rawFetch(...args);
  if (res.status === 401) location.href = "/login";
  return res;
};

let chatHistory = [];      // 대화 기록 [{role, content, images?}] — 요청마다 통째로 서버에 보낸다
let controller = null;     // 진행 중인 fetch 를 취소하기 위한 AbortController

let pendingImages = [];    // 다음 전송에 함께 보낼 이미지 (base64, 접두어 없음)
let pendingDocs = [];      // 다음 전송에 함께 보낼 문서 [{name: 서버 저장 이름, original, loading}]
let uploading = 0;         // 업로드 진행 중인 문서 수 (끝나기 전에는 전송을 막는다)

/** 대화 id 만들기. crypto.randomUUID 는 https 나 localhost 에서만 있으므로 대신할 방법도 둔다. */
function newSessionId() {
  if (window.crypto?.randomUUID) return crypto.randomUUID();
  return Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
}
let sessionId = newSessionId();   // 이 대화의 id — DB 에 이 id 로 묶여 저장된다
const switchOn = {};              // 서버 이름 → 스위치 켜짐 여부
const sliderVal = {};             // 서버 이름 → 슬라이더 값
