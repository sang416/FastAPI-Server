/* =====================================================================
   음성으로 묻고 듣기 (전송 버튼 왼쪽의 마이크)
   ---------------------------------------------------------------------
   누르면 마이크를 준비해 녹음 → 다시 누르면 받아써서 바로 묻고, 답변이 나오는 대로 문장마다 소리로 바꿔 읽는다.
   읽는 동안 누르면 읽기를 멈춘다 (글 답변은 계속 나온다).
   글로 물은 답변은 메뉴 › 옵션의 '음성 출력'을 켰을 때만 읽는다.
   서버 쪽은 chatbot/voice.py. 마이크는 https 나 localhost 에서만 쓸 수 있다 (브라우저의 규칙).
   ===================================================================== */
const micBtn = document.getElementById("mic");
const LISTEN_RATE = 16000;         // 받아쓰기 모델이 듣는 소리
const READ_AHEAD = 12;             // 이만큼(초) 미리 만들어 뒀으면 쉰다 (중간에 멈추면 버리게 되므로)
const MIC_WAIT = 1500;             // 마이크에서 소리가 들어오기를 기다리는 최대 시간 (ms)
const MIC_SETTLE = 250;            // 소리가 들어온 뒤 안정될 때까지 (ms)
const PAUSE = 0.18;                // 문장 사이의 쉼 (초)
const MAX_VOLUME = 3;              // 가장 크게 읽는 배수 (화면의 막대 · config.py 와 같게)
const CLEAN = 0.7;                 // 이보다 큰 소리는 눌러서, 키워도 찌그러지지 않게 한다 (1 = 낼 수 있는 가장 큰 소리)
const PLACEHOLDER = input.placeholder;

let askedByVoice = false;          // 다음 전송이 음성으로 물은 것인지 (app.js 의 submit 이 읽는다)
let recording = null;              // 녹음 중이면 { stop(), cancel() }
let reader = null;                 // 답변을 읽는 중이면 AnswerReader
let audio = null;                  // AudioContext 하나를 계속 쓴다
let volume = null;                 // 읽는 소리의 크기를 바꾸는 GainNode

/** 마이크 단추의 모양 : idle | preparing(마이크를 켜는 중) | recording | hearing(받아쓰는 중) | speaking(답변을 읽는 중) */
function setMic(state) {
  const text = { idle: "음성으로 묻기", preparing: "마이크 준비 중", recording: "말하기 끝내기", hearing: "받아쓰는 중", speaking: "읽기 멈추기" }[state];
  micBtn.dataset.state = state;
  micBtn.disabled = state === "hearing" || state === "preparing";
  micBtn.title = text;
  micBtn.setAttribute("aria-label", text);
  input.placeholder = { preparing: "마이크 준비 중...", recording: "지금 말하세요", hearing: "받아쓰는 중..." }[state] || PLACEHOLDER;
}
setMic("idle");

/** 소리를 낼 준비.  아이폰은 단추를 누른 바로 그때 깨워 둬야 나중에 소리가 난다. */
function wakeAudio(kind) {
  if (navigator.audioSession) navigator.audioSession.type = kind;      // 아이폰 : playback 이면 무음 스위치가 켜져 있어도 들린다
  if (!audio) {
    audio = new AudioContext();
    volume = louder(audio);
  }
  if (audio.state !== "running") audio.resume().catch(() => {});
  return audio;
}


/* ----- 음성 출력 · 읽는 속도 · 볼륨 (메뉴 › 옵션) ----- */
const readAloudBox = document.getElementById("readAloud");
const speedBox = document.getElementById("speed");
const volumeBox = document.getElementById("volume");
const SAVED_AS = { speed: "voiceSpeed", volume: "voiceVolume" };                 // 막대의 id → 브라우저에 기억하는 이름

/** 처음 값은 config.json 의 voice.speed · voice.volume.  막대로 바꾸면 이 브라우저가 기억한다. */
function showVoiceOptions() {
  if (!CFG.voice) return;
  document.getElementById("readAloudRow").hidden = false;
  readAloudBox.checked = localStorage.getItem("readAloud") === "on";
  for (const box of [speedBox, volumeBox]) {
    document.getElementById(box.id + "Row").hidden = false;
    box.value = localStorage.getItem(SAVED_AS[box.id]) || CFG.voice[box.id];
    showValue(box);
  }
}
readAloudBox.addEventListener("change", () => localStorage.setItem("readAloud", readAloudBox.checked ? "on" : "off"));
function showValue(box) {
  document.getElementById(box.id + "Text").textContent = Number(box.value).toFixed(2) + "배";
}
for (const box of [speedBox, volumeBox]) {
  box.addEventListener("input", () => {
    localStorage.setItem(SAVED_AS[box.id], box.value);
    showValue(box);
  });
}
volumeBox.addEventListener("input", () => {                                      // 읽는 중이면 바로 바뀐다
  if (audio) volume.gain.setTargetAtTime(volumeBox.value / MAX_VOLUME, audio.currentTime, 0.03);
});

