"""화면이 쓰는 외부 라이브러리를 npm 에서 받아 static/vendor/ 에 둔다 (서버가 쓰는 코드가 아니라 손으로 돌리는 도구).

  python -m chatbot.vendor          받아서 static/vendor/ 를 새로 만든다
  python -m chatbot.vendor check    static/vendor/ 가 npm 의 파일과 같은지 보기만 한다

다른 곳(CDN)의 스크립트를 그대로 부르면, 그곳이 변조됐을 때 소유자의 화면에서 남의 코드가 실행된다.
그래서 파일을 직접 두고, 화면의 보안 정책(agent_main.py 의 CHAT_POLICY, history.py 의 SHARE_POLICY)이 이 서버의 스크립트만 실행하게 한다.

버전 올리기
  ① PACKAGES 의 버전과 검사값을 바꾼다 (https://registry.npmjs.org/이름/버전 의 dist.integrity).
     딸린 패키지가 늘었으면 '목록에 없는 패키지' 오류가 이름을 알려 준다
  ② 이 도구를 돌린다
  ③ 버전이 적힌 주소를 고친다 : static/index.html · static/public/share.html · static/js/local.js
  ④ KaTeX 는 mcp_servers/files.py 와 chatbot/katex_commands.txt 도 같이 고친다
"""

import base64
import hashlib
import io
import json
import posixpath
import re
import shutil
import sys
import tarfile

import httpx

from config import BASE_DIR

VENDOR_DIR = BASE_DIR / "static" / "vendor"
REGISTRY = "https://registry.npmjs.org"

