/* =====================================================================
   방 온도 · 습도 : 메뉴의 "서버정보" 아래 한 줄
   ---------------------------------------------------------------------
   로그인한 사람 모두에게 보인다 (app.js 의 init 이 연다).
   이 줄이 실제로 보이는 동안에만 10초마다 GET /api/room 을 불러 값을 바꾼다.
   응답 { available, temp, humidity }  — 읽지 못한 값은 null → "--"
   ===================================================================== */
const ROOM_MS = 10000;
const roomBox = document.getElementById("room");

function showRoom({ temp, humidity }) {
  document.getElementById("roomTemp").textContent = temp == null ? "--.-" : temp.toFixed(1);
  document.getElementById("roomHumidity").textContent = humidity == null ? "--" : humidity.toFixed(0);
}

async function watchRoom() {
  while (true) {
    await whenShown(roomBox);                    // thermal.js
    await whenVisible();                         // app.js
    const startedAt = Date.now();
    try {
      const res = await rawFetch("/api/room", { signal: AbortSignal.timeout(8000) });
      if (res.status === 401) return showRoom({});
      if (!res.ok) throw new Error("HTTP " + res.status);
      const data = await res.json();
      if (!data.available) { roomBox.hidden = true; return; }         // .env 에 센서 정보가 없다
      showRoom(data);
    } catch (e) {
      showRoom({});                              // 서버가 다시 뜨는 중 등 → 다음 번에 다시
    }
    await new Promise((resolve) => setTimeout(resolve, Math.max(0, ROOM_MS - (Date.now() - startedAt))));
  }
}
watchRoom();