/** 소리를 키우는 길을 만든다 : 돌려준 GainNode → 큰 소리만 누르기 → context 의 출력.
 *  누르는 노드(WaveShaper)는 -1~1 만 받는다 → 볼륨 / MAX_VOLUME 으로 줄여 넣고, 곡선에서 MAX_VOLUME 배로 되돌린다. */
function louder(context) {
  const gain = context.createGain(), limiter = context.createWaveShaper();
  gain.gain.value = volumeBox.value / MAX_VOLUME;
  limiter.curve = Float32Array.from({ length: 6001 }, (_, i) => {
    const sound = (i / 3000 - 1) * MAX_VOLUME, size = Math.abs(sound);
    return size <= CLEAN ? sound : Math.sign(sound) * (CLEAN + (1 - CLEAN) * Math.tanh((size - CLEAN) / (1 - CLEAN)));
  });
  gain.connect(limiter).connect(context.destination);
  return gain;
}


/* ----- 녹음 → 받아쓰기 → 전송 ----- */

/** 녹음한 파일(브라우저마다 형식이 다르다) → 16kHz 모노 WAV */
async function toWav(blob) {
  const sound = await audio.decodeAudioData(await blob.arrayBuffer())
    .catch(() => { throw new Error("녹음된 소리가 없습니다. 마이크를 확인해 주세요."); });
  const offline = new OfflineAudioContext(1, Math.max(1, Math.ceil(sound.duration * LISTEN_RATE)), LISTEN_RATE);
  const source = offline.createBufferSource();
  source.buffer = sound;
  source.connect(offline.destination);
  source.start();
  const samples = (await offline.startRendering()).getChannelData(0);

  const view = new DataView(new ArrayBuffer(44 + samples.length * 2));
  const ascii = (at, text) => [...text].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
  ascii(0, "RIFF"); view.setUint32(4, 36 + samples.length * 2, true); ascii(8, "WAVEfmt ");
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, LISTEN_RATE, true); view.setUint32(28, LISTEN_RATE * 2, true);
  view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  ascii(36, "data"); view.setUint32(40, samples.length * 2, true);
  samples.forEach((s, i) => view.setInt16(44 + i * 2, Math.max(-1, Math.min(1, s)) * 32767, true));
  return new Blob([view], { type: "audio/wav" });
}

/** 마이크에서 정말 소리가 들어올 때까지 기다린다.  켜자마자는 아무 소리도 없어, 바로 말하면 첫소리가 잘린다. */
async function micAwake(stream) {
  const source = audio.createMediaStreamSource(stream);
  const meter = audio.createAnalyser();
  source.connect(meter);
  const samples = new Float32Array(meter.fftSize);
  for (const end = performance.now() + MIC_WAIT; performance.now() < end; await new Promise((r) => setTimeout(r, 30))) {
    meter.getFloatTimeDomainData(samples);
    if (samples.some((s) => s !== 0)) break;
  }
  source.disconnect();
  await new Promise((r) => setTimeout(r, MIC_SETTLE));
}

/** 이제 말해도 된다고 알린다 : 떨림. 떨림이 없는 기기(아이폰)는 짧은 소리. */
function signalReady() {
  if (navigator.vibrate) return navigator.vibrate(60);
  const tone = audio.createOscillator(), quiet = audio.createGain();
  tone.frequency.value = 880;
  quiet.gain.value = 0.1;
  tone.connect(quiet).connect(audio.destination);
  tone.start();
  tone.stop(audio.currentTime + 0.08);
}

