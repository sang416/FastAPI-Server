"""웹 출처 번호와 출처 목록.

모델은 웹 검색 결과에 적힌 번호를 본문에 [3] 처럼 달기만 한다. 나머지는 서버가 한다.
  번호        검색 도구는 부를 때마다 [1] 부터 매긴다 → 한 질문에서 여러 번 찾으면 같은 번호가 다른 페이지를 가리키므로,
              결과를 모델에게 주기 전에 이어지는 번호로 바꾼다. 같은 주소는 늘 같은 번호다
  알림        자료가 길면 시스템 프롬프트의 '번호를 다세요'를 잊으므로 (실측) 결과마다 끝에 다시 적는다
  출처 목록   본문에 쓴 번호의 제목과 주소를 답변 끝에 붙인다 (모델에게 맡기면 가끔 빠뜨리거나 주소를 틀린다).
              그래도 번호를 하나도 달지 않은 답에는 찾아본 페이지를 붙인다 → 웹에서 찾은 답에 주소가 하나도 없는 일은 없다
화면은 이 목록을 읽어 본문의 번호를 링크로 만든다 (static/js/markdown.js 의 findSources).
목록은 답변이 끝나야 오므로, 찾는 즉시 번호와 주소를 따로 보내 답변이 나오는 동안에도 누를 수 있게 한다 (new_links).
"""

import re

from config import tool_full_name

SEARCH = tool_full_name("web", "search")
READ_PAGE = tool_full_name("web", "read_page")

FOUND = re.compile(r"^\[\d+\] (.*)\n주소: (https?://\S+)$", re.MULTILINE)       # mcp_servers/web.py 의 검색 결과 하나
PAGE = re.compile(r"\A\[웹 페이지\] (.*)\n주소: (https?://\S+)$", re.MULTILINE)   # 읽은 페이지의 머리말
CODE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`", re.DOTALL)                    # 코드 속의 a[1] 은 출처 번호가 아니다
CITED = re.compile(r"\[(\d{1,3}(?:\s{0,3},\s{0,3}\d{1,3}){0,20})\](?!\()")      # [1] · [1, 2]
LISTED = re.compile(r"^[ \t>]{0,20}(?:[-*+][ \t]{1,5}|\d{1,3}\.[ \t]{1,5})?(?:\*\*)?\[(\d{1,3})\].*?(https?://[^\s<>]+)", re.MULTILINE)


LIST_TITLE = re.compile(r"^[#* \t]{0,8}(?:출처|참고 자료|참고자료|찾아본 페이지)[*: \t]{0,8}$", re.MULTILINE)

REMINDER = "\n\n(답변을 쓸 때: 여기서 가져온 사실 · 숫자 · 인용이 든 문장과 표의 칸 끝에 {numbers} 처럼 그 출처 번호를 꼭 다세요)"
TITLE = 80                # 출처 목록에 보일 제목의 최대 글자 수
VISITED_SHOWN = 5         # 번호를 달지 않은 답에 붙일 '찾아본 페이지'의 최대 수


def _same(url: str) -> str:
    """같은 페이지인지 견줄 때 쓰는 주소를 만든다."""
    return url.split("#")[0].rstrip("/)")


def _line(number: int, title: str, url: str) -> str:
    title = " ".join(title.split()) or url
    if len(title) > TITLE:
        title = title[:TITLE].rstrip() + "…"
    if title.count("[") != title.count("]"):              # 짝이 맞지 않으면 링크가 깨진다
        title = title.replace("[", "(").replace("]", ")")
    title = re.sub(r"[*`$<>\\]", lambda m: f"&#{ord(m[0])};", title)      # 마크다운 · 수식 기호로 읽히지 않게
    if url.count("(") != url.count(")"):
        url = url.replace("(", "%28").replace(")", "%29")
    return f"- [{number}] [{title}]({url})"


def without_citations(answer: str) -> str:
    """출처 번호와 출처 목록을 뺀 글을 만든다.

    거짓말 검사용이다. 번호가 맞는지는 모델에게 묻지 않고 invented 로 가린다.
    """
    return CITED.sub("", LIST_TITLE.sub("", re.sub(LISTED.pattern + r".*$", "", answer, flags=re.MULTILINE))).strip()


