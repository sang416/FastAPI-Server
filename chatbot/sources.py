"""웹 출처 번호와 출처 목록.

모델은 웹 검색 결과에 적힌 번호를 본문에 [3] 처럼 달기만 한다. 나머지는 서버가 한다.
  번호        검색 도구는 부를 때마다 [1] 부터 매긴다 → 한 질문에서 여러 번 찾으면 같은 번호가 다른 페이지를 가리키므로,
              결과를 모델에게 주기 전에 이어지는 번호로 바꾼다. 같은 주소는 늘 같은 번호다
  알림        자료가 길면 시스템 프롬프트의 '번호를 다세요'를 잊으므로 (실측) 결과마다 끝에 다시 적는다
  출처 목록   본문에 쓴 번호의 제목과 주소를 답변 끝에 붙인다 (모델에게 맡기면 가끔 빠뜨리거나 주소를 틀린다).
              그래도 번호를 하나도 달지 않은 답에는 찾아본 페이지를 붙인다 → 웹에서 찾은 답에 주소가 하나도 없는 일은 없다
화면은 이 목록을 읽어 본문의 번호를 링크로 만든다 (static/js/markdown.js 의 findSources).
내려받는 HTML 파일의 번호는 mcp_servers/files.py 가 같은 방법으로 링크로 만든다. 앞 답변을 파일로 옮기면 번호만 오므로
그 답변의 목록에서 주소를 찾아 붙인다 (file_list).
모델이 글을 정리하면서 번호까지 빼면 목록도 사라진다 (실측) → 대화를 통째로 저장할 때는 앞 답변들의 출처를 미리 모아 두었다가
번호가 있든 없든 파일 끝에 모두 붙인다 (gather · add_list). 다른 말로 부탁한 파일은 어느 답변을 옮겼는지 낱말로 가려 붙인다 (_origin_list).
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
CODE_OR_CITED = re.compile(f"{CODE.pattern}|{CITED.pattern}", re.DOTALL)
URL = r"https?://(?:[^\s()<>]|\([^\s()<>]*\))+"                                # 주소 안의 짝 맞는 괄호까지 (위키백과 등)
LIST_ROW = re.compile(r"^[ \t>]{0,20}(?:[-*+][ \t]{1,5}|\d{1,3}\.[ \t]{1,5})?(?:\*\*)?\[(\d{1,3})\](.*)$", re.MULTILINE)   # 출처 목록의 한 줄
IN_LINK, BARE = re.compile(rf"\]\(<?({URL})"), re.compile(f"({URL})")
LISTED = re.compile(r"^[ \t>]{0,20}(?:[-*+][ \t]{1,5}|\d{1,3}\.[ \t]{1,5})?(?:\*\*)?\[(\d{1,3})\].*?(https?://[^\s<>]+)", re.MULTILINE)


LIST_TITLE = re.compile(r"^[#* \t]{0,8}(?:출처|참고 자료|참고자료|찾아본 페이지)[*: \t]{0,8}$", re.MULTILINE)

REMINDER = "\n\n(답변을 쓸 때: 여기서 가져온 사실 · 숫자 · 인용이 든 문장과 표의 칸 끝에 {numbers} 처럼 그 출처 번호를 꼭 다세요)"
TITLE = 80                # 출처 목록에 보일 제목의 최대 글자 수
VISITED_SHOWN = 5         # 번호를 달지 않은 답에 붙일 '찾아본 페이지'의 최대 수
BEFORE = 80               # 어느 답변에서 옮긴 번호인지 견줄 때 보는, 번호 앞의 글자 수
ALIKE = 0.5               # 앞의 낱말이 이만큼 겹치면 같은 문장으로 본다
PLACES = 20               # 번호 하나에서 견주는 자리의 최대 수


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


def listed_pages(text: str) -> dict[int, tuple[str, str]]:
    """글에 적힌 출처 목록을 읽는다 (static/js/markdown.js 의 findSources 와 같은 규칙).

    Args:
        text: 마크다운 글.

    Returns:
        {번호: (번호 뒤에 적힌 글, 주소)}. 주소가 없는 줄은 뺀다.
    """
    pages = {}
    for number, rest in LIST_ROW.findall(CODE.sub("", text)):
        if found := IN_LINK.search(rest) or BARE.search(rest):
            pages[int(number)] = (rest.strip(), found[1])
    return pages


def _cut_list(text: str) -> str:
    """글의 맨 끝에 있는 출처 목록을 뗀다. 목록 뒤에 다른 글이 있으면 그대로 둔다."""
    titles = list(LIST_TITLE.finditer(text))
    if titles and all(not line.strip() or LISTED.match(line) for line in text[titles[-1].end():].splitlines()):
        return text[:titles[-1].start()].rstrip()
    return text


def gather(answers: list[str]) -> tuple[list[str], dict[int, tuple[str, str]]]:
    """여러 답변의 출처를 한 목록으로 모은다.

    번호는 답변마다 [1] 부터라서 겹친다 → 겹치는 번호만 새 번호로 바꾼다. 같은 주소는 같은 번호다.

    Args:
        answers: 한 대화의 답변들.

    Returns:
        (번호를 맞추고 끝의 목록을 뗀 답변들, {번호: (번호 뒤에 적을 글, 주소)}). 출처가 없으면 답변은 그대로다.
    """
    gathered: dict[int, tuple[str, str]] = {}
    numbers: dict[str, int] = {}                          # 주소 → 번호
    changes = []                                          # 답변마다 {원래 번호: 새 번호}
    for answer in answers:
        change = {}
        for n, (rest, url) in listed_pages(answer).items():
            if _same(url) not in numbers:
                numbers[_same(url)] = new = n if n not in gathered else max(gathered) + 1
                gathered[new] = (rest.lstrip("* :"), url)
            change[n] = numbers[_same(url)]
        changes.append(change)
    if not gathered:
        return answers, {}

    def renumber(m: re.Match, change: dict[int, int]) -> str:
        if not m[1]:                                      # 코드
            return m[0]
        cited = [int(n) for n in m[1].split(",")]
        known = ", ".join(str(change[n]) for n in cited if n in change)
        other = ", ".join(str(n) for n in cited if n not in change)      # 주소를 모르는 번호 : 다른 답변의 페이지로 이어지지 않게 괄호를 바꾼다
        return (f"[{known}]" if known else "") + (f"({other})" if other else "")

    return [CODE_OR_CITED.sub(lambda m, c=change: renumber(m, c), _cut_list(answer)) for answer, change in zip(answers, changes)], gathered


def add_list(content: str, pages: dict[int, tuple[str, str]]) -> str:
    """파일에 담을 글 끝에 출처를 모두 붙인다.

    Args:
        content: 모델이 쓴 글 (마크다운).
        pages: gather 가 모은 출처.

    Returns:
        출처 목록을 붙인 글. 모델이 끝에 쓴 목록은 이것으로 바꾼다.
    """
    if not pages:
        return content
    content = _cut_list(content)
    renumbered = any(n not in pages or _same(pages[n][1]) != _same(url) for n, (_, url) in listed_pages(content).items())
    rows = [f"- {rest}" if renumbered else f"- [{n}] {rest}" for n, (rest, _) in sorted(pages.items())]      # 모델이 번호를 새로 매겼으면 번호 없이
    return content + "\n\n**출처**\n\n" + "\n".join(rows)


def _places(text: str) -> dict[int, list[set[str]]]:
    """본문의 출처 번호마다, 번호가 나온 자리들의 바로 앞 낱말을 모은다."""
    places: dict[int, list[set[str]]] = {}
    for m in CITED.finditer(text):
        before = CITED.sub("", text[max(m.start() - 2 * BEFORE, 0):m.start()].rsplit("\n", 1)[-1])[-BEFORE:]
        words = set(re.findall(r"\w+", before.lower()))
        for number in map(int, m[1].split(",")):
            found = places.setdefault(number, [])
            if words and len(found) < PLACES:             # 목록의 줄처럼 앞에 글이 없는 자리는 견줄 수 없다
                found.append(words)
    return places


def _alike(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b)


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
        lines = self._missing_lines(answer)
        return "\n\n**출처**\n\n" + "\n".join(lines[n] for n in sorted(lines)) if lines else ""

    def _missing_lines(self, answer: str) -> dict[int, str]:
        text = CODE.sub("", answer)
        cited = dict.fromkeys(int(n) for group in CITED.findall(text) for n in group.split(","))
        listed = {int(n): url for n, url in LISTED.findall(text)}
        if any(not (0 < n <= len(self.pages) and _same(self.pages[n - 1][1]) in url) for n, url in listed.items()):
            return {}                                     # 모델이 번호를 새로 매겨 목록을 썼다 → 우리 번호와 섞으면 틀린 주소가 된다
        return {n: _line(n, *self.pages[n - 1]) for n in cited if n not in listed and 0 < n <= len(self.pages)}

    def file_list(self, content: str, answers: list[str]) -> str:
        """파일에 담을 글에 붙일 출처 목록을 만든다.

        이번에 찾은 페이지뿐 아니라, 앞 답변에서 옮겨 온 번호의 주소도 그 답변의 출처 목록에서 찾는다.
        번호는 답변마다 [1] 부터라서 같은 번호가 다른 페이지일 수 있다 → 번호 앞의 글이 닮은 답변의 것을 쓰고,
        가릴 수 없으면 붙이지 않는다 (틀린 주소보다 링크가 없는 편이 낫다).

        Args:
            content: 파일에 담을 글 (마크다운).
            answers: 앞의 답변들.

        Returns:
            글 뒤에 붙일 목록. 붙일 것이 없으면 빈 글.
        """
        lines, listed = self._missing_lines(content), listed_pages(content)
        earlier = [(pages, _places(CODE.sub("", a))) for a in answers if (pages := listed_pages(a))]
        for n, places in _places(CODE.sub("", content)).items() if earlier else ():
            if n in listed:
                continue
            same_number = [(pages[n], there.get(n, [])) for pages, there in earlier if n in pages]
            found, unknown = {}, 0                        # 찾은 {주소: 목록에 적을 글}, 어느 답변에도 없는 자리의 수
            for here in places:
                score, page = max(((_alike(here, there), page) for page, all_there in same_number for there in all_there),
                                  key=lambda x: x[0], default=(0, None))
                if score >= ALIKE:
                    found[_same(page[1])] = page[0]
                else:
                    unknown += 1
            if not found and n not in lines:              # 고쳐 쓴 글 : 그 번호의 페이지가 하나뿐이면 그것이다
                found = {_same(url): rest for (rest, url), _ in same_number}
            elif found and unknown and n in lines:        # 이번에 찾은 것과 앞 답변의 것이 한 번호에 섞였다
                found = {}
                del lines[n]
            if len(found) == 1:
                lines[n] = f"- [{n}] {next(iter(found.values()))}"
            elif found:
                lines.pop(n, None)
        if lines:
            return "\n\n**출처**\n\n" + "\n".join(lines[n] for n in sorted(lines))
        if listed or LIST_TITLE.search(content) or CITED.search(CODE.sub("", content)):
            return ""
        return self._origin_list(content, answers) or self.visited_list(content)      # 번호를 모두 빼고 옮긴 글

    @staticmethod
    def _origin_list(content: str, answers: list[str]) -> str:
        """번호 없이 옮긴 글이 어느 답변들에서 왔는지 낱말로 찾아, 그 출처를 모은 목록을 만든다 (못 찾으면 빈 글)."""
        def words(text: str) -> set[str]:
            return set(re.findall(r"\w{2,}", re.sub(URL, "", text).lower()))

        here = words(content)
        used = [a for a in answers if (there := words(_cut_list(a))) and here
                and len(here & there) / min(len(here), len(there)) >= ALIKE]      # 답변 하나를 줄였거나, 여러 답변을 합쳤거나
        return add_list("", gather(used)[1])

    def visited_list(self, answer: str) -> str:
        """웹에서 찾고도 주소를 하나도 쓰지 않은 답에 붙일, 찾아본 페이지 목록을 만든다.

        읽은 페이지를 적고, 없으면 검색 결과의 앞쪽을 적는다.
        """
        if not self.pages or re.search(r"https?://", answer):
            return ""
        numbers = list(dict.fromkeys(self.read)) or range(1, len(self.pages) + 1)
        return "\n\n**찾아본 페이지**\n\n" + "\n".join(_line(n, *self.pages[n - 1]) for n in numbers[:VISITED_SHOWN])
