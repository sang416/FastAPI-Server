/* =====================================================================
   방 온도 · 습도와 온습도계의 배터리 잔량 : 메뉴의 "서버정보" 아래 두 줄
   ---------------------------------------------------------------------
   소유자에게만 보인다 (app.js 의 init 이 watchRoom 을 부른다. 서버도 다른 사용자의 요청은 403 으로 막는다).
   메뉴가 열려 이 칸이 실제로 보이는 동안에만 CFG.room_sec 초(config.json 의 room.screen_sec)마다
   GET /api/room 을 불러 값을 바꾼다. 값을 받지 못했을 때는 늦어도 10초 뒤에 다시 묻는다.
   응답 { available, temp, humidity, battery }  — 읽지 못한 값은 null → "--"
   ===================================================================== */
const ROOM_RETRY_MS = 10000;
const roomBox = document.getElementById("room");

function showRoom({ temp, humidity, battery }) {
  document.getElementById("roomTemp").textContent = temp == null ? "--.-" : temp.toFixed(1);
  document.getElementById("roomHumidity").textContent = humidity == null ? "--" : humidity.toFixed(0);
  document.getElementById("roomBattery").textContent = battery == null ? "--" : battery.toFixed(0);
}

async function watchRoom() {
  roomBox.hidden = false;
  const every = CFG.room_sec * 1000;
  while (true) {
    let wait = Math.min(every, ROOM_RETRY_MS);
    await whenShown(roomBox);                    // thermal.js
    await whenVisible();                         // app.js
    try {
      // rawFetch : 로그인이 풀려도 로그인 화면으로 보내지 않는다 (thermal.js 와 같게)
      const res = await rawFetch("/api/room", { signal: AbortSignal.timeout(5000) });
      if (res.status === 401) return showRoom({});
      if (!res.ok) throw new Error("HTTP " + res.status);
      const data = await res.json();
      if (!data.available) { roomBox.hidden = true; return; }         // .env 에 센서 번호가 없다
      showRoom(data);
      if (data.temp != null) wait = every;
    } catch (e) {
      showRoom({});                              // 서버가 다시 뜨는 중 등 → 다음 번에 다시
    }
    await new Promise((resolve) => setTimeout(resolve, wait));
  }
}
