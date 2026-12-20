/* =====================================================================
   컴퓨터 온도 · 팬 속도 : 1초마다 GET /api/thermal 을 불러 도구 막대 왼쪽에 보여 준다
   ---------------------------------------------------------------------
   응답 { available, cpu_max, gpu_max, fan_rpm }  — 아직 모르는 값은 null → "--"
   화면이 안 보이는 동안(다른 탭 · 다른 앱)에는 묻지 않는다.
   ===================================================================== */
const THERMAL_MS = 1000;
const thermalBox = document.getElementById("thermal");

function showThermal({ cpu_max, gpu_max, fan_rpm }) {
  const text = (value, digits) => (value == null ? "--" : value.toFixed(digits));
  document.getElementById("cpuMax").textContent = text(cpu_max, 1);
  document.getElementById("gpuMax").textContent = text(gpu_max, 1);
  document.getElementById("fanRpm").textContent = text(fan_rpm, 0);
}

async function watchThermal() {
  while (true) {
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
