/* =====================================================================
   답변 말풍선 : 서버가 보내는 이벤트를 하나씩 받아 화면에 그린다
   ---------------------------------------------------------------------
     const view = new AnswerView();
     view.show(event);          // 이벤트마다
     view.text / failed / finished   // 끝난 뒤 결과
   말풍선을 이루는 조각(추론 상자 · 단계 · 도구 상자)을 만드는 함수는 bubbles.js 에 있다.
   ===================================================================== */

/** 답변 칸에 마크다운을 그리는 일을 묶어서 한다.
 *  글 조각이 올 때마다 답변 전체를 다시 그리면, 답변이 길어질수록 한 번 그리는 데 드는 시간이
 *  조각이 오는 간격(약 20ms)보다 길어져 화면이 점점 밀린다 (8,000자 답변에서 실측 21초).
 *  → 조각이 오면 글만 기억해 두고, 다음 그리기는 '지난번 그리는 데 걸린 시간의 2배' 뒤에 한 번만 한다.
 *    그리기가 무거워질수록 자동으로 덜 자주 그리므로 밀리지 않는다.
 *  set(text) : 그릴 글을 바꾼다   flush() : 기다리는 것을 바로 그린다   cancel() : 기다리는 것을 버린다
 *  (답변 칸에 다른 글을 직접 쓰기 전에는 cancel() — 늦게 온 그리기가 덮어쓰지 않게)
 *  links : 본문의 출처 번호를 링크로 만들 { 번호: 주소 } (나중에 채워도 다음에 그릴 때 쓴다) */
function markdownPainter(el, links) {
  let text = "";
  let timer = null;
  let cost = 0;                                  // 지난번 그리는 데 걸린 시간 (ms)
  function paint() {
    timer = null;
    const t0 = performance.now();
    el.innerHTML = renderMarkdown(text, links, Boolean(el.closest("[data-safe]")));  // 마크다운 + 수식 렌더링
    cost = performance.now() - t0;
    scrollDown();
  }
  return {
    set(t) {
      text = t;
      if (!timer) timer = setTimeout(paint, Math.max(16, cost * 2));
    },
    flush() { if (timer) { clearTimeout(timer); paint(); } },
    cancel() { clearTimeout(timer); timer = null; },
  };
}

class AnswerView {
  /** 빈 말풍선을 만든다 : [진행 과정] + [답변] + [시계]. 처음에는 답변 칸에 "생각 중..." */
  constructor() {
    this.bubble = addMessage("assistant", "");
    this.answer = document.createElement("div");
    this.answer.className = "md";                // 마크다운 렌더링 영역
    this.answer.textContent = "생각 중...";
    this.bubble.appendChild(this.answer);
    this.links = {};                            // 웹에서 찾은 페이지 { 출처 번호: 주소 }
    this.painter = markdownPainter(this.answer, this.links);
    this.startedAt = Date.now();
    this.timer = startTimer(this.bubble, this.startedAt);   // 답변 칸 아래의 시계 (경과 + 진행 막대)

    this.text = "";          // 지금 단계에서 받은 글. 도구를 부르면 그 단계의 '생각'으로 옮겨 가고, 아니면 최종 답변
    this.think = null;       // 지금 단계의 추론 상자 { box, text, node }
    this.steps = null;       // 진행 과정 목록 <ol> (첫 도구 호출이나 점검 때 만든다)
    this.stepItem = null;    // 지금 단계의 항목 { step: 서버 단계 번호, li }
    this.stepCount = 0;      // 화면에 보이는 단계 번호 (빈 답 재시도 등으로 서버 번호가 건너뛸 수 있어 따로 센다)
    this.toolBox = null;     // 결과를 기다리는 도구 상자
    this.checkItem = null;   // 점검 항목
    this.failed = false;     // 서버가 오류를 보냈는지
    this.finished = false;   // 마지막 조각(done)까지 받았는지
    this.picture = undefined;   // 그린 그림의 도구 인자 (기록에 남겨 다음 질문 때 서버로 돌려보낸다)
  }

  /** 서버가 보낸 이벤트 하나를 그린다 (이벤트 모양은 agent_main.py 맨 위). */
  show(event) {
    if (event.past_seconds) return this.timer.setPast(event);   // 비슷한 지난 답변들의 걸린 시간 · 글자 수 분포
    if (event.notice) return this.showNotice(event.notice);
    if (event.error) return this.showFailure(event.error);
    if (event.thinking) this.addThinking(event.thinking);
    if (event.content) this.addContent(event.content);
    if (event.replace !== undefined) this.replaceText(event.replace);
    if (event.tool_call) this.startTool(event.tool_call);            // [행동]
    if (event.tool_result) this.finishTool(event.tool_result);       // [관찰]
    if (event.sources) Object.assign(this.links, event.sources);     // 본문의 [3] 을 바로 링크로 만들 주소
    if (event.check) this.showCheck(event.check);
    if (event.drawing) this.showWork("인포그래픽을 그리는 중...");
    if (event.done) this.finish(event);
    scrollDown();
  }

  /** 답변 칸의 내용을 안내 글로 바꾼다 (기다리던 마크다운 그리기는 버린다). */
  setStatus(message) {
    this.painter.cancel();
    this.answer.textContent = message;
  }

