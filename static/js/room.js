/* =====================================================================
   방 온도 · 습도 · 조도 : 메뉴의 "서버정보" 아래 두 줄  /  접근 경보 : '로그아웃' 아래의 빨간 상자
   ---------------------------------------------------------------------
   온도 · 습도 · 조도   로그인한 사람 모두에게 보인다 (app.js 의 init 이 watchRoom 을 부른다).
                       config.json 의 room.show 가 false 면 CFG.room_sec 가 null 이라 부르지 않고, 칸은 숨은 채로 있다.
                       이 칸이 실제로 보이는 동안에만 CFG.room_sec 초(config.json 의 room.screen_sec)마다
                       GET /api/room 을 불러 값을 바꾼다. 읽지 못했을 때는 10초 안에 다시 묻는다.
                       응답 { available, temp, humidity, lux }  — 읽지 못한 값은 null → "--"
   접근 경보           소유자에게만 (app.js 의 init 이 watchAlert 를 부른다. 서버도 다른 사용자의 요청은 403 으로 막는다).
                       메뉴를 닫아도 이 화면을 보는 동안에는 2초마다 GET /api/room/alert 를 부른다.
                       응답 { available, at, ago }  — 마지막으로 움직임을 감지한 시각(초)과 그때부터 지난 시간(초).
                       at 이 바뀌면 경보를 띄운다. 화면을 안 보는 동안의 일은 띄우지 않는다 (서버의 logs/alert.log 에는 남는다)
   ===================================================================== */
const ROOM_RETRY_MS = 10000;
const ALERT_MS = 2000;
const ALERT_SHOW_MS = 10000;     // 경보를 띄워 두는 시간
const roomBox = document.getElementById("room");
const alertBox = document.getElementById("roomAlert");
let alertTimer = null;

function showRoom({ temp, humidity, lux }) {
  document.getElementById("roomTemp").textContent = temp == null ? "--.-" : temp.toFixed(1);
  document.getElementById("roomHumidity").textContent = humidity == null ? "--" : humidity.toFixed(0);
  document.getElementById("roomLux").textContent = lux == null ? "--" : lux.toFixed(0);
  return temp != null || humidity != null || lux != null;
}

/** 정한 간격으로 url 을 불러 show 에 넘긴다. show 가 false 를 돌려주면 ROOM_RETRY_MS 안에 다시 부른다.
    로그인이 풀렸거나 센서 정보가 없으면 그만둔다. */
async function pollRoom(url, every, ready, show) {
  while (true) {
    await ready();
    await whenVisible();                         // app.js
    const startedAt = Date.now();
    let ok;
    try {
      const res = await rawFetch(url, { signal: AbortSignal.timeout(8000) });
      if (res.status === 401) return show({});
      if (!res.ok) throw new Error("HTTP " + res.status);
      const data = await res.json();
      if (!data.available) { roomBox.hidden = true; return; }         // .env 에 센서 정보가 없다 · room.show 를 껐다
      ok = show(data);
    } catch (e) {
      ok = show({});                             // 서버가 다시 뜨는 중 등 → 다음 번에 다시
    }
    const wait = ok === false ? Math.min(every, ROOM_RETRY_MS) : every;
    await new Promise((resolve) => setTimeout(resolve, Math.max(0, wait - (Date.now() - startedAt))));
  }
}

function showAlert(at) {
  const time = new Date(at * 1000).toTimeString().slice(0, 8);     // 23:05:07
  alertBox.textContent = `${time}  접근 경보!`;
  alertBox.hidden = false;
  clearTimeout(alertTimer);
  alertTimer = setTimeout(() => { alertBox.hidden = true; }, ALERT_SHOW_MS);
}
alertBox.addEventListener("click", () => { alertBox.hidden = true; });

function watchAlert() {
  let last;                                      // 처음 받은 시각은 지난 일이므로 기억만 한다
  pollRoom("/api/room/alert", ALERT_MS, async () => {}, ({ at, ago }) => {
    if (at === undefined) return;                // 못 읽었다
    if (last !== undefined && at !== null && at !== last && ago * 1000 < ALERT_SHOW_MS) showAlert(at);
    last = at;
  });
}

function watchRoom() {
  roomBox.hidden = false;
  pollRoom("/api/room", CFG.room_sec * 1000, () => whenShown(roomBox), showRoom);      // whenShown : thermal.js
}
