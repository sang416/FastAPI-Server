"""
웹 페이지 하나를 읽어 글로 바꾼다 (mcp_servers/web.py 의 read_page 가 쓴다)

누구나 로그인하는 사이트라서, 모델이 주는 주소를 그대로 열면 안 된다.
  · http · https, 기본 포트(80 · 443)만
  · 이름을 조회한 IP 가 모두 '인터넷 공인 주소'일 때만 (집 안 공유기 · 이 컴퓨터의 Ollama · DB 를 막는다)
  · 확인한 그 IP 로 접속한다 (확인한 뒤에 주소를 바꿔치기하는 것을 막는다)
  · 다른 주소로 넘기면(redirect) 그 주소도 같은 검사를 거친다
"""

import ipaddress
import re
import socket
import time
from urllib.parse import urljoin

import httpx
from lxml import etree, html

from mcp_servers.common import ToolError

MAX_BYTES = 3 * 1024 * 1024
MAX_SECONDS = 30
MAX_REDIRECTS = 5
PORTS = {"http": 80, "https": 443}
USER_AGENT = "Mozilla/5.0 (compatible; HomeChatbot/1.0)"
BLOCK_TAGS = ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table", "pre", "blockquote")


def public_ip(host: str, port: int) -> str:
    """host 의 IP 하나. 공인 주소가 아닌 것이 하나라도 섞여 있으면 거절한다."""
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (socket.gaierror, UnicodeError):
        raise ToolError(f"'{host}' 주소를 찾을 수 없습니다.")
    for text in found:
        ip = ipaddress.ip_address(text.split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast:
            raise ToolError("인터넷에 공개된 주소만 읽을 수 있습니다 (이 컴퓨터 · 내부망 주소는 막혀 있습니다).")
    return sorted(found, key=lambda a: ":" in a)[0]          # IPv4 먼저


def check_url(url: str) -> tuple[httpx.URL, str]:
    """주소를 검사해 (주소, 접속할 IP) 를 돌려준다."""
    try:
        target = httpx.URL(url.strip())
    except (httpx.InvalidURL, ValueError):
        raise ToolError("주소 형식이 올바르지 않습니다.")
    if target.scheme not in PORTS or not target.host:
        raise ToolError("http:// 또는 https:// 로 시작하는 주소만 읽을 수 있습니다.")
    if target.userinfo or target.port not in (None, PORTS[target.scheme]):
        raise ToolError("아이디 · 비밀번호나 다른 포트 번호가 붙은 주소는 읽지 않습니다.")
    return target, public_ip(target.host, PORTS[target.scheme])


def download(url: str) -> tuple[str, str, bytes, str | None]:
    """(최종 주소, 내용 종류, 본문, charset)."""
    started = time.monotonic()
    with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
        for _ in range(MAX_REDIRECTS + 1):
            target, ip = check_url(url)
            request = client.build_request(
                "GET", target.copy_with(host=ip), headers={"Host": target.netloc.decode(), "User-Agent": USER_AGENT},
                extensions={"sni_hostname": target.host})
            response = client.send(request, stream=True)
            try:
                if response.is_redirect:
                    url = urljoin(str(target), response.headers.get("location", ""))
                    continue
                if response.status_code != 200:
                    raise ToolError(f"페이지를 받지 못했습니다 (HTTP {response.status_code}).")
                kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if not (kind.startswith("text/") or kind.endswith(("json", "xml")) or not kind):
                    raise ToolError(f"글이 아닌 내용은 읽지 못합니다 ({kind}).")
                body = bytearray()
                for piece in response.iter_bytes():
                    body += piece
                    if len(body) > MAX_BYTES or time.monotonic() - started > MAX_SECONDS:
                        break                                 # 앞부분만 쓴다
                return str(target), kind, bytes(body[:MAX_BYTES]), response.charset_encoding
            finally:
                response.close()
    raise ToolError("다른 주소로 넘기는 일이 너무 많습니다.")


def decode(body: bytes, charset: str | None) -> str:
    """서버가 알려 준 charset → 문서의 meta → UTF-8 → cp949(옛 한글 페이지)."""
    meta = re.search(rb"""<meta[^>]+charset=["']?([\w-]+)""", body[:4096], re.IGNORECASE)
    for encoding in (charset, meta and meta.group(1).decode(), "utf-8"):
        if not encoding:
            continue
        if encoding.lower() in ("euc-kr", "ks_c_5601-1987"):
            encoding = "cp949"
        try:
            return body.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("cp949", errors="replace")


def html_to_text(source: str) -> tuple[str, str]:
    """HTML → (제목, 본문 글). 메뉴 · 스크립트 같은 것은 뺀다."""
    try:
        root = html.document_fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", source))
    except (etree.ParserError, ValueError):
        return "", ""
    title = " ".join((root.findtext(".//title") or "").split())
    etree.strip_elements(root, "script", "style", "noscript", "template", "svg", "iframe", "nav", "footer", "aside",
                         "form", "head", etree.Comment, with_tail=False)
    main = next(iter(root.xpath("//article | //main")), None)
    if main is None or len(main.text_content().strip()) < 200:      # 본문 태그가 없거나 비어 있으면 전체
        main = root
    for element in main.iter(*BLOCK_TAGS):
        element.tail = "\n" + (element.tail or "")
    lines = (" ".join(line.split()) for line in main.text_content().split("\n"))
    return title, "\n".join(line for line in lines if line)


def read(url: str) -> tuple[str, str, str]:
    """(최종 주소, 제목, 글)."""
    try:
        final, kind, body, charset = download(url)
    except httpx.HTTPError as e:
        raise ToolError(f"페이지에 접속하지 못했습니다: {type(e).__name__}")
    source = decode(body, charset)
    if "html" in kind or (not kind and "<html" in source[:2000].lower()):
        return final, *html_to_text(source)
    return final, "", source