def invented(answer: str, seen: str) -> bool:
    """찾아보지 않고 지어낸 출처인지 알아낸다.

    Args:
        answer: 답변.
        seen: 대화와 도구 결과에 나온 글.

    Returns:
        출처 목록의 주소가 모두 seen 에 없으면 True.
    """
    urls = [_same(url) for _, url in LISTED.findall(CODE.sub("", answer))]
    return bool(urls) and not any(url in seen for url in urls)


class Sources:
    """질문 하나에 답하는 동안 웹에서 찾은 페이지들."""

    def __init__(self) -> None:
        self.pages: list[tuple[str, str]] = []            # (제목, 주소). 번호는 자리 + 1
        self.read: list[int] = []                         # 본문까지 읽은 페이지의 번호
        self.sent = 0                                     # 화면에 주소를 보낸 페이지 수

    def number(self, title: str, url: str) -> int:
        for i, (_, known) in enumerate(self.pages, 1):
            if _same(known) == _same(url):
                return i
        self.pages.append((title.strip(), url))
        return len(self.pages)

    def new_links(self) -> dict[int, str]:
        """아직 화면에 보내지 않은 페이지의 {번호: 주소} 를 돌려준다."""
        links = {n: url for n, (_, url) in enumerate(self.pages, 1) if n > self.sent}
        self.sent = len(self.pages)
        return links

    def renumber(self, tool: str, text: str) -> str:
        """웹 도구의 결과에 이어지는 번호를 매긴다.

        Args:
            tool: 도구의 전체 이름.
            text: 도구 결과.

        Returns:
            번호를 바꾼 글. 다른 도구의 결과는 그대로 둔다.
        """
        numbers: list[int] = []

        def mark(m: re.Match) -> str:
            numbers.append(self.number(m[1], m[2]))
            if tool == READ_PAGE:
                return f"{m[0]}\n출처 번호: [{numbers[-1]}]"
            return f"[{numbers[-1]}] {m[1]}\n주소: {m[2]}"

        if tool in (SEARCH, READ_PAGE):
            text = (PAGE if tool == READ_PAGE else FOUND).sub(mark, text)
        if tool == READ_PAGE:
            self.read += numbers
        return text + REMINDER.format(numbers=" · ".join(f"[{n}]" for n in numbers[:2])) if numbers else text

    def missing_list(self, answer: str) -> str:
        """본문에 쓴 번호 가운데 주소가 적히지 않은 것의 출처 목록을 만든다.

        Args:
            answer: 답변.

        Returns:
            답변 뒤에 붙일 글. 붙일 것이 없으면 빈 글.
        """
        text = CODE.sub("", answer)
        cited = dict.fromkeys(int(n) for group in CITED.findall(text) for n in group.split(","))
        listed = {int(n): url for n, url in LISTED.findall(text)}
        if any(not (0 < n <= len(self.pages) and _same(self.pages[n - 1][1]) in url) for n, url in listed.items()):
            return ""                                     # 모델이 번호를 새로 매겨 목록을 썼다 → 우리 번호와 섞으면 틀린 주소가 된다
        lines = [_line(n, *self.pages[n - 1]) for n in sorted(cited) if n not in listed and 0 < n <= len(self.pages)]
        return "\n\n**출처**\n\n" + "\n".join(lines) if lines else ""

    def visited_list(self, answer: str) -> str:
        """웹에서 찾고도 주소를 하나도 쓰지 않은 답에 붙일, 찾아본 페이지 목록을 만든다.

        읽은 페이지를 적고, 없으면 검색 결과의 앞쪽을 적는다.
        """
        if not self.pages or re.search(r"https?://", answer):
            return ""
        numbers = list(dict.fromkeys(self.read)) or range(1, len(self.pages) + 1)
        return "\n\n**찾아본 페이지**\n\n" + "\n".join(_line(n, *self.pages[n - 1]) for n in numbers[:VISITED_SHOWN])
