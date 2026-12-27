"""chatbot/tool_result.py : 도구 결과를 모델에 넘길 글로 바꾸기."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from mcp_types import TextContent

from chatbot import tool_result
from chatbot.tool_result import AGENT, UPLOAD, convert_result


class LongResultTest(unittest.IsolatedAsyncioTestCase):
    async def test_file_names_survive_a_long_text(self):
        async def convert_block(_client, block, out, _user):
            out.files = [{"name": "저장된이름.pdf", "original": "보고서.pdf", "size": 1}]
            return block.text

        result = SimpleNamespace(content=[TextContent(type="text", text="가" * (AGENT.max_tool_chars + 5))], is_error=False, structured_content=None)
        with patch.object(tool_result, "convert_block", convert_block):
            text = (await convert_result(None, result, "g-1")).text
        self.assertIn("…(이하 5자 생략)", text)
        self.assertTrue(text.endswith(f"{UPLOAD.attach_mark}\n- 저장된이름.pdf  (원래 이름: 보고서.pdf)"))


if __name__ == "__main__":
    unittest.main()
