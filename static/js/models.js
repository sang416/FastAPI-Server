/* =====================================================================
   모델 고르기 : 도구 막대 오른쪽의 드롭다운
   ---------------------------------------------------------------------
   GET /api/models → { models: [이름] }  (맨 앞이 기본 모델 = config.json 의 ollama.model)
   고른 모델은 다음 질문부터 쓴다 (chatRequestBody 가 모델 이름을 함께 보낸다).
   스위치처럼 기억하지 않고, 페이지를 열 때마다 기본 모델로 시작한다.
   ===================================================================== */
const modelSelect = document.getElementById("modelSelect");

function setModelOptions(names) {
  const chosen = modelSelect.value;
  modelSelect.replaceChildren(...names.map((name) => new Option(name, name)));
  if (names.includes(chosen)) modelSelect.value = chosen;
}

/** 헤더의 모델 배지를 고른 모델에 맞춘다. */
function showModelName() {
  document.getElementById("modelName").textContent = modelSelect.value;
  modelSelect.title = "대화할 모델: " + modelSelect.value;
}

async function loadModels() {
  setModelOptions([CFG.model]);                  // 목록을 받기 전이나 받지 못했을 때는 기본 모델만
  showModelName();
  try {
    const res = await fetch("/api/models");
    if (res.ok) setModelOptions((await res.json()).models);
  } catch (e) {
    console.warn("모델 목록을 받지 못했습니다:", e);
  }
}
modelSelect.addEventListener("change", showModelName);