  /** 서버가 보낸 안내 (예: 모델이 이미지를 볼 수 없음) → 답변 위에 표시 */
  showNotice(message) {
    const note = document.createElement("div");
    note.className = "notice";
    note.textContent = message;
    this.answer.before(note);
  }

  showFailure(message) {
    this.failed = true;
    this.painter.cancel();
    showError(this.answer, message);
  }

  /** 추론 조각 → 답변 바로 위 추론 상자에 */
  addThinking(piece) {
    if (!this.think) {
      this.think = createThinkBox(this.bubble, this.answer);
      this.think.node = this.think.text.appendChild(document.createTextNode(""));
      if (!this.text) this.setStatus("");        // "생각 중..." 지우기
    }
    this.think.node.appendData(piece);           // 이어 붙이기 (textContent += 는 매번 전체를 다시 만든다)
  }

  /** 글 조각 (도구를 부르면 생각, 아니면 답변이 된다) */
  addContent(piece) {
    if (!this.text && this.think) this.think.box.open = false;   // 글이 시작되면 추론 상자를 접는다
    this.text += piece;
    this.timer.answerChars(this.text.length);                    // 받은 글자 수 → 남은 시간 다시 재기
    this.painter.set(this.text);                                 // 바로 그리지 않고 묶어서 그린다
  }

  /** 서버가 답변을 고쳐 보냈다 → 지금까지의 답변 글을 통째로 바꾼다. */
  replaceText(text) {
    this.text = text;
    this.painter.set(text);
  }

  /** 진행 과정 목록. 처음 필요할 때 만든다. */
  stepList() {
    return this.steps ??= createSteps(this.bubble, this.answer);
  }

  /** 모델이 도구를 요청함. 새 단계면 지금까지 받은 글 · 추론을 그 단계의 '생각'으로 옮긴다. */
  startTool(call) {
    const steps = this.stepList();
    if (!this.stepItem || this.stepItem.step !== call.step) {
      if (this.think) this.think.box.open = false;
      const li = createStepItem(steps, ++this.stepCount, this.text, this.think && this.think.box);
      this.stepItem = { step: call.step, li };
      this.text = "";
      this.timer.answerChars(0);                 // 이 단계의 글은 답변이 아니었다 → 다음 글부터 다시 잰다
      this.think = null;
    }
    this.toolBox = createToolBox(this.stepItem.li, call);
    this.setStatus("도구 결과를 읽는 중...");
  }

  finishTool(result) {
    if (this.toolBox) fillToolBox(this.toolBox, result);  // 답변 뒤에 따로 그린 그림(drawing)은 상자가 없다
    for (const name of result.downloads || []) {          // 내려받기 버튼은 접히는 상자 밖, 답변 아래에
      if (name.endsWith(".png")) this.bubble.querySelector(".picture")?.remove();      // 다시 그렸으면 새 그림만
      this.answer.after(makeDownloadLink(name));
    }
    this.toolBox = null;
  }

  /** 답변 글은 다 나왔지만 할 일이 남았다 (인포그래픽 · 점검) → 답변 아래에 알린다. */
  showWork(text) {
    this.painter.flush();
    this.work?.remove();
    this.work = document.createElement("div");
    this.work.className = "notice";
    this.work.textContent = text;
    this.answer.after(this.work);
  }

  /** 답변 점검. 고칠 점이 있으면 초안은 점검 항목 안에 접어 두고, 고쳐 쓴 답을 새로 받는다. */
  showCheck(check) {
    this.painter.flush();                        // 점검 받는 초안을 끝까지 그려 둔다
    this.checkItem = renderCheck(this.stepList(), this.checkItem, check, this.text);
    if (check.status === "running") {
      this.timer.answerChars(0);                 // 글은 다 나왔지만 끝난 것이 아니다 → 글자 수로 어림하지 않는다
      this.showWork("답이 맞는지 확인하는 중... 틀렸으면 고쳐 씁니다.");
      return;
    }
    this.work?.remove();
    if (check.status !== "revise") return;
    if (this.think) {
      this.checkItem.appendChild(this.think.box);
      this.think.box.open = false;
      this.think = null;
    }
    this.text = "";
    this.timer.answerChars(0);
    this.setStatus("답변을 고쳐 쓰는 중...");
    this.stepItem = null;
  }

  /** 마지막 조각 : 남은 글을 마저 그리고 시계 대신 정보 한 줄을 붙인다. */
  finish(done) {
    this.finished = true;
    this.picture = done.picture;
    this.work?.remove();
    this.painter.flush();
    this.timer.stop();
    addMeta(this.bubble, this.startedAt, done);
  }

  /** 중지 단추를 눌렀다 : 그때까지 나온 글은 두고, 멈췄다고 알린다. */
  showStopped() {
    this.painter.flush();
    if (!this.text) this.setStatus("");          // "생각 중..." 지우기
    const running = this.toolBox?.querySelector("summary");
    if (running) running.textContent = running.textContent.replace("실행 중", "중지됨");
    const note = document.createElement("div");
    note.className = "meta";
    note.textContent = "중지했습니다 · 저장하지 않음";
    this.bubble.appendChild(note);
  }

  /** 요청이 끝난 뒤 (성공 · 오류 · 취소 모두) 기다리던 그리기와 시계를 멈춘다. */
  close() {
    this.work?.remove();
    this.painter.cancel();
    this.timer.stop();
  }
}
