// 원격 제어(local.js)의 답변에 쓰는 정화 규칙 : 글 모양만 남긴다. 파일 속에 숨긴 지시에 속은 모델이
// 이미지 · 스타일 · 링크의 주소에 파일 내용을 실어 밖으로 보내지 못하게 한다 (이미지는 그리는 순간 주소를 부른다)
const TEXT_ONLY = { ALLOWED_TAGS: ["p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "code",
                                   "strong", "em", "del", "table", "thead", "tbody", "tr", "th", "td"],
                    ALLOWED_ATTR: ["start", "align"], ALLOW_DATA_ATTR: false, ALLOW_ARIA_ATTR: false };
// 보통 답변의 정화 규칙 : 웹 페이지나 문서에 숨긴 지시에 속은 모델이 투명한 단추로 화면을 덮어 대화를 지우게 하거나,
// CSS 로 화면의 이메일 · 대화 제목을 밖으로 보내지 못하게 한다
const NO_CONTROLS = { FORBID_TAGS: ["style", "form", "button", "select", "textarea"] };

/* =====================================================================
   마크다운 + LaTeX 수식 → 안전한 HTML
   ---------------------------------------------------------------------
   marked 가 수식 안의 _ \ * 등을 마크다운 문법으로 망가뜨리지 않도록
   ① 코드 블록 → ② 수식을 자리표시자로 빼 두고, 마크다운 변환 후 되돌린다.
   ===================================================================== */
/** links : 서버가 답변 도중에 알려 준 출처 { 번호: 주소 }. 답변 끝의 출처 목록이 오면 그것을 쓴다. */
function renderMarkdown(src, links = {}, safe = false) {
  const codes = [], maths = [];

  // ① 코드(```...``` / `...`) 안의 $ 는 수식이 아니므로 먼저 보호
  let text = src.replace(/```[\s\S]*?(?:```|$)|`[^`\n]*`/g, (m) => {
    codes.push(m);
    return "\u0000CODE" + (codes.length - 1) + "\u0000";
  });

  // ② 수식: $$...$$, \[...\] (블록) / \(...\), $...$ (인라인).  닫는 $ 바로 뒤가 숫자면 수식이 아니라 금액이다 ($5~$10)
  text = text.replace(
    /\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$(?!\s)([^$\n]+?)(?<!\s)\$(?!\d)/g,
    (m, d1, d2, i1, i2) => {
      if (safe) return m;                           // TEXT_ONLY 는 수식의 태그를 지워 글이 겹쳐 보인다 → 원문 그대로
      const display = d1 !== undefined || d2 !== undefined;
      // % 는 LaTeX 에서 '줄 끝까지 무시' 라는 뜻이라 \text{(95.1%)} 의 )} 까지 사라져 수식이 깨진다 → \%  (chatbot/latex.py 와 같은 규칙)
      const tex = (d1 ?? d2 ?? i1 ?? i2).replace(/(?<!\\)((?:\\\\)*)%/g, "$1\\%");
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

  let sources = findSources(text);                  // 코드 · 수식을 빼 둔 글에서 찾는다
  if (!sources.size) sources = new Map(Object.entries(links));

  // ③ 코드 되돌리기 → 마크다운 변환 → 수식 되돌리기 → 정화(XSS 방지)
  text = text.replace(/\u0000CODE(\d+)\u0000/g, (_, i) => codes[i]);
  let html = marked.parse(text, { breaks: true, gfm: true });
  html = html.replace(/<p>\s*MATHPH(\d+)X\s*<\/p>|MATHPH(\d+)X/g,
                      (_, a, b) => maths[a ?? b]);
  if (sources.size) html = linkCitations(html, sources);
  return DOMPurify.sanitize(html, safe ? TEXT_ONLY : NO_CONTROLS);
}

/** 출처 목록에서 번호 → 주소를 찾는다.  '- [1] [제목](https://…)' · '[1] 제목 (https://…)' · '[1] https://…' */
function findSources(text) {
  const sources = new Map();
  const url = String.raw`https?:\/\/(?:[^\s()<>]|\([^\s()<>]*\))+`;          // 주소 안의 짝 맞는 괄호까지 (위키백과 등)
  const inLink = new RegExp(String.raw`\]\(<?(${url})`), bare = new RegExp(`(${url})`);
  for (const [, number, rest] of text.matchAll(/^[ \t>]*(?:[-*+][ \t]+|\d+\.[ \t]+)?(?:\*\*|<strong>)?\[(\d+)\](.*)$/gm)) {
    const found = rest.match(inLink) || rest.match(bare);
    if (found) sources.set(number, found[1]);
  }
  return sources;
}

/** 본문의 출처 번호 [1] · [1, 2] 를 그 웹페이지로 가는 링크로 바꾼다. 목록에 주소가 없는 번호와 코드 · 수식 · 다른 링크 안은 그대로 둔다.
 *  정화하기 전의 HTML 을 받으므로 <template> 안에서만 다룬다 (여기서는 스크립트나 이미지가 동작하지 않는다). */
function linkCitations(html, sources) {
  const box = document.createElement("template");
  box.innerHTML = html;
  const walker = document.createTreeWalker(box.content, NodeFilter.SHOW_TEXT);
  const texts = [];
  while (walker.nextNode()) {
    if (/\[\d/.test(walker.currentNode.data) && !walker.currentNode.parentElement?.closest("a, code, pre, .katex")) texts.push(walker.currentNode);
  }
  const link = (number, label) => {
    const a = document.createElement("a");
    a.className = "cite";
    a.href = sources.get(number);
    a.textContent = label;
    return a;
  };
  for (const node of texts) {
    const pieces = node.data.split(/(\[\d+(?:\s*,\s*\d+)*\])/).flatMap((piece, i) => {
      if (i % 2 === 0) return [piece];                                      // 번호 사이의 글
      const numbers = piece.match(/\d+/g);
      if (numbers.length === 1) return [sources.has(numbers[0]) ? link(numbers[0], piece) : piece];
      return piece.split(/(\d+)/).map((part) => (sources.has(part) ? link(part, part) : part));
    });
    node.replaceWith(...pieces);
  }
  return box.innerHTML;
}

// 취소선은 ~~두 개~~ 로 쓴 것만 인정한다. marked 는 한 개도 취소선으로 봐서 '3.75~4.00%에서 4.00~4.25%로' 의 가운데가 지워진 것처럼 보였다.
marked.use({ tokenizer: { del: (src) => (src.startsWith("~~") ? false : undefined) } });      // false : 원래 방식대로,  undefined : 취소선 아님

// 입력 칸은 할 일 목록(- [ ])의 체크 상자만 남긴다 (NO_CONTROLS 에 넣으면 체크 상자까지 사라진다)
DOMPurify.addHook("uponSanitizeElement", (node, { tagName }) => {
  if (tagName === "input" && node.getAttribute("type") !== "checkbox") node.remove();
});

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