async function startRecording() {
  if (!navigator.mediaDevices?.getUserMedia) return showToast("마이크는 https 주소에서만 쓸 수 있습니다.");
  const turn = openTurn;                         // 그새 다른 대화로 옮기면 버린다
  setMic("preparing");
  wakeAudio("play-and-record");
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  } catch (e) {
    setMic("idle");
    return showToast(e.name === "NotAllowedError" ? "마이크를 쓸 수 있게 허용해 주세요 (브라우저의 사이트 설정)."
                                                  : "마이크를 켜지 못했습니다: " + e.message);
  }
  const release = () => stream.getTracks().forEach((track) => track.stop());     // 마이크 표시등을 끈다
  if (turn !== openTurn) { release(); return setMic("idle"); }
  fetch("/api/voice/ready?listen=true", { method: "POST" }).catch(() => {});     // 말하는 동안 모델을 올려 둔다

  const recorder = new MediaRecorder(stream);
  const pieces = [];
  let cancelled = false;
  const limit = setTimeout(() => recording?.stop(), CFG.voice.max_record_sec * 1000 - 500);
  recorder.addEventListener("dataavailable", (e) => pieces.push(e.data));
  recorder.addEventListener("stop", () => {
    clearTimeout(limit);
    release();
    recording = null;
    if (cancelled) return setMic("idle");
    hearQuestion(new Blob(pieces, { type: recorder.mimeType }), turn);
  });
  recorder.start();                              // 준비되기 전에 말해도 들어간 만큼은 받아쓴다
  const stop = () => { if (recorder.state !== "inactive") recorder.stop(); };
  const mine = recording = { stop, cancel() { cancelled = true; stop(); } };
  await micAwake(stream).catch(() => {});
  if (recording !== mine) return;                // 그새 그만뒀다
  signalReady();
  setMic("recording");
}

/** 받아써서 바로 묻는다. 답변을 받는 중이면 입력창에 넣어 두기만 한다. */
async function hearQuestion(blob, turn) {
  setMic("hearing");
  try {
    const res = await fetch("/api/voice/listen", { method: "POST", headers: { "Content-Type": "audio/wav" }, body: await toWav(blob) });
    if (!res.ok) throw new Error(await errorText(res));                          // app.js
    const { text } = await res.json();
    setMic("idle");
    if (turn !== openTurn) return;               // 그새 다른 대화를 열었거나 글로 물었다
    if (!text) return showToast("말소리를 듣지 못했습니다. 다시 말해 주세요.");
    input.value = [input.value.trim(), text].filter(Boolean).join(" ");          // 미리 써 둔 글이 있으면 뒤에 잇는다
    if (controller || uploading) return;
    askedByVoice = true;
    form.requestSubmit();
  } catch (e) {
    setMic("idle");
    showToast(e.message);
  }
}


/* ----- 답변 읽기 ----- */

/** 답변(text)의 at 부터 읽을 다음 토막을 찾는다 → { end, text }.  아직 문장이 덜 왔으면 null.
 *  over : 답변이 끝났다 (남은 글을 모두 토막으로).  코드 상자와 출처 목록은 빈 토막으로 건너뛴다. */