# 이름@버전 → npm 이 알려 준 검사값 (받은 파일이 이것과 다르면 멈춘다)
PACKAGES = {
    "katex@0.16.11": "sha512-RQrI8rlHY92OLf3rho/Ts8i/XvjgguEjOkO1BEXcU3N8BqPpSzBNwV/G0Ukr+P/l3ivvJUE/Fa/CwbS6HesGNQ==",
    "marked@12.0.2": "sha512-qXUm7e/YKFoqFPYPa3Ukg9xlI5cyAtGmyEIzMfW//m6kXwCy2Ps9DYf5ioijFKQ8qyuscrHoY04iJGctu2Kg0Q==",
    "dompurify@3.1.6": "sha512-cTOAhc36AalkjtBpfG6O8JimdTMWNXjiePT2xQH/ppBGi/4uIpmj8eKyIkMJErXWARyINV/sB38yf8JCLF5pbQ==",
    # 코드 색칠 (Shiki 와 딸린 것)
    "@shikijs/core@4.8.3": "sha512-gMEJ06JRc3ENitcN/z47h/G1FhgqYmQx9CR67ByAfLW4sUXeXkMDW25N/BPSo/IhQKZpXN2ZtQ2V3JzYr8upSw==",
    "@shikijs/types@4.8.3": "sha512-VpkobmbZgIelQbgGlfK/l9F64d671VQTA3OT9yrtyQFGABVEo2B0QJ/kKDnCjGk7CpZWOqBhodAxDP7FGFLM8Q==",
    "@shikijs/primitive@4.8.3": "sha512-3Hi50hRKxU4sZ90gIxTJB1WCKnYQgt8C28Q9Hmaj6smutqXd7Wk0Woo1xqOBVNsMYTz4EXoI3cOrjzein1emcw==",
    "@shikijs/vscode-textmate@10.1.0": "sha512-cVBuhDQjBZaNMTwBquYfPydrUP+E3hE6oYGasx8h6ZrODIM7/r+gxLDXdd66oszbrggZHEntdE6j+5gYIVyMWQ==",
    "@shikijs/engine-javascript@4.8.3": "sha512-5vdQ1gJ8AUwMk7XHTQ0OcyxT2NhRtHTOdk/NvwEm/D28ql5bXs0toBTr6J1178rwfslWiXnA0oCNdaZEOJro6Q==",
    "@shikijs/themes@4.8.3": "sha512-ayFNX3UPqrLTDnRh2uXZ3y4lFTUL0fsNOzvRkqtBrxyvYqaCoXNpP5p2uSHVyVw6BL2xbke4Zv1HPIIA4j+LHA==",
    "@shikijs/langs@4.8.3": "sha512-YEcDgTu20OfqOQrSyhSs/3Q8fIUigr0H7K4csxuXAsvKV6qzPPNBdj9imCSkIRjOAhw7hBGXsI6048y4BYmhcg==",
    "hast-util-to-html@9.0.7": "sha512-HYNDA3qdnzUPitY/LcQm1nWs8z0cWFNH1Nz09jdI/tXifAqF7h3+jrLl4S/b9Mi4VSjn0Dsn54ctuTV6zhBthA==",
    "html-void-elements@3.0.0": "sha512-bEqo66MRXsUGxWHV5IP0PUiAWwoEjba4VCzg0LjFJBpchPaTfyfCKTG6bc5F8ucKec3q5y6qOdGyYTSBEvhCrg==",
    "property-information@7.2.0": "sha512-IAtzIB6sUiWaJYrX9smp3V46pBGbBeLFRGdh25kg1334VcBlD8HzhPeNIWQH9zhGmo2itIe25EHt9dQP7G5hmg==",
    "zwitch@2.0.4": "sha512-bXE4cR/kVZhKZX/RjPEflHaKVhUVl85noU3v6b8apfQEc1x4A+zBxjZ4lN8LqGd6WZ3dl98pY4o717VFmoPp+A==",
    "stringify-entities@4.0.4": "sha512-IwfBptatlO+QCJUo19AqvrPNqlVMpW9YEL2LIVY+Rpv2qsjCGxaDLNRgeGsQWJhfItebuJhsGSLjaBbNSQ+ieg==",
    "character-entities-legacy@3.0.0": "sha512-RpPp0asT/6ufRm//AJVwpViZbGM/MkjQFxJccQRHmISF/22NBtsHqAWmL+/pmkPWoIUJdWyeVleTl1wydHATVQ==",
    "character-entities-html4@2.1.0": "sha512-1v7fgQRj6hnSwFpq1Eu0ynr/CDEw0rXo2B61qXrLNdHZmPKgb7fqS1a2JwF0rISo9q77jDI8VMEHoApn8qDoZA==",
    "ccount@2.0.1": "sha512-eyrF0jiFpY+3drT6383f1qhkbGsLSifNAjA61IUjZjmLCWjItY6LB9ft9YhoDgwfmclB2zhu51Lc7+95b8NRAg==",
    "comma-separated-tokens@2.0.3": "sha512-Fu4hJdvzeylCfQPp9SGWidpzrMs7tTrlu6Vb8XGaRGck8QSNZJJp538Wrb60Lax4fPwR64ViY468OIUTbRlGZg==",
    "space-separated-tokens@2.0.2": "sha512-PEGlAwrG8yXGXRjW32fGbg66JAlOAwbObuqVoJpv/mRgoWDQfgH1wDPvtzWyUSNAXBGSk8h755YDbbcEy3SH2Q==",
    "hast-util-whitespace@3.0.0": "sha512-88JUN06ipLwsnv+dVn+OIYOvAuvBMy/Qoi6O7mQHxdPXpjy+Cd6xRkWwux7DKO+4sYILtLBRIKgsdpS2gQc7qw==",
    "oniguruma-to-es@4.3.6": "sha512-csuQ9x3Yr0cEIs/Zgx/OEt9iBw9vqIunAPQkx19R/fiMq2oGVTgcMqO/V3Ybqefr1TBvosI6jU539ksaBULJyA==",
    "oniguruma-parser@0.12.2": "sha512-6HVa5oIrgMC6aA6WF6XyyqbhRPJrKR02L20+2+zpDtO5QAzGHAUGw5TKQvwi5vctNnRHkJYmjAhRVQF2EKdTQw==",
    "regex@6.1.0": "sha512-6VwtthbV4o/7+OaAF9I5L5V3llLEsoPyq9P1JVXkedTP33c7MfCG0/5NOPcSJn0TzXcG9YUrR0gQSWioew3LDg==",
    "regex-utilities@2.3.0": "sha512-8VhliFJAWRaUiVvREIiW2NXXTmHs4vMNnSzuJVhscgmGav3g9VDxLrQndI3dZZVVdp0ZO/5v0xmX516/7M9cng==",
    "regex-recursion@6.0.2": "sha512-0YCaSCq2VRIebiaUviZNs0cBz1kg5kVS2UKUfNIx8YVs1cN3AV7NTctO5FOKBA+UT2BPJIWZauYHPqJODG50cg==",
}

# 화면이 바로 부르는 파일 (패키지 이름, 정규식). 이 파일들이 import 하는 것은 알아서 따라간다.  언어는 static/js/local.js 의 CODE_LANGS
WANTED = [
    ("katex", r"dist/katex\.min\.(js|css)|dist/fonts/.+\.woff2"),      # 요즘 브라우저는 글꼴 중 woff2 만 받는다
    ("marked", r"marked\.min\.js"),
    ("dompurify", r"dist/purify\.min\.js"),
    ("@shikijs/core", r"dist/index\.mjs"),
    ("@shikijs/engine-javascript", r"dist/index\.mjs"),
    ("@shikijs/themes", r"dist/dark-plus\.mjs"),
    ("@shikijs/langs", r"dist/(python|html|css|javascript|json|markdown)\.mjs"),
]

