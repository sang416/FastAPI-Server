/* =====================================================================
   답변 예상 시간(ETA) 어림 — "생각 중..." 아래 진행 막대의 길이를 정한다
   ---------------------------------------------------------------------
   서버(chatbot/timing.py)가 맨 처음에 비슷한 지난 답변들의 분포를 보낸다.
     past_seconds : 걸린 시간들 (초)      past_chars : 그 답변들의 글자 수

   ① 생성 전 (분포로 어림)
      예상 = 지난 기록 중 '지금까지 걸린 시간보다 오래 걸린 것'들의 중간값.
      이미 t초가 지났다면 t초 안에 끝난 기록은 더는 맞지 않으므로 빼고 본다.
      그래서 처음에는 전체 중간값이고, 오래 걸릴수록 더 긴 기록 쪽으로 고쳐 잡는다.
      글이 나오기 전에는 끝이 가까운지 알 수 없으므로 남은 시간을 적어도 지금까지의 1/4 로 본다
      (막대는 80% 까지만 찬다. 모든 기록보다 오래 걸려도 막대가 꽉 차지 않는다).
   ② 생성 중 (흐르는 글로 보정)
      답변 글이 흐르기 시작하면 받은 글자 수와 속도를 잰다.
      최종 길이 = 지난 답변 길이 중 '지금까지 받은 글자보다 긴 것'들의 중간값
      예상 = 마지막 조각을 받은 시각 + 남은 글자 ÷ 지금 속도
   ③ 섞기
      받은 글자 ÷ 예상 길이 만큼 ②를 더 믿는다 (처음엔 ①, 끝으로 갈수록 ②).
      답변 점검을 하면 글이 끝난 뒤에도 시간이 더 걸리므로 ②는 절반만 믿는다.
   도구를 부르면 그 단계의 글은 답변이 아니었으므로 ②를 처음부터 다시 잰다.
   지난 기록이 없으면 total() 은 null → 막대는 흐르는 무늬만 보인다.
   ===================================================================== */

/** 작은 → 큰 순 목록에서 x 보다 큰 값들의 중간값. 없으면 null. */
function medianAbove(sorted, x) {
  const rest = sorted.filter((v) => v > x);
  if (!rest.length) return null;
  const mid = rest.length >> 1;
  return rest.length % 2 ? rest[mid] : (rest[mid - 1] + rest[mid]) / 2;
}

class EtaEstimator {
  constructor() {
    this.seconds = [];       // 지난 답변들의 걸린 시간 (작은 → 큰 순)
    this.chars = [];         // 지난 답변들의 글자 수 (작은 → 큰 순)
    this.check = false;      // 답변 점검을 하는지
    this.stream = null;      // 흐르는 답변 글 { t0, n0 : 처음 잰 때 · 글자, t, n : 마지막 조각 때 · 글자 }
  }

  /** 서버가 보낸 분포 {past_seconds, past_chars, check} */
  setPast(event) {
    this.seconds = [...(event.past_seconds || [])].sort((a, b) => a - b);
    this.chars = [...(event.past_chars || [])].sort((a, b) => a - b);
    this.check = !!event.check;
  }

  /** 지금 단계의 답변 글자 수 n 을 시각 t(시작부터 초)에 받았다. n = 0 이면 다시 잰다. */
  answerChars(n, t) {
    if (!n) { this.stream = null; return; }
    if (!this.stream) this.stream = { t0: t, n0: n, t, n };
    this.stream.t = t;
    this.stream.n = n;
  }

  /** 지금까지 elapsed 초가 지났을 때의 예상 총 시간(초). 기록이 없으면 null. */
  total(elapsed) {
    if (!this.seconds.length) return null;
    const prior = Math.max(medianAbove(this.seconds, elapsed) ?? 0, elapsed * 1.25);   // ①
    const s = this.stream;
    if (!s || !this.chars.length) return prior;
    const took = s.t - s.t0;
    const got = s.n - s.n0;
    if (took < 1 || got < 20) return prior;                               // 속도를 재기엔 아직 짧다
    const length = medianAbove(this.chars, s.n) ?? s.n * 1.15;            // ②
    const streamed = s.t + (length - s.n) / (got / took);
    const trust = Math.min(1, s.n / length) * (this.check ? 0.5 : 1);     // ③
    return Math.max(elapsed, (1 - trust) * prior + trust * streamed);
  }

  /** 막대 안내 글 : 무엇을 근거로 어림했는지 */
  basis() {
    const n = this.seconds.length;
    return this.stream ? `지난 답변 ${n}개 + 지금 속도 기준` : `비슷한 지난 답변 ${n}개 기준`;
  }
}
