"""pptx · xlsx 읽기 (mcp_servers/office.py) : 표 · 차트 수치 · 그림이 빠지지 않는지."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl
from openpyxl.chart import BarChart, Reference
from openpyxl.drawing.image import Image as XlsxImage
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

from mcp_servers import docs
from mcp_servers.office import pptx_content, to_model_image, xlsx_content


def png(color: str, size=(200, 120)) -> io.BytesIO:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    buf.seek(0)
    return buf


class OfficeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_pptx(self):
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        slide.shapes.title.text = "분기 보고"
        table = slide.shapes.add_table(2, 2, 0, Inches(2), Inches(4), Inches(1)).table
        for r, row in enumerate([("지점", "매출"), ("서울", "120")]):
            for c, value in enumerate(row):
                table.cell(r, c).text = value
        data = CategoryChartData()
        data.categories = ["1월", "2월"]
        data.add_series("매출", (10, 25.5))
        slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, 0, Inches(4), Inches(4), Inches(3), data)
        slide.shapes.add_picture(png("red"), 0, 0)
        slide.shapes.add_picture(png("red"), Inches(3), 0)           # 같은 그림
        slide.shapes.add_picture(png("blue", (16, 16)), 0, 0)        # 아이콘 크기
        slide.notes_slide.notes_text_frame.text = "메모입니다"
        deck.save(self.folder / "a.pptx")

        text, pictures = pptx_content(self.folder / "a.pptx")
        for part in ("[슬라이드 1]", "분기 보고", "| 서울 | 120 |", "| 항목 | 매출 |", "| 2월 | 25.5 |",
                     "[그림 1]", "그림 1번과 같은 그림", "[발표자 노트] 메모입니다"):
            self.assertIn(part, text)
        self.assertEqual(len(pictures), 1)

    def test_broken_picture_is_reported(self):
        with patch("sys.stderr", io.StringIO()) as log:
            note, images = docs._images([png("red").getvalue(), b"broken"], [1, 2])
        self.assertEqual(len(images), 1)
        self.assertIn("순서대로 그림 1번", note)
        self.assertIn("그림 2번은 읽을 수 없어", note)
        self.assertIn("그림 2번", log.getvalue())
        self.assertNotIn("읽을 수 없어", docs._images([png("red").getvalue()], [1])[0])

    def test_xlsx(self):
        book = openpyxl.Workbook()
        ws = book.active
        ws.title = "판매 현황"
        for row in [("월", "수량"), ("1월", 7), ("2월", 9), ("합계", "=SUM(B2:B3)")]:
            ws.append(row)
        chart = BarChart()                       # openpyxl 은 수치 사본을 저장하지 않는다 → 시트에서 읽어야 한다
        chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=3), titles_from_data=True)
        chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=3))
        ws.add_chart(chart, "D2")
        ws.add_image(XlsxImage(png("green")), "D20")
        book.save(self.folder / "a.xlsx")

        text, pictures = xlsx_content(self.folder / "a.xlsx")
        for part in ("[시트 판매 현황]", "| 2 | 1월 | 7 |", "=SUM(B2:B3)", "| 항목 | 수량 |", "| 2월 | 9 |", "[그림 1]"):
            self.assertIn(part, text)
        self.assertEqual(len(pictures), 1)

    def test_large_picture_is_shrunk(self):
        data, _ = to_model_image(png("red", (4000, 2000)).getvalue())
        self.assertEqual(Image.open(io.BytesIO(data)).size, (1280, 640))


if __name__ == "__main__":
    unittest.main()
