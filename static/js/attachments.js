/* =====================================================================
   첨부 : 이미지(base64 로 바로 전송) · 문서(서버에 업로드 후 이름만 전송)
   ===================================================================== */

/** 확장자 → MIME. 파일 선택 창의 accept 에 둘 다 적어야 휴대폰에서도 문서가 보인다. */
const DOC_MIME = {
  ".pdf":  "application/pdf",
  ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  ".txt":  "text/plain",
  ".json": "application/json",
  ".md":   "text/markdown",
};

/** 파일 선택 창에서 고를 수 있는 형식 : 이미지 + config 의 doc_ext (확장자 · MIME). */
function fileAccept() {
  const mimes = CFG.doc_ext.map((e) => DOC_MIME[e]).filter(Boolean);
  return ["image/*", ...CFG.doc_ext, ...mimes].join(",");
}

/** 이미지 파일을 읽어 (긴 변 최대 2560px 로 줄인 뒤) JPEG base64 문자열로 돌려준다.
 *  휴대폰 사진은 수 MB 라서 그대로 보내면 느리다. 1280px 로 줄이면 세로로 긴 캡처는
 *  폭이 200px 도 안 남아 작은 글자를 틀리게 읽는다 (실측 : 20개 중 8~12개만 맞음, 2560px 는 모두 맞음).
 *  Ollama 는 'data:image/jpeg;base64,' 접두어 없는 순수 base64 를 받는다. */
function fileToBase64(file, maxSide = 2560) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      const scale = Math.min(1, maxSide / Math.max(img.width, img.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(img.width * scale);
      canvas.height = Math.round(img.height * scale);
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#fff";                        // 투명 PNG 배경을 흰색으로
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      URL.revokeObjectURL(url);
      resolve(canvas.toDataURL("image/jpeg", 0.9).split(",")[1]);
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("이미지를 읽을 수 없습니다: " + file.name)); };
    img.src = url;
  });
}

/** 확장자로 첨부 문서인지 판단한다 (config 의 doc_ext). */
function isDoc(file) {
  const lower = file.name.toLowerCase();
  return CFG.doc_ext.some((e) => lower.endsWith(e));
}

/** 문서 파일을 서버(/api/upload)에 올리고 {name, original, size} 를 돌려받는다. */
async function uploadDoc(file) {
  const fd = new FormData();
  fd.append("file", file);
  const res = await fetch("/api/upload", { method: "POST", body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(file.name + ": " + (data.detail || "업로드 실패 " + res.status));
  return data;
}

/** 파일 이름 칩(확장자 + 이름) 요소를 만든다. */
function makeChip(filename) {
  const chip = document.createElement("div");
  chip.className = "chip";
  chip.title = filename;
  const ext = document.createElement("span");
  ext.className = "ext";
  ext.textContent = filename.split(".").pop();
  const name = document.createElement("span");
  name.className = "name";
  name.textContent = filename;
  chip.append(ext, name);
  return chip;
}

/** 미리보기 모서리의 첨부 취소(×) 버튼을 만든다. */
function makeRemoveButton(onRemove) {
  const del = document.createElement("button");
  del.type = "button";
  del.textContent = "×";
  del.title = "첨부 취소";
  del.onclick = onRemove;
  return del;
}

/** 첨부 대기 중인 문서(pendingDocs) 칩과 이미지(pendingImages) 썸네일을 입력창 위에 다시 그린다. */
function renderPreviews() {
  previews.innerHTML = "";
  pendingDocs.forEach((d, i) => {
    const chip = makeChip(d.original);
    if (d.loading) {                             // 업로드 중에는 취소 버튼 없이 흐리게
      chip.classList.add("loading");
      chip.querySelector(".name").textContent = d.original + " (업로드 중…)";
    } else {
      chip.appendChild(makeRemoveButton(() => { pendingDocs.splice(i, 1); renderPreviews(); }));
    }
    previews.appendChild(chip);
  });
  pendingImages.forEach((b64, i) => {
    const wrap = document.createElement("div");
    wrap.className = "thumb";
    const img = document.createElement("img");
    img.src = "data:image/jpeg;base64," + b64;
    wrap.append(img, makeRemoveButton(() => { pendingImages.splice(i, 1); renderPreviews(); }));
    previews.appendChild(wrap);
  });
}

/** 고른 파일들을 처리한다 : 이미지 → pendingImages, 문서 → 업로드 후 pendingDocs. */
async function addFiles(files) {
  const jobs = files.map(async (file) => {
    try {
      if (file.type.startsWith("image/")) {
        uploading++;                             // 다 읽기 전에 전송하면 이미지가 빠지고 다음 질문에 붙는다
        try {
          pendingImages.push(await fileToBase64(file));
        } finally {
          uploading--;
        }
      } else if (isDoc(file)) {
        const slot = { name: "", original: file.name, loading: true };   // 업로드 중 자리부터 표시
        pendingDocs.push(slot);
        uploading++;
        renderPreviews();
        try {
          Object.assign(slot, await uploadDoc(file), { loading: false });
        } catch (e) {
          pendingDocs = pendingDocs.filter((d) => d !== slot);           // 실패하면 자리 제거
          throw e;
        } finally {
          uploading--;
        }
      } else {
        throw new Error(file.name + ": 지원하지 않는 형식입니다 (이미지, " + CFG.doc_ext.join(", ") + ")");
      }
    } catch (e) {
      alert(e.message);
    }
    renderPreviews();
  });
  await Promise.all(jobs);
}
