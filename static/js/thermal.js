/* =====================================================================
   컴퓨터 온도 · 팬 속도 : 도구 막대 왼쪽의 "Server 정보" 단추
   ---------------------------------------------------------------------
   처음에는 접혀 있다. 단추를 누르면 펼치고, 다시 누를 때까지 계속 보인다.
   펼쳐 있는 동안에만 1초마다 GET /api/thermal 을 불러 값을 바꾼다.
   응답 { available, cpu_max, gpu_max, fan_rpm }  — 아직 모르는 값은 null → "--"
   화면이 안 보이는 동안(다른 탭 · 다른 앱)에도 묻지 않는다.
   ===================================================================== */
const THERMAL_MS = 1000;
const thermalBox = document.getElementById("thermal");
const thermalToggle = document.getElementById("thermalToggle");
const thermalValues = document.getElementById("thermalValues");
let wakeThermal = null;                          // 접혀 있는 동안 기다리는 watchThermal 을 깨우는 함수

function thermalOpen() {
  return thermalToggle.getAttribute("aria-expanded") === "true";
}

thermalToggle.addEventListener("click", () => {
  const open = !thermalOpen();
  thermalToggle.setAttribute("aria-expanded", String(open));
  thermalValues.hidden = !open;
  if (open && wakeThermal) wakeThermal();
});

/** 펼쳐질 때까지 기다린다. */
function whenThermalOpen() {
  if (thermalOpen()) return Promise.resolve();
  return new Promise((resolve) => {
    wakeThermal = () => { wakeThermal = null; resolve(); };
  });
}

function showThermal({ cpu_max, gpu_max, fan_rpm }) {
  const text = (value, digits) => (value == null ? "--" : value.toFixed(digits));
  document.getElementById("cpuMax").textContent = text(cpu_max, 1);
  document.getElementById("gpuMax").textContent = text(gpu_max, 1);
  document.getElementById("fanRpm").textContent = text(fan_rpm, 0);
}

async function watchThermal() {
  while (true) {
    await whenThermalOpen();
    await whenVisible();                         // app.js
    const startedAt = Date.now();
    try {
      // rawFetch : 로그인이 풀려도 로그인 화면으로 보내지 않는다 (가만히 둔 화면의 대화가 사라지지 않게)
      const res = await rawFetch("/api/thermal", { signal: AbortSignal.timeout(5000) });
      if (res.status === 401) return showThermal({});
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