function nextPiece(text, at, over) {
  const rest = text.slice(at);
  if (!rest.trim()) return null;
  const skipBlank = at + rest.search(/\S/);
  if (skipBlank !== at) return nextPiece(text, skipBlank, over);
  const lineStart = !text.slice(0, at).split("\n").pop().trim();

  if (lineStart) {
    if (!over && rest.length < 4) return null;                                   // ``` 이나 $$ 가 덜 왔을 수 있다
    if (/^\*\*(출처|찾아본 페이지)\*\*/.test(rest)) return over ? { end: text.length, text: "" } : null;
    const mark = rest.startsWith("```") ? "```" : rest.startsWith("$$") ? "$$" : "";
    if (mark) {
      const close = rest.indexOf(mark, mark.length);
      if (close < 0) return over ? { end: text.length, text: "" } : null;
      const end = at + close + mark.length;
      return { end, text: mark === "$$" ? text.slice(at, end) : "" };
    }
  }
  const ends = /[.!?。…]+["'”’)\]*_]*(?=\s)|\n/g;
  for (let m; (m = ends.exec(rest)); ) {
    const piece = rest.slice(0, m.index + m[0].length);
    if (m[0] !== "\n" && (/^[\s#>*-]*\d+\.$/.test(piece) || piece.length < 12)) continue;    // '1.' 이나 '네.' 는 뒤와 함께 읽는다
    return cut(piece);
  }
  if (rest.length > 250) return cut(rest);
  return over ? cut(rest) : null;

  function cut(piece) {                          // 너무 긴 문장은 쉼표나 빈칸에서 나눈다 (길수록 첫소리가 늦다)
    if (piece.length > 200) {
      const near = Math.max(piece.lastIndexOf(",", 200), 0) || Math.max(piece.lastIndexOf(" ", 200), 0) || 200;
      piece = piece.slice(0, near + 1);
    }
    return { end: at + piece.length, text: piece };
  }
}

/** 답변 하나를 나오는 대로 읽는다.  hear(view) : 답변 말풍선(AnswerView)이 바뀔 때마다 */
class AnswerReader {
  constructor() {
    this.request = new AbortController();
    this.pieces = [];              // 아직 소리로 바꾸지 않은 토막
    this.sources = new Set();      // 소리 내는 중이거나 기다리는 것
    this.done = "";                // 이미 토막으로 나눈 글
    this.over = false;             // 답변이 끝났다
    this.busy = false;             // 소리로 바꾸는 중
    this.playUntil = 0;            // 지금까지 잡아 둔 소리가 끝나는 시각 (AudioContext 의 시계)
    setMic("speaking");
  }

  get stopped() { return this.request.signal.aborted; }

  hear(view) {
    if (this.stopped) return;
    if (view.failed) return this.stop();
    const text = view.text;
    if (!text.startsWith(this.done)) {           // 도구를 불러 새 글이 시작됐거나, 서버가 답변을 고쳤다
      const fixed = text.length >= this.done.length;                             // 글자 몇 개만 고친 것이면 읽던 곳부터
      if (!fixed) this.pieces = [];
      this.done = fixed ? text.slice(0, this.done.length) : "";
    }
    this.over = view.finished;
    for (let piece; (piece = nextPiece(text, this.done.length, this.over)); ) {
      this.done = text.slice(0, piece.end);
      if (piece.text.trim()) this.pieces.push(piece.text);
    }
    this.work();
  }

  /** 토막을 차례로 소리로 바꿔 이어 붙인다. */
  async work() {
    if (this.busy) return;
    this.busy = true;
    try {
      while (this.pieces.length && !this.stopped) {
        if (this.playUntil - audio.currentTime > READ_AHEAD) { await new Promise((r) => setTimeout(r, 500)); continue; }
        const res = await fetch("/api/voice/speak", { method: "POST", headers: { "Content-Type": "application/json" },
                                                      body: JSON.stringify({ text: this.pieces.shift(), speed: Number(speedBox.value) }), signal: this.request.signal });
        if (res.status === 204) continue;        // 읽을 것이 없는 토막 (가로줄 등)
        if (!res.ok) { console.warn("읽지 못한 문장:", await errorText(res)); continue; }
        const sound = await audio.decodeAudioData(await res.arrayBuffer());
        if (!this.stopped) this.play(sound);
      }
    } catch (e) {
      if (!this.stopped) { showToast("답변을 읽지 못했습니다: " + e.message); this.stop(); }
    } finally {
      this.busy = false;
      this.finishIfDone();
    }
  }

  play(sound) {
    wakeAudio("playback");
    const source = audio.createBufferSource();
    source.buffer = sound;
    source.connect(volume);
    const at = Math.max(audio.currentTime + 0.02, this.playUntil);
    this.playUntil = at + sound.duration + PAUSE;
    this.sources.add(source);
    source.addEventListener("ended", () => { this.sources.delete(source); this.finishIfDone(); });
    source.start(at);
  }

  finishIfDone() {
    if (this.over && !this.busy && !this.pieces.length && !this.sources.size) this.stop();
  }

  stop() {
    this.request.abort();
    this.pieces = [];
    for (const source of this.sources) source.stop();
    this.sources.clear();
    if (reader !== this) return;
    reader = null;
    if (!recording) setMic("idle");
  }
}

/** 전송을 누른 바로 그때 부른다 (아이폰은 그래야 소리가 난다). 답을 만드는 동안 음성 모델을 올려 둔다. */
function readAnswer() {
  wakeAudio("playback");
  fetch("/api/voice/ready", { method: "POST" }).catch(() => {});
  return (reader = new AnswerReader());
}

/** 녹음도 읽기도 그만둔다 (새 대화 · 다른 대화 · 새 질문). */
function stopVoice() {
  recording?.cancel();
  reader?.stop();
}

micBtn.addEventListener("click", () => {
  if (recording) recording.stop();
  else if (reader) reader.stop();
  else startRecording();
});
