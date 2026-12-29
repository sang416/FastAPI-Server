/* =====================================================================
   모델 고르기 : 메뉴의 "모델"
   ---------------------------------------------------------------------
   GET /api/models → { models: [이름], external }  (맨 앞이 기본 모델 = config.json 의 ollama.model)
     external = { models: [{ model, label, company, limit, spent, left }] } : 외부 모델들과 그 회사의 한 달 한도, 이번 달에 쓴 금액, 남은 금액. 소유자가 아니거나 쓸 수 없으면 null 이고, models 에도 없다
   고른 모델은 다음 질문부터 쓴다 (chatRequestBody 가 모델 이름을 함께 보낸다).
   스위치처럼 기억하지 않고, 페이지를 열 때마다 기본 모델로 시작한다.
   ===================================================================== */
const modelList = document.getElementById("modelList");
let chosenModel = "";

function chooseModel(name) {
  chosenModel = name;
  document.getElementById("modelName").textContent = name;    // 메뉴의 "모델" 아래 작은 글씨
}

/** 외부 모델 아래의 안내 : 무엇이 밖으로 나가는지와, 모델마다 이번 달에 쓴 금액 / 남은 금액. */
function externalNote({ models }) {
  const note = document.createElement("p");
  note.className = "model-note";
  const companies = [...new Set(models.map((m) => m.company))].join(" 또는 ");
  note.append(`외부 모델을 고르면 이 대화의 앞 내용과 첨부, 노트까지 그 모델의 회사(${companies})로 보냅니다.`);
  const credits = document.createElement("div");
  credits.className = "model-note";
  credits.append("이번 달 사용 크레딧 / 남은 크레딧", ...models.map(({ label, spent, left }) => {
    const row = document.createElement("span");
    const value = document.createElement("b");
    value.textContent = spent === null ? "확인할 수 없음" : `$${spent.toFixed(2)} / $${left.toFixed(2)}`;
    row.append(label, value);
    return row;
  }), `남은 크레딧은 회사마다 정한 한 달 한도(${[...new Set(models.map((m) => `${m.company} $${m.limit}`))].join(", ")})에서 남은 금액입니다.`);
  return [note, credits];
}

function setModelOptions(names, external = null) {
  if (!names.includes(chosenModel)) chooseModel(names[0]);
  modelList.replaceChildren(...names.map((name) => {
    const label = document.createElement("label");
    const radio = document.createElement("input");
    radio.type = "radio";
    radio.name = "model";
    radio.checked = name === chosenModel;
    radio.addEventListener("change", () => chooseModel(name));
    label.append(radio, external?.models.some((m) => m.model === name) ? `${name} (외부)` : name);
    return label;
  }));
  if (external) modelList.append(...externalNote(external));
}

async function refreshModels() {
  try {
    const res = await fetch("/api/models");
    if (!res.ok) return;
    const { models, external } = await res.json();
    setModelOptions(models, external);
  } catch (e) {
    console.warn("모델 목록을 받지 못했습니다:", e);
  }
}

function loadModels() {
  setModelOptions([CFG.model]);                  // 목록을 받기 전이나 받지 못했을 때는 기본 모델만
  document.getElementById("modelToggle").addEventListener("click", refreshModels);   // 펼칠 때마다 쓴 금액을 새로 받는다
  return refreshModels();
}
