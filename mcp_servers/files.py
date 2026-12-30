"""MCP 서버 'files' : 내려받을 파일 만들기 (HTML).

도구
  create_html(title, content)   마크다운(content)을 보기 좋은 HTML 파일로 만들어 저장한다

- 파일은 부른 사용자의 폴더(config.json 의 tools.files.dir)에 저장하고, 화면에는 '내려받기' 버튼이 생긴다
- $…$ · $$…$$ 수식은 챗봇 화면처럼 KaTeX 로 그린다 (파일을 열 때 jsDelivr 에서 받는다. 인터넷이 없으면 수식 원문이 보인다)
- 본문의 출처 번호 [3] 은 문서 끝의 출처 목록에 적힌 웹페이지로 가는 링크가 된다 (목록은 chatbot/sources.py 가 붙인다)
- content 에 적은 HTML 태그는 글자로 보일 뿐 실행되지 않는다 (웹에서 읽은 내용이 섞여도 안전하게)
- 사용자마다 최근 keep 개만 남긴다
- 파일 저장(save_download)과 수식 처리는 infographic 서버도 함께 쓴다
"""

import base64
import hashlib
import html
import json
import re

from mcp.server.mcpserver import Context, MCPServer
from mcp_types import ResourceLink, TextContent

from chatbot.latex import CODE, MATH, fix_aliases, text_macros
from chatbot.sources import CITED, listed_pages
from chatbot.uploads import save_new
from config import CONFIG, DOWNLOAD_SCHEME, user_folder
from mcp_servers.common import ToolError, caller_id

FILES = CONFIG.tools.files

KATEX = "https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min"     # 챗봇 화면(index.html)과 같은 판
DRAW_MATH = """document.querySelectorAll('.math').forEach(function (e) {
  if (window.katex) katex.render(e.textContent, e, { displayMode: e.classList.contains('display'), throwOnError: false,
                                                      macros: __MACROS__ });
});""".replace("__MACROS__", json.dumps(text_macros()))      # \\text{N·s} 의 · 도 그리는 규칙 (chatbot/latex.py)


def script_policy(script: str) -> str:
    """파일 안에서 KaTeX 와 이 script 만 실행되게 하는 규칙(CSP)을 만든다.

    그 밖의 스크립트는 브라우저가 막는다.
    """
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    return f"; script-src https://cdn.jsdelivr.net 'sha256-{digest}'; font-src https://cdn.jsdelivr.net"


PAGE = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline' https://cdn.jsdelivr.net; img-src https: data:__POLICY__">
<title>__TITLE__</title>
<style>
body { max-width: 760px; margin: 0 auto; padding: 32px 20px; line-height: 1.75; color: #1f2430;
       font-family: -apple-system, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif; word-break: keep-all; overflow-wrap: anywhere; }
