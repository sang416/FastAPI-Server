/* =====================================================================
   마크다운 + LaTeX 수식 → 안전한 HTML
   ---------------------------------------------------------------------
   marked 가 수식 안의 _ \ * 등을 마크다운 문법으로 망가뜨리지 않도록
   ① 코드 블록 → ② 수식을 자리표시자로 빼 두고, 마크다운 변환 후 되돌린다.
   ===================================================================== */
function renderMarkdown(src) {
  const codes = [], maths = [];

  // ① 코드(```...``` / `...`) 안의 $ 는 수식이 아니므로 먼저 보호
  let text = src.replace(/```[\s\S]*?(?:```|$)|`[^`\n]*`/g, (m) => {
    codes.push(m);
    return "\u0000CODE" + (codes.length - 1) + "\u0000";
  });

  // ② 수식: $$...$$, \[...\] (블록) / \(...\), $...$ (인라인)
  text = text.replace(
    /\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$(?!\s)([^$\n]+?)(?<!\s)\$/g,
    (m, d1, d2, i1, i2) => {
      const display = d1 !== undefined || d2 !== undefined;
      const tex = d1 ?? d2 ?? i1 ?? i2;
      let html;
      try {
        // macros : 모델이 자주 틀리는 명령(예: \mathF → \mathbb{F}). 서버(chatbot/latex.py)가 /api/config 로 준다.
        //          KaTeX 가 \gdef 등으로 이 객체를 고칠 수 있어 매번 새로 복사해 넘긴다.
        html = katex.renderToString(tex.trim(), { displayMode: display, throwOnError: false,
                                                  macros: { ...(CFG && CFG.math_macros) } });
      } catch (e) {
        return m;                                   // 렌더 실패 시 원문 유지
      }
      maths.push(html);
      // 블록 수식은 앞뒤를 빈 줄로 감싸 독립 문단이 되게 한다
      const ph = "MATHPH" + (maths.length - 1) + "X";
      return display ? "\n\n" + ph + "\n\n" : ph;
    }
  );

  // 굵은 글씨(**…**)는 직접 바꾼다. 마크다운 표준은 '**이름(Name)**가' 처럼 문장부호 뒤에서 닫히고
  // 한글이 바로 붙으면 굵은 글씨로 보지 않아 별표가 그대로 보인다. (코드 · 수식은 빼 둔 상태라 건드리지 않는다)
  text = text.replace(/(?<![*\\])\*\*(?![\s*])([^\n|]*?)(?<![\s*\\])\*\*(?!\*)/g, "<strong>$1</strong>");

  // ③ 코드 되돌리기 → 마크다운 변환 → 수식 되돌리기 → 정화(XSS 방지)
  text = text.replace(/\u0000CODE(\d+)\u0000/g, (_, i) => codes[i]);
  let html = marked.parse(text, { breaks: true, gfm: true });
  html = html.replace(/<p>\s*MATHPH(\d+)X\s*<\/p>|MATHPH(\d+)X/g,
                      (_, a, b) => maths[a ?? b]);
  return DOMPurify.sanitize(html);
}

// 답변 속 링크(출처 등)는 새 탭에서 연다 → 눌러도 대화 화면이 사라지지 않는다.
// 정화(sanitize)가 끝난 뒤 붙이므로 target 을 허용 목록에 넣을 필요가 없다. noopener 로 새 탭이 이 창을 건드리지 못하게 한다.
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A" && node.getAttribute("href")) {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
  // 답변에 섞인 HTML 이 화면을 덮어 단추를 못 누르게 하는 일을 막는다 (KaTeX 는 relative 만 쓴다)
  if (/fixed|absolute|sticky/.test(node.style?.position)) node.style.position = "";
});
