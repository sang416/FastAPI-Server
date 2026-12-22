/* =====================================================================
   모델 고르기 : 메뉴의 "모델"
   ---------------------------------------------------------------------
   GET /api/models → { models: [이름] }  (맨 앞이 기본 모델 = config.json 의 ollama.model)
   고른 모델은 다음 질문부터 쓴다 (chatRequestBody 가 모델 이름을 함께 보낸다).
   스위치처럼 기억하지 않고, 페이지를 열 때마다 기본 모델로 시작한다.
   ===================================================================== */
const modelList = document.getElementById("modelList");
let chosenModel = "";

function chooseModel(name) {
  chosenModel = name;
  document.getElementById("modelName").textContent = name;    // 메뉴의 "모델" 아래 작은 글씨
}

function setModelOptions(names) {
  if (!names.includes(chosenModel)) chooseModel(names[0]);
  modelList.replaceChildren(...names.map((name) => {
    const label = document.createElement("label");
    const radio = document.createElement("input");
    radio.type = "radio";
    radio.name = "model";
    radio.checked = name === chosenModel;
    radio.addEventListener("change", () => chooseModel(name));
    label.append(radio, name);
    return label;
  }));
}

async function loadModels() {
  setModelOptions([CFG.model]);                  // 목록을 받기 전이나 받지 못했을 때는 기본 모델만
  try {
    const res = await fetch("/api/models");
    if (res.ok) setModelOptions((await res.json()).models);
  } catch (e) {
    console.warn("모델 목록을 받지 못했습니다:", e);
  }
}