h1, h2, h3 { line-height: 1.35; } h1 { border-bottom: 3px solid #4f46e5; padding-bottom: 10px; }
table { border-collapse: collapse; width: 100%; } th, td { border: 1px solid #d5d8e0; padding: 8px 10px; text-align: left; }
th { background: #eef2ff; }
pre { background: #f4f5f8; padding: 14px; border-radius: 10px; overflow-x: auto; }
code { font-family: ui-monospace, Menlo, monospace; font-size: .92em; }
blockquote { margin: 0; padding: 2px 16px; border-left: 4px solid #c7d2fe; color: #555d6e; }
a { color: #4f46e5; } a.cite { text-decoration: none; }
.math.display { display: block; margin: 14px 0; overflow-x: auto; overflow-y: hidden; }
</style>
__HEAD__</head>
<body>
__BODY__
</body>
</html>
"""

mcp = MCPServer("files")


def take_out_math(text: str) -> tuple[str, list[str]]:
    r"""수식을 자리표시자로 바꾼다. 코드 안의 $ 는 그대로 둔다.

    마크다운이 _ \ | 를 문법으로 읽어 망가뜨리지 않게 한다.

    Args:
        text: 마크다운 글.

    Returns:
        (바꾼 글, 수식마다 되돌려 넣을 HTML).
    """
    codes, maths = [], []

    def keep_code(m: re.Match) -> str:
        codes.append(m.group(0))
        return f"\0{len(codes) - 1}\0"

    def keep_math(m: re.Match) -> str:
        display = m.group(1) is not None or m.group(2) is not None
        tex = next(g for g in m.groups() if g is not None).strip()
        maths.append(f'<span class="math{" display" if display else ""}">{html.escape(tex)}</span>')
        return f"MATHPH{len(maths) - 1}X"

    text = MATH.sub(keep_math, CODE.sub(keep_code, text))
    return re.sub("\0(\\d+)\0", lambda m: codes[int(m.group(1))], text), maths


def link_citations(body: str, pages: dict[int, str]) -> str:
    """본문의 출처 번호 [1] · [1, 2] 를 그 웹페이지로 가는 링크로 바꾼다 (화면의 static/js/markdown.js 와 같은 규칙).

    Args:
        body: 마크다운을 바꾼 HTML.
        pages: {번호: 주소}.

    Returns:
        바꾼 HTML. 주소를 모르는 번호와 코드 · 다른 링크 안은 그대로 둔다.
    """
    def link(number: str, label: str) -> str:
        url = pages.get(int(number))
        return f'<a class="cite" href="{html.escape(url)}">{label}</a>' if url else label

    def mark(m: re.Match) -> str:
        if "," not in m[1]:
            return link(m[1], m[0])
        return re.sub(r"\d+", lambda n: link(n[0], n[0]), m[0])

    inside, parts = 0, re.split(r"(<[^>]*>)", body)          # 홀수 번째가 태그
    for i, part in enumerate(parts):
        if i % 2 == 0:
            parts[i] = part if inside else CITED.sub(mark, part)
        elif tag := re.match(r"<(/?)(?:a|code|pre)\b", part):
            inside += -1 if tag[1] else 1
    return "".join(parts)


def render(title: str, content: str) -> str:
    """마크다운과 수식을 완성된 HTML 문서로 바꾼다."""
    from markdown_it import MarkdownIt          # pip install markdown-it-py

    if not content.lstrip().startswith("# "):
        content = f"# {title}\n\n{content}"
    text, maths = take_out_math(fix_aliases(content))          # 수식 오타(\mathF 등) → 바른 명령 (chatbot/latex.py)
    body = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"]).render(text)
    # '**이름(Name)**가' 처럼 표준 마크다운이 굵은 글씨로 보지 않아 남은 별표 (코드 안은 그대로 둔다)
    parts = re.split(r"(<pre>.*?</pre>|<code>.*?</code>)", body, flags=re.DOTALL)
    parts[::2] = [re.sub(r"\*\*(?!\s)([^*\n<]+?)(?<!\s)\*\*", r"<strong>\1</strong>", p) for p in parts[::2]]
    body = link_citations("".join(parts), {n: url for n, (_, url) in listed_pages(content).items()})
    body = body.replace(' href="http', ' target="_blank" rel="noopener noreferrer" href="http')      # 눌러도 문서가 사라지지 않게 새 탭에서
    body = re.sub(r"MATHPH(\d+)X", lambda m: maths[int(m.group(1))], body)

    head, policy = "", ""
    if maths:                                   # 수식이 있을 때만 KaTeX 를 받는다
        head = f'<link rel="stylesheet" href="{KATEX}.css">\n'
        body += f'\n<script src="{KATEX}.js"></script>\n<script>{DRAW_MATH}</script>'
        policy = script_policy(DRAW_MATH)
    page = PAGE.replace("__POLICY__", policy).replace("__HEAD__", head).replace("__TITLE__", html.escape(title))
    return page.replace("__BODY__", body)


def save_download(user_id: str, title: str, ext: str, data: bytes) -> ResourceLink:
    """내려받을 파일을 사용자의 폴더에 저장한다 (infographic 서버도 쓴다).

    같은 종류(ext)의 파일은 최근 keep 개만 남긴다.

    Args:
        user_id: 사용자 id.
        title: 파일 이름에 쓸 제목.
        ext: 확장자.
        data: 파일 내용.

    Returns:
        화면에 '내려받기' 버튼을 만드는 링크.
    """
    folder = user_folder(FILES.path, user_id)
    name = save_new(folder, title.replace(".", "_"), ext, data)
    for old in sorted(folder.glob("*" + ext), key=lambda f: f.stat().st_mtime, reverse=True)[FILES.keep:]:
        old.unlink()
    return ResourceLink(type="resource_link", name=name, uri=DOWNLOAD_SCHEME + name)


@mcp.tool(structured_output=False)
def create_html(title: str, content: str, ctx: Context) -> list[TextContent | ResourceLink]:
    """내용을 HTML 파일로 만들어 사용자가 내려받을 수 있게 한다.

    사용자가 'HTML 파일로 만들어 줘', '파일로 내려받게 해 줘' 처럼 파일을 원할 때만 쓴다.

    Args:
        title: 문서 제목 (파일 이름에도 쓴다).
        content: 파일에 담을 전체 내용 (마크다운. 제목 · 목록 · 표 · 코드 사용 가능).
    """
    if not content.strip():
        raise ToolError("파일에 담을 내용(content)이 비어 있습니다.")
    if len(content) > FILES.max_chars:
        raise ToolError(f"내용이 너무 깁니다 ({len(content):,}자). {FILES.max_chars:,}자 안으로 줄이세요.")
    title = " ".join(title.split())[:100] or "문서"
    try:
        page = render(title, content)
    except ImportError as e:
        raise ToolError(f"파일을 만들 라이브러리가 없습니다: {e}. pip install -r requirements.txt 를 실행하세요.")

    link = save_download(caller_id(ctx), title, ".html", page.encode())
    return [TextContent(type="text", text=f"HTML 파일을 만들었습니다: {link.name}\n"
                        "화면의 답변에 '내려받기' 버튼이 생겼습니다. 주소를 따로 적지 말고 버튼을 누르라고만 안내하세요."),
            link]


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
