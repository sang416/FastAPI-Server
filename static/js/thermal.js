/* =====================================================================
   컴퓨터 온도 · 팬 속도 · 소비전력 · 메모리 · 켜진 시간 : 메뉴의 "서버정보"
   ---------------------------------------------------------------------
   소유자에게만 보인다 (app.js 의 init 이 연다. 서버도 다른 사용자의 요청은 403 으로 막는다).
   처음에는 접혀 있다. 누르면 펼치고, 다시 누를 때까지 펼친 채로 둔다 (펼치고 접는 것은 menu.js).
   메뉴가 열려 있고 이 칸이 펼쳐져 실제로 보이는 동안에만 1초마다 GET /api/thermal 을 불러 값을 바꾼다.
   응답 { available, cpu_max, gpu_max, fan_rpm, power_w, mem_used_gb, mem_total_gb, uptime_days }  — 아직 모르는 값은 null → "--"
   화면이 안 보이는 동안(다른 탭 · 다른 앱)에도 묻지 않는다.
   ===================================================================== */
const THERMAL_MS = 1000;
const thermalBox = document.getElementById("thermal");
const thermalValues = document.getElementById("thermalValues");

/** element 가 화면에 보일 때까지 기다린다 (메뉴가 닫혔거나 접혔거나 대화이력을 보는 중이면 안 보인다). room.js 도 쓴다. */
function whenShown(element) {
  return new Promise((resolve) => {
    const check = () => {
      if (!element.getClientRects().length) return;
      document.removeEventListener("menuchange", check);
      resolve();
    };
    document.addEventListener("menuchange", check);
    check();
  });
}

function showThermal({ cpu_max, gpu_max, fan_rpm, power_w, mem_used_gb, mem_total_gb, uptime_days }) {
  const text = (value, digits) => (value == null ? "--" : value.toFixed(digits));
  document.getElementById("cpuMax").textContent = text(cpu_max, 1);
  document.getElementById("gpuMax").textContent = text(gpu_max, 1);
  document.getElementById("fanRpm").textContent = text(fan_rpm, 0);
  document.getElementById("powerW").textContent = text(power_w, 1);
  document.getElementById("memUsed").textContent = text(mem_used_gb, 1);
  document.getElementById("memTotal").textContent = text(mem_total_gb, 0);
  document.getElementById("uptimeDays").textContent = text(uptime_days, 1);
}

async function watchThermal() {
  while (true) {
    await whenShown(thermalValues);
    await whenVisible();                         // app.js
    const startedAt = Date.now();
    try {
      // rawFetch : 로그인이 풀려도 로그인 화면으로 보내지 않는다 (가만히 둔 화면의 대화가 사라지지 않게)
      const res = await rawFetch("/api/thermal", { signal: AbortSignal.timeout(5000) });
      if (res.status === 401) return showThermal({});
      if (res.status === 403) { thermalBox.hidden = true; return; }   // 소유자가 아니다
      if (!res.ok) throw new Error("HTTP " + res.status);
      const data = await res.json();
      if (!data.available) { thermalBox.hidden = true; return; }      // macmon 이 없는 컴퓨터
      showThermal(data);
    } catch (e) {
      showThermal({});                           // 서버가 다시 뜨는 중 등 → 다음 번에 다시
    }
    await new Promise((resolve) => setTimeout(resolve, Math.max(0, THERMAL_MS - (Date.now() - startedAt))));
  }
}
watchThermal();
