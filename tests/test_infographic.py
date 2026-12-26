"""인포그래픽 : 내용 검사 · 그래프 식 · 블록 그리기 · 성경 본문 채우기 · '/info' 흐름."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from mcp import Client
from mcp_types import ResourceLink, TextContent
from PIL import Image

from chatbot import agent
from chatbot.foreign import WORD, fix_words
from chatbot.mcp_hub import hub
from config import CONFIG, USER_META_KEY
from mcp_servers import infographic
from mcp_servers.infographic_draw import BACKGROUND, render
from mcp_servers.infographic_plot import _places, compute, formula_text, plot_svg
from mcp_servers.infographic_spec import EXAMPLES, TYPES, Section, parse_sections, read_spec
from tests.test_agent import AgentTest, say, use

ALL = [
    {"type": "timeline", "items": [{"label": "1950", "title": "가", "text": "**굵게** $x^2$"}, {"label": 1960, "title": "나"}]},
    {"type": "steps", "items": [{"label": "①", "title": "처음"}, "다음"]},
    {"type": "cycle", "items": ["봄", "여름", "가을", "겨울"]},
    {"type": "layers", "items": [{"title": "입력", "label": "(B, T)"}, {"title": "출력"}]},
    {"type": "tree", "items": [{"title": "이삭"}, {"title": "야곱", "parent": "이삭"}, {"title": "갑", "parent": "을"}, {"title": "을", "parent": "갑"}]},
    {"type": "compare", "items": [{"title": "A", "points": ["빠름"]}, {"title": "B", "plot": {"curves": ["y=x"]}}]},
    {"type": "cards", "items": [{"icon": "⚡", "title": "빠름"}]},
    {"type": "stats", "items": [{"value": 87, "label": "점"}]},
    {"type": "table", "header": ["가", "나"], "rows": [["1", "2"], ["3"]]},
    {"type": "chart", "kind": "pie", "labels": ["a", "b"], "values": [1, 3]},
]


def spec(*sections, **more):
    return read_spec(title="제목", sections=list(sections), **more)


class DrawTest(unittest.TestCase):
    def test_every_block_is_drawn(self):
        page = render(spec(*ALL), "끝")
        self.assertNotRegex(page, r"__[A-Z_]+__|MATHPH")
        for text in ('<b>굵게</b>', '<span class="math">x^2</span>', "야곱", ">갑<", ">을<", "75%", "87"):
            self.assertIn(text, page)
        self.assertNotIn("①", page)                             # 단계 번호는 한 번만

    def test_other_blocks(self):
        page = render(spec({"type": "formula", "latex": "$$\frac{a}{b}$$"}, {"type": "code", "code": "a <b\n  c"},
                           {"type": "quote", "text": "글", "source": "책"}, {"type": "callout", "text": "끝"},
                           {"type": "chart", "kind": "line", "labels": ["1", "2"], "series": [{"name": "A", "values": [1, 2]}]},
                           {"type": "plot", "plot": {"curves": ["x^2+y^2=1"], "points": [{"x": 1, "y": 0, "label": "점"}]}}), "")
        self.assertIn(r'<div class="math display">\frac{a}{b}</div>', page)      # JSON 에서 깨진 \f 를 되돌린다
        self.assertIn("<pre>a &lt;b\n  c</pre>", page)

    def test_tree_and_small_marks(self):
        page = render(spec({"type": "tree", "items": [{"title": "이삭 (사라의 아들)"}, {"title": "야곱", "parent": "이삭"}]},
                           {"type": "callout", "text": "log_{0.5} x, ord_{s=1} L, c_p, a^y, x^10 그리고 `a_b` my_name"}), "")
        self.assertRegex(page, r"사라의 아들\)</h3></div><ul><li>.*야곱")
        self.assertIn("log<sub>0.5</sub> x, ord<sub>s=1</sub> L, c<sub>p</sub>, a<sup>y</sup>, x<sup>10</sup> 그리고 <code>a_b</code> my_name", page)

    def test_text_cannot_become_html(self):
        page = render(spec({"type": "cards", "items": [{"title": "<img src=x onerror=1>", "text": "<script>x</script>", "icon": "<em>"}]},
                           {"type": "chart", "labels": ["<i>"], "values": [1], "unit": "<u>"},
                           {"type": "plot", "plot": {"curves": ["y = x"], "points": [[0, 0, "<s>"]]}}, theme="red;}</style><script>"), "")
        for bad in ("<img", "<script>x", "<em>", "<i>", "<u>", "<s>"):
            self.assertNotIn(bad, page)

    def test_mistakes_are_explained_to_the_model(self):
        for section, word in (({"type": "map"}, "type"), ({"type": "steps"}, "items"), ({"type": "chart", "labels": ["a"], "values": [1, 2]}, "개수"),
                              ({"type": "plot", "plot": {"curves": ["y = foo(x)"]}}, "foo"), ({"type": "formula", "latex": r"\nothing{x}"}, "nothing"),
                              ({"type": "chart", "kind": "pie", "labels": ["a"], "values": [0]}, "pie")):
            with self.subTest(section), self.assertRaisesRegex(ValueError, word):
                spec(section)
        with self.assertRaisesRegex(ValueError, "너무 적습니다"):
            spec({"type": "callout", "text": "가"})
        with self.assertRaisesRegex(ValueError, "너무 많습니다"):
            spec({"type": "callout", "text": "가" * 13_000})

    def test_other_shapes_are_understood(self):
        for section in ({"compare": {"items": ["A", "B"]}}, {"type": "compare", "columns": [{"title": "A"}, {"title": "B"}]},
                        {"type": "compare", "left": {"title": "A"}, "right": {"title": "B"}}, {"compare": ["A", "B"]}):
            with self.subTest(section):
                self.assertEqual([i.title for i in spec(section).sections[0].items], ["A", "B"])

    def test_errors_name_the_field_that_has_to_be_filled(self):
        """'formula 에는 formula 이 있어야 합니다' 라고 잘못 알려 줘서 모델이 끝내 고치지 못한 일이 있었다."""
        for kind in TYPES:
            with self.subTest(kind):
                self.assertEqual(read_spec(title="", sections=[json.loads(EXAMPLES[kind]), {"type": "steps", "items": ["가"]}]).sections[0].type, kind)
                if kind != "callout":
                    with self.assertRaises(ValueError) as e:
                        spec({"type": kind}, {"type": "steps", "items": ["가"]})
                    self.assertIn(EXAMPLES[kind], str(e.exception))

    def test_other_names_are_understood(self):
        cases = [({"type": "formula", "formula": "E=mc^2"}, "latex", "E=mc^2"), ({"type": "formula", "text": r"\frac{a}{b} = 1"}, "latex", r"\frac{a}{b} = 1"),
                 ({"type": "equation", "content": "a"}, "latex", "a"), ({"type": "formula", "text": "그냥 설명"}, "type", "callout"),
                 ({"type": "formula", "items": [{"latex": "a"}, {"formula": "b"}]}, "type", "cards"), ({"type": "code", "content": "x"}, "code", "x"),
                 ({"type": "table", "columns": ["가"], "data": [["1"]]}, "header", ["가"]), ({"type": "table", "rows": [{"가": 1, "나": 2}]}, "header", ["가", "나"]),
                 ({"type": "chart", "data": [{"label": "a", "value": "1,200건"}]}, "values", [1200.0]), ({"type": "chart", "kind": "donut", "labels": ["a"], "values": ["30%"]}, "kind", "pie"),
                 ({"type": "flowchart", "steps": ["가"]}, "type", "steps"), ({"type": "banner", "text": "가"}, "type", "callout"), ({"type": "conclusion", "content": "끝"}, "text", "끝")]
        for section, name, want in cases:
            with self.subTest(section):
                self.assertEqual(getattr(spec(section, {"type": "steps", "items": ["가"]}).sections[0], name), want)
        plots = ({"curves": ["y=x"]}, "y=x", ["y=x"], {"functions": [{"label": "가", "expression": "y=x"}]})
        for plot in plots:
            self.assertEqual(spec({"type": "plot", "plot": plot}).sections[0].plot.curves, ["y=x"])
        self.assertEqual(spec({"type": "plot", "curves": ["y=x"], "x": [0, 1]}).sections[0].plot.x, (0, 1))
        render(spec({"type": "plot", "plot": {"curves": [], "points": [[1, 2, "점"]]}}), "")

    def test_broken_blocks_are_skipped_the_second_time(self):
        good, bad = {"type": "steps", "items": ["가"]}, {"type": "plot", "plot": {"curves": ["y = foo(x)"]}}
        with self.assertRaisesRegex(ValueError, "2번째 블록"):
            spec(good, bad)
        s = spec(good, bad, {"type": "formula", "latex": r"\nothing"}, 7, skip_broken=True)
        self.assertEqual(([x.type for x in s.sections], len(s._dropped)), (["steps"], 3))
        many = spec({"type": "steps", "items": ["가"] * 30}, {"type": "compare", "items": [{"title": "A", "plot": {"curves": ["?"]}}]}, *[good] * 20, skip_broken=True)
        self.assertEqual((len(many.sections), len(many.sections[0].items), many.sections[1].items[0].plot), (10, 14, None))
        with self.assertRaisesRegex(ValueError, "모양이 맞지"):
            spec({"type": "plot", "plot": {"curves": ["y=x"], "points": [1, 2]}}, good)
        for hopeless in ([bad], [], "글", None, [{}]):
            with self.subTest(hopeless), self.assertRaises(ValueError):
                read_spec(True, title="", sections=hopeless)

    def test_sections_written_as_text(self):
        self.assertEqual(parse_sections(r'[{"latex": "\sqrt{x}"}]'), [{"latex": r"\sqrt{x}"}])
        self.assertEqual(parse_sections('[{"type": "callout"}]}'), [{"type": "callout"}])
        self.assertEqual(parse_sections("""[{"type": "callout", "text": '가 "나"'}, ]"""), [{"type": "callout", "text": '가 "나"'}])
        self.assertEqual(parse_sections('[{"plot": {"points": [[Math.sqrt(4), 0, "점"]]}}]'), [{"plot": {"points": [[2.0, 0, "점"]]}}])
        self.assertEqual(parse_sections('[{"type": "a", "text": "}{"}, {"type": "b", "x": foo}, {"type": "c"}]'),
                         [{"type": "a", "text": "}{"}, {"unreadable": '{"type": "b", "x": foo}'}, {"type": "c"}])
        self.assertEqual(parse_sections("그냥 글"), "그냥 글")


class PlotTest(unittest.TestCase):
    def test_formulas(self):
        for text, want in (("2x^2 - 3(x+1)", 2 * 9 - 12), ("(x+1)(x-1)", 8), ("-x^2", -9), ("max(x, 5)", 5), ("2pi", 6.283185307179586), ("x(x-1)", 6),
                           (r"\frac{x}{2}", 1.5), (r"\log_2 x", 1.584962500721156), ("log2 x", 1.584962500721156), ("|x-5|", 2), ("sqrt(x+1)", 2), ("exp(-x^2)", 0.00012340980408667956), ("max(2x, x)", 6),
                           (r"\frac{1}{\sqrt{2\pi}} e^{-\frac{x^2}{2}}", 0.0044318484119380075), ("x e^x", 60.25661076956301), ("xsin(x)", 0.4233600241796016),
                           (r"\sin^2 x", 0.019914856674816989), (r"2\cos\left(x\right)", -1.9799849932008908), (r"$\sqrt{x+1}$", 2)):
            with self.subTest(text):
                self.assertAlmostEqual(float(compute(text, x=3.0)), want)

    def test_only_formulas_are_understood(self):
        for text in ("__import__('os')", "x.real", "open('a')", "[1]", "x if x else 1", "lambda: 1", "'a'*9", "sin", "1+" * 200 + "1", "(" * 150, ""):
            with self.subTest(text), self.assertRaises(ValueError):
                compute(text, x=1.0)
        self.assertEqual(float(compute("9^9^9^9")), float("inf"))       # 끝나지 않는 계산이 되지 않는다

    def test_elliptic_curve_has_two_parts_through_its_points(self):
        svg = plot_svg(["y^2 = x^3 - x"], (-2, 3), (-3, 3), [])
        self.assertEqual(svg.count("stroke-width=\"2.6\""), 2)
        self.assertGreater(plot_svg(["y = tan(x)"], (-4, 4), (-4, 4), []).count("stroke-width=\"2.6\""), 2)   # 끊긴 자리에서 나눈다

    def test_labels(self):
        self.assertEqual(formula_text("y = x^3 - 3*x"), "y = x<sup>3</sup> - 3x")
        self.assertEqual(formula_text(r"y = \frac{x}{2}"), r'<span class="math">y = \frac{x}{2}</span>')
        self.assertEqual(_places(["1970년", "2010", "2020"]), [0, 0.8, 1])
        self.assertEqual(_places(["1월", "2월", "3월"]), [0, 0.5, 1])


class ToolTest(unittest.IsolatedAsyncioTestCase):
    def test_verses(self):
        self.assertEqual(infographic.verses_text(["가" * 60, "나" * 40, "다"]), "가" * 60 + " " + "나" * 40 + " 다")
        self.assertEqual(infographic.verses_text(["가" * 200, "나"]), "가" * 200 + " …")

    async def test_bible_text_comes_from_the_db(self):
        s = spec({"type": "quote", "text": "지어낸 말", "source": "요 3:16"}, {"type": "cards", "items": [{"title": "가", "source": "요 3:17"}, {"title": "나", "source": "어느 책"}]})
        with patch.object(infographic, "bible_db", AsyncMock()), patch.object(infographic, "fetch_ref", AsyncMock(return_value=[{"text": "본문"}])):
            self.assertTrue(await infographic.fill_verses(s))
        self.assertEqual((s.sections[0].text, s.sections[0].source), ("본문", "요한복음 3:16"))
        self.assertEqual([i.source for i in s.sections[1].items], ["본문 **요한복음 3:17**", "어느 책"])
        self.assertIsInstance(s.sections[0], Section)

    async def test_picture_is_shortened_until_it_fits(self):
        s = spec(*[{"type": "steps", "items": [str(n)]} for n in range(4)])
        with patch.object(infographic, "screenshot", AsyncMock(side_effect=[infographic.TooTallError("길다"), infographic.TooTallError("길다"), b"png"])):
            self.assertEqual(await infographic.fit_picture(s, "", True), b"png")
        self.assertEqual((len(s.sections), len(s._dropped)), (2, 2))
        with patch.object(infographic, "screenshot", AsyncMock(side_effect=infographic.TooTallError("길다"))), self.assertRaises(infographic.TooTallError):
            await infographic.fit_picture(s, "", False)

    def test_trim(self):
        image = Image.new("RGB", (20, 400), BACKGROUND)
        image.putpixel((5, 100), (0, 0, 0))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        self.assertEqual(Image.open(io.BytesIO(infographic.trim(buffer.getvalue()))).size, (20, 101 + infographic.MARGIN * infographic.SCALE))
        with patch.object(CONFIG.tools.infographic, "max_height", 50), self.assertRaisesRegex(Exception, "한 장에"):
            infographic.trim(buffer.getvalue())

    async def test_picture_is_saved_for_its_user_and_old_ones_go(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(CONFIG.tools.files, "dir", tmp), patch.object(CONFIG.tools.files, "keep", 1), \
             patch.object(infographic, "screenshot", AsyncMock(return_value=b"png")):
            folder = Path(tmp, "users", "g-1")
            folder.mkdir(parents=True)
            (folder / "old.png").write_bytes(b"")
            (folder / "keep.html").write_bytes(b"")
            async with Client(infographic.mcp) as client:
                async def call(sections):
                    return await client.call_tool("create_infographic", {"title": "../그림", "sections": sections}, meta={USER_META_KEY: "g-1"})
                bad = await call([{"type": "map"}])
                good = await call(json.dumps(ALL[:1]))
            self.assertTrue(bad.is_error)
            self.assertEqual({f.name for f in folder.iterdir()}, {good.content[1].name, "keep.html"})


class InfoFlow(AgentTest):
    """'/info' · 스위치 · 낱말에 따라 도구가 보이고, 그리지 않으면 다시 시킨다."""
    TOOL = agent.INFO_TOOL

    def setUp(self):
        super().setUp()
        hub.clients["infographic"] = self.mcp
        hub.routes[self.TOOL] = ("infographic", "create_infographic")
        hub.tools.append({"type": "function", "function": {"name": self.TOOL, "description": "", "parameters": {}}})
        real = self.mcp.call_tool

        async def call_tool(name, args, meta=None):
            result = await real(name, args, meta)
            if name == "create_infographic":
                result.content = [TextContent(type="text", text="그림"), ResourceLink(type="resource_link", name="a.png", uri="download:///a.png")]
            return result
        self.mcp.call_tool = call_tool

    def system(self):
        return self.requests[0]["messages"][0]["content"]

    async def test_off_hides_the_tool(self):
        await self.ask(say("답"))
        self.assertNotIn(self.TOOL, self.tool_names(0))
        self.assertIn("/info", self.system())                    # 어떻게 켜는지는 알려 준다

    async def test_prefix_draws_and_is_remembered(self):
        events = await self.ask(use(self.TOOL), say("답"), question="/info 물의 순환")
        self.assertEqual(self.requests[0]["messages"][-1]["content"], "물의 순환")
        self.assertIn("[인포그래픽]", self.system())
        self.assertEqual([e["tool_result"]["downloads"] for e in events if "tool_result" in e], [["a.png"]])
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.pool.saved[0][2], "/info 물의 순환")
        self.assertEqual(json.loads(self.pool.saved[1][3])["downloads"], ["a.png"])

    async def test_answer_without_a_picture_is_drawn_afterwards(self):
        events = await self.ask(say("글만"), use(self.TOOL), switches={"infographic": True})
        self.assertIn("[답변]\n글만", self.requests[1]["messages"][-1]["content"])
        self.assertEqual(self.tool_names(1), [self.TOOL])
        self.assertEqual(self.mcp.calls, ["create_infographic"])
        self.assertEqual([k for e in events for k in e if k in ("content", "drawing", "tool_call", "tool_result", "notice")], ["content", "drawing", "tool_result"])
        self.assertEqual((self.pool.saved[1][2], json.loads(self.pool.saved[1][3])["downloads"]), ("글만", ["a.png"]))

    async def test_failed_pictures_are_tried_again_without_the_broken_blocks(self):
        real, seen = self.mcp.call_tool, []

        async def fail_first(name, args, meta=None):
            seen.append(args.get("skip_broken"))
            result = await real(name, args, meta)
            if len(seen) <= agent.DRAW_TRIES:
                result.is_error, result.content = True, [TextContent(type="text", text="틀림")]
            return result
        self.mcp.call_tool = fail_first
        events = await self.ask(*[use(self.TOOL)] * agent.DRAW_TRIES, say("답"), use(self.TOOL), question="/info 가")
        self.assertEqual(seen, [False] + [True] * agent.DRAW_TRIES)               # 모델이 다 실패해도 draw_answer 가 이어받는다
        self.assertNotIn(self.TOOL, self.tool_names(agent.DRAW_TRIES))
        self.assertFalse(any("notice" in e for e in events))
        self.assertEqual(json.loads(self.pool.saved[1][3])["downloads"], ["a.png"])

    async def test_answer_survives_when_drawing_breaks(self):
        broken = [{"error": "expected element type <function>"}]
        events = await self.ask(say("답"), broken, use(self.TOOL), question="/info 가")
        self.assertEqual((self.pool.saved[1][2], json.loads(self.pool.saved[1][3])["downloads"]), ("답", ["a.png"]))
        events = await self.ask(say("답"), broken, question="/info 가")
        self.assertTrue(any("그리지 못했습니다" in e.get("notice", "") for e in events))
        self.assertTrue(events[-1]["saved"])

    async def test_only_one_picture(self):
        await self.ask(use(self.TOOL), use(self.TOOL), say("답"), question="/info 가")
        self.assertNotIn(self.TOOL, self.tool_names(1))
        self.assertEqual(json.loads(self.pool.saved[1][3])["downloads"], ["a.png"])

    async def test_says_so_when_it_cannot_be_drawn(self):
        events = await self.ask(say("글만"), question="/info 가")
        self.assertEqual(len(self.requests), 1 + agent.DRAW_TRIES)
        self.assertTrue(any("그리지 못했습니다" in e.get("notice", "") for e in events))
        self.assertTrue(events[-1]["saved"])

    async def test_word_only_offers_the_tool(self):
        await self.ask(say("답"), question="이걸 인포그래픽으로 그려 줘")
        self.assertIn(self.TOOL, self.tool_names(0))
        self.assertNotIn("[인포그래픽]", self.system())
        self.assertEqual(len(self.requests), 1)

    async def test_prefix_alone_draws_this_conversation(self):
        turn = agent.AgentTurn(agent.ChatRequest(messages=[{"role": "user", "content": "가"}, {"role": "assistant", "content": "나"},
                                                           {"role": "user", "content": "/info"}]), None, "g-1")
        self.assertTrue(turn.must_draw)
        self.assertIn("이 대화에서", turn.conversation[-1]["content"])

    async def test_empty_and_unavailable(self):
        self.assertIn("error", (await self.ask(say("답"), question="/info"))[0])
        del hub.clients["infographic"]
        events = await self.ask(say("답"), question="/info 가")
        self.assertTrue(any("글로만" in e.get("notice", "") for e in events))
        self.assertEqual(len(self.requests), 1)

    async def test_last_steps_are_kept_for_drawing(self):
        steps = CONFIG.agent.max_steps
        await self.ask(*[use("docs__read_document")] * (steps - 3), use(self.TOOL), say("답"), question="/info 가")
        self.assertEqual(self.tool_names(steps - 3), [self.TOOL])


class WordsTest(unittest.IsolatedAsyncioTestCase):
    def test_suspicious_words(self):
        self.assertEqual(WORD.findall("3년 phục종속, 지원을 esperance, `async` main.py response_model 성City FastAPI가"), ["phục", "esperance", "City"])

    async def test_only_mixed_words_change(self):
        reply = json.dumps({"fixes": [{"word": "phục", "korean": "종속"}, {"word": "없던말", "korean": "가"}, {"word": "token", "korean": "x"}]})
        value = {"items": [{"title": "3년 phục종속", "text": "token 을 씁니다"}], "code": "phục 가"}
        with patch("chatbot.foreign.ollama.ask", AsyncMock(return_value=reply)) as ask:
            self.assertEqual(await fix_words(None, "m", value), {"items": [{"title": "3년 종속", "text": "token 을 씁니다"}], "code": "phục 가"})
            await fix_words(None, "m", {"title": "한국어만"})
        ask.assert_awaited_once()


del AgentTest                                    # 가져온 시험을 여기서 또 돌리지 않게


if __name__ == "__main__":
    unittest.main()
