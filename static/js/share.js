/* =====================================================================
   공유된 대화 화면 (static/public/share.html) : 읽기 전용
   ---------------------------------------------------------------------
   로그인하지 않은 사람이 본다. 대화는 서버가 #data 칸에 JSON 으로 넣어 준다 (chatbot/history.py).
     { messages: [{role, text, docs[원래 이름], images(장수)}], math_macros }
   ===================================================================== */
const CFG = JSON.parse(document.getElementById("data").textContent);     // markdown.js 가 CFG.math_macros 를 쓴다
const list = document.getElementById("list");

function addNote(parent, className, text) {
  const note = document.createElement("div");
  note.className = className;
  note.textContent = text;
  parent.append(note);
}

for (const { role, text, docs, images } of CFG.messages) {
  const row = document.createElement("div");
  row.className = "msg " + role;
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  if (role === "user") {
    if (images) addNote(bubble, "lost-images", `이미지 ${images}장 (공유되지 않음)`);
    for (const name of docs) addNote(bubble, "lost-images", "첨부 문서: " + name);
    bubble.append(text);                         // 글자로만 넣는다 (HTML 로 해석하지 않는다)
  } else {
    const answer = document.createElement("div");
    answer.className = "md";
    answer.innerHTML = renderMarkdown(text);
    // 답변 글로 가짜 입력 칸이나 화면을 덮는 모양을 만들지 못하게 한다 (다른 사람이 만든 대화다)
    answer.querySelectorAll("form, button, select, textarea, style, input:not([type=checkbox])").forEach((el) => el.remove());
    bubble.append(answer);
  }
  row.append(bubble);
  list.append(row);
}
if (!CFG.messages.length) addNote(list, "empty", "이 링크의 대화가 없습니다. 공유가 취소되었거나 대화가 삭제되었습니다.");
