"""틀린 수식 고치기 (chatbot/latex.py)."""

import re
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from chatbot import latex
from chatbot.latex import KNOWN, TEXT_SYMBOLS, fix_aliases, fix_math, macros, unknown_commands


class FindTest(unittest.TestCase):
    def test_unknown_commands(self):
        self.assertEqual(unknown_commands(r"\frac{a}{b} + \foo + \mathbb{R} + \bar{x} \foo"), ["foo"])
        self.assertEqual(unknown_commands(r"a \\ b \\c"), [])                  # \\ 는 줄바꿈이지 명령이 아니다
        self.assertEqual(unknown_commands(r"\mathF_p"), [])                    # 오타 표에 있는 것은 바꾸면 된다
        self.assertEqual(unknown_commands(r"\RR", {"RR"}), [])                 # 답변에서 직접 만든 명령

    def test_defined_names(self):
        self.assertEqual(latex.defined_names(r"\newcommand{\RR}{\mathbb{R}} \def\eps{\varepsilon} \let\phi\varphi"),
                         {"RR", "eps", "phi"})

    def test_aliases(self):
        text = r"체 $\mathF_p$ 와 $$\mathbbR^n \to \mathcalO$$ 그리고 코드 `\mathF` 와 글 \mathF"
        self.assertEqual(fix_aliases(text),
                         r"체 $\mathbb{F}_p$ 와 $$\mathbb{R}^n \to \mathcal{O}$$ 그리고 코드 `\mathF` 와 글 \mathF")
        self.assertEqual(macros()["\\mathF"], "\\mathbb{F}")
        self.assertEqual(macros()["\\cdotp"], "\\TextOrMath{$⋅$}{⋅}")               # \\text{N·s} 의 · 를 KaTeX 가 \\cdotp 로 바꾼다
        self.assertLessEqual(set(TEXT_SYMBOLS), KNOWN)
        self.assertEqual(fix_aliases(r"$\text{N·s} \cdot 2$"), r"$\text{N·s} \cdot 2$")   # 답변 글은 바꾸지 않는다
        self.assertNotIn("\\mathbb", macros())                                  # 원래 있는 명령은 건드리지 않는다

    def test_percent(self):
        """% 는 LaTeX 에서 주석이라 그 뒤가 사라진다."""
        for before, after in ((r"$$\approx 0.951 \text{ (95.1%)}$$", r"$$\approx 0.951 \text{ (95.1\%)}$$"), ("비율 $x = 5%$", r"비율 $x = 5\%$"),
                              (r"$5\%$", r"$5\%$"), (r"$$a \\% b$$", r"$$a \\\% b$$"), ("`$5%$` 와 글 95%", "`$5%$` 와 글 95%")):
            self.assertEqual(fix_aliases(before), after)
            self.assertEqual(fix_aliases(after), after)                         # 두 번 고쳐도 같다

    def test_known_list_has_common_commands(self):
        for name in ("frac", "mathbb", "operatorname", "begin", "text", "tilde", "sqrt", "cr", "R", "N", "Z"):
            self.assertIn(name, latex.KNOWN)
        self.assertNotIn("mathF", latex.KNOWN)


class MathRuleTest(unittest.TestCase):
    def found(self, text):
        return [next(g for g in m.groups() if g is not None) for m in latex.MATH.finditer(text)]

    def test_money_is_not_math(self):
        for text in ("가격은 $5~$10 입니다", "월 $20, 연 $200", "$20(약 2만 원)에서 $30(약 3만 원)", "$5/$10/$15"):
            self.assertEqual(self.found(text), [], text)
        self.assertEqual(self.found("$5~$10 이고 $x^2$ 와 $2$는 $$a$$ \\(b\\)"), ["x^2", "2", "a", "b"])

    def test_screen_uses_the_same_rule(self):
        script = (Path(__file__).resolve().parent.parent / "static/js/markdown.js").read_text(encoding="utf-8")
        self.assertIn(f"/{latex.MATH.pattern}/g", script)


class FixTest(unittest.IsolatedAsyncioTestCase):
    async def fix(self, answer, replies):
        ask = AsyncMock(side_effect=replies)
        with patch("chatbot.latex.ollama.ask", ask):
            return await fix_math(None, "m", answer), ask

    async def test_nothing_to_fix_does_not_call_model(self):
        for answer in ("수식 없음", r"$\frac{1}{2}$ 와 $\mathF_p$", "```\n$\\foo$\n```"):
            fixed, ask = await self.fix(answer, [])
            ask.assert_not_called()
        self.assertEqual(fixed, "```\n$\\foo$\n```")
        self.assertEqual((await self.fix(r"$\mathF_p$", []))[0], r"$\mathbb{F}_p$")
        self.assertEqual((await self.fix("$5%$", []))[0], r"$5\%$")               # \\ 가 하나도 없는 답

    async def test_model_fixes_only_bad_formulas(self):
        answer = "앞 $\\frac{1}{2}$ 가운데 $$\n\\foo{x} + 1\n$$ 뒤 $\\barr{y}$"
        fixed, ask = await self.fix(answer, ["```latex\n\\bar{x} + 1\n```", "$\\bar{y}$"])
        self.assertEqual(fixed, "앞 $\\frac{1}{2}$ 가운데 $$\n\\bar{x} + 1\n$$ 뒤 $\\bar{y}$")
        self.assertEqual(ask.await_count, 2)
        self.assertIn("\\foo", ask.await_args_list[0].args[2][1]["content"])

    async def test_bad_fix_keeps_original(self):
        answer = r"$\foo{x}$ 와 $\barr{y}$"
        for replies in (["\\baz{x}", "아주 길게 늘어놓은 설명입니다. 이 수식은 다음과 같이 고칠 수 있습니다: \\bar{y}"],
                        [httpx.ConnectError("끊김")]):
            fixed, _ = await self.fix(answer, replies)
            self.assertEqual(fixed, answer)


class KatexVersionTest(unittest.TestCase):
    def test_same_version_everywhere(self):
        """KaTeX 버전은 여러 파일에 적혀 있다. 하나만 올리면 화면 · 공유 · 내려받은 파일의 수식이 달라지거나 막힌다."""
        root = Path(__file__).resolve().parent.parent
        found = {name: set(re.findall(r"katex@([\d.]+)", (root / name).read_text(encoding="utf-8")))
                 for name in ("static/index.html", "static/public/share.html", "chatbot/history.py", "mcp_servers/files.py")}
        found["chatbot/katex_commands.txt"] = set(re.findall(
            r"^# KaTeX ([\d.]+)", (root / "chatbot/katex_commands.txt").read_text(encoding="utf-8")))
        version = found["static/index.html"]
        self.assertEqual(len(version), 1, found)
        for name, versions in found.items():
            self.assertEqual(versions, version, f"{name} 의 KaTeX 버전이 다릅니다: {found}")


if __name__ == "__main__":
    unittest.main()