# import … from "주소" · export … from "주소" · import "주소"
IMPORT = re.compile(r"""((?:^|[;}\n])\s*(?:import|export)\b(?:[^'"();]*?\bfrom)?\s*)(["'])([^"'\n]+)\2""")


class Package:
    """npm 패키지 하나 (압축을 풀지 않고 메모리에서 읽는다)."""

    def __init__(self, client: httpx.Client, spec: str, integrity: str) -> None:
        self.spec = spec
        self.name, version = spec.rsplit("@", 1)
        data = client.get(f"{REGISTRY}/{self.name}/-/{self.name.split('/')[-1]}-{version}.tgz").raise_for_status().content
        if "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode() != integrity:
            raise SystemExit(f"{spec}: 받은 파일이 검사값과 다릅니다. 아무것도 바꾸지 않았습니다.")
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            self.files = {m.name.split("/", 1)[1]: tar.extractfile(m).read() for m in tar if m.isfile()}
        self.info = json.loads(self.files["package.json"])

    def entry(self, sub: str) -> str:
        """import "이름/sub" 가 가리키는 파일 (package.json 의 exports)."""
        found = self.info.get("exports") or self.info.get("main") or "index.js"
        if isinstance(found, dict):
            found = found["./" + sub if sub else "."]
        while isinstance(found, dict):                    # 쓰는 곳에 따라 나뉜 것 : 브라우저의 import 를 고른다
            found = found.get("import") or found["default"]
        return posixpath.normpath(found)


def build() -> dict[str, bytes]:
    """static/vendor/ 에 들어갈 파일을 만든다.

    파일은 npm 의 것 그대로이고, import 의 패키지 이름만 브라우저가 찾을 수 있는 상대 경로로 바꾼다.

    Returns:
        경로 → 내용.
    """
    with httpx.Client(timeout=60, follow_redirects=True) as client:
        packages = {p.name: p for p in (Package(client, *item) for item in PACKAGES.items())}
    todo = [(packages[name], path) for name, pattern in WANTED
            for path in packages[name].files if re.fullmatch(pattern, path)]
    out: dict[str, bytes] = {}
    used = set()
    while todo:
        package, path = todo.pop()
        place = f"{package.spec}/{path}"
        if place in out:
            continue
        used.add(package.name)
        out[place] = package.files[path]
        if not path.endswith((".js", ".mjs")) or path.endswith(".min.js"):
            continue

        def local(match: re.Match) -> str:
            head, quote, target = match.groups()
            if target.startswith("."):
                owner, file = package, posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
            else:
                parts = target.split("/")
                cut = 2 if target.startswith("@") else 1
                owner = packages.get("/".join(parts[:cut]))
                if owner is None:
                    raise SystemExit(f"{place}: 목록에 없는 패키지를 부릅니다: {target}")
                file = owner.entry("/".join(parts[cut:]))
                target = posixpath.relpath(f"{owner.spec}/{file}", posixpath.dirname(place))
            todo.append((owner, file))
            return f"{head}{quote}{target}{quote}"

        out[place] = IMPORT.sub(local, out[place].decode()).encode()

    if unused := set(packages) - used:
        raise SystemExit(f"쓰지 않는 패키지입니다. PACKAGES 에서 빼 주세요: {', '.join(sorted(unused))}")
    for package in packages.values():
        out |= {f"{package.spec}/{path}": data for path, data in package.files.items()
                if re.fullmatch(r"licen[cs]e(\.\w+)?", path, re.IGNORECASE)}
    rows = "".join(f"{p.spec}  {p.info['license']}  {PACKAGES[p.spec]}\n" for p in packages.values())
    out["packages.txt"] = ("# chatbot/vendor.py 가 만든 폴더. 손으로 고치지 않는다.  이름@버전  라이선스  npm 검사값\n" + rows).encode()
    return out


def main() -> None:
    files = build()
    if sys.argv[1:] == ["check"]:
        have = {p.relative_to(VENDOR_DIR).as_posix(): p.read_bytes() for p in VENDOR_DIR.rglob("*")
                if p.is_file() and p.name != ".DS_Store"}
        wrong = sorted(name for name in files.keys() | have.keys() if files.get(name) != have.get(name))
        print("\n".join(["다른 파일:", *wrong]) if wrong else f"{len(files)}개 파일이 모두 npm 의 것과 같습니다.")
        sys.exit(bool(wrong))
    if VENDOR_DIR.exists():
        shutil.rmtree(VENDOR_DIR)
    for name, data in files.items():
        place = VENDOR_DIR / name
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(data)
    print(f"{len(files)}개 파일, {sum(map(len, files.values())):,}바이트를 {VENDOR_DIR} 에 두었습니다.")


if __name__ == "__main__":
    main()
