import unittest
from io import BytesIO
from unittest.mock import patch

from docx import Document
from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.services.knowledge_files import InvalidFile, Options, TooLarge, parse_file


def saved(document):
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def pdf(with_text=True):
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=400)
    if with_text:
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
        })
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 12 Tf 20 310 Td (JX-220 Fabric) Tj ET")
        page[NameObject("/Contents")] = content
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


class FileTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("app.services.knowledge_files.local_encoder", return_value=None))

    def preview(self, filename, data, **options):
        result = parse_file(filename, data, Options(**options))
        for group in result["groups"]:
            for chunk in group["chunks"]:
                a, b = chunk["start_char"], chunk["end_char"]
                self.assertEqual(group["body"][a:b], chunk["text"])
                self.assertLessEqual(len(chunk["text"]), 384)
                for source in chunk["source_spans"]:
                    start, end = source["body_span"]
                    self.assertTrue(a <= start < end <= b)
        return result["groups"]

    def test_pdf_page_and_ocr_error(self):
        groups = self.preview("fabric.pdf", pdf())
        self.assertIn("JX-220", groups[0]["body"])
        self.assertEqual(groups[0]["chunks"][0]["source_spans"][0]["locator"]["page"], 1)
        with self.assertRaisesRegex(InvalidFile, "OCR"):
            self.preview("scan.pdf", pdf(False))

    def test_word_preserves_paragraph_table_order(self):
        doc = Document()
        doc.add_heading("检验", 1)
        doc.add_paragraph("核对标签")
        table = doc.add_table(rows=2, cols=2)
        for i, row in enumerate([["项目", "单位"], ["门幅", "厘米"]]):
            for j, value in enumerate(row):
                table.cell(i, j).text = value
        doc.add_paragraph("提交报告")
        chunks = self.preview("检验.docx", saved(doc))[0]["chunks"]
        self.assertEqual(len(chunks), 3)
        self.assertIn("项目 门幅", chunks[1]["text"])
        self.assertEqual(chunks[1]["source_spans"][0]["locator"]["row"], 2)
        self.assertEqual(chunks[2]["text"], "提交报告")

    def test_xlsx_coordinates_hidden_and_formula(self):
        book = Workbook()
        ws = book.active
        ws.title = "规格"
        ws.append(["型号", "色号", "克重（克/平方米）"])
        ws.append(["JX-220", 7, 220])
        ws["B2"].number_format = "0000"
        ws.append(["JX-180", "0007", None])
        ws.append(["JX-777", "0040", "hidden"])
        ws.row_dimensions[4].hidden = True
        book.create_sheet("隐藏").sheet_state = "hidden"
        a, b = self.preview("样例.xlsx", saved(book))
        self.assertEqual(a["color_code"], "0007")
        self.assertEqual(b["product_id"], "JX-180")
        self.assertIn("缺失", b["body"])
        location = a["chunks"][0]["source_spans"][0]["locator"]
        self.assertEqual((location["sheet"], location["letters"][2], location["row"]), ("规格", "C", 2))
        ws["C2"] = "=1+1"
        with self.assertRaisesRegex(InvalidFile, "C2"):
            self.preview("样例.xlsx", saved(book))

    def test_csv_quoted_record_and_color_isolation(self):
        csv = '型号,色号,说明\nJX-220,007,"蓝色,\n细纹"\nJX-220,008,白色'
        a, b = self.preview("色样.csv", csv.encode())
        self.assertEqual(a["color_code"], "007")
        self.assertEqual(b["color_code"], "008")
        self.assertIn("蓝色,\n细纹", a["body"])
        self.assertEqual(a["chunks"][0]["source_spans"][0]["locator"]["lines"], [2, 3])
        with self.assertRaises(InvalidFile):
            self.preview("错列.csv", "型号,色号\nJX-220,7,8".encode(), delimiter=",")

    def test_markdown_and_long_text(self):
        markdown = "# 洗护\n## 注意事项\n~~~\n# 代码\n~~~\n不要漂白"
        groups = self.preview("洗护.markdown", markdown.encode())
        self.assertEqual(groups[0]["chunks"][-1]["section_path"], "洗护 / 注意事项")
        data = "水洗温度不超过 30 度。" * 100
        chunks = self.preview("洗护.txt", data.encode("gb18030"), encoding="gb18030")[0]["chunks"]
        self.assertGreater(len(chunks), 2)
        self.assertEqual("".join(c["text"] for c in chunks), data)
        self.assertTrue(all(c["text"].endswith("。") for c in chunks))
        with self.assertRaises(InvalidFile):
            self.preview("洗护.txt", data.encode("gb18030"))

    def test_token_budget_and_fallback_are_consistent_across_groups(self):
        content = ("型号,说明\nJX-220," + "布" * 550 + "\nJX-180,其他型号").encode()

        def tokenize(text, *, truncation):
            self.assertFalse(truncation)
            return {"input_ids": range(2 + (len(text) + 1) // 2)}

        with patch("app.services.knowledge_files.local_encoder") as encoder:
            encoder.return_value.tokenizer.side_effect = tokenize
            result = parse_file("specs.csv", content, Options())
            self.assertEqual(result["length_unit"], "tokens")
            self.assertEqual(result["chunk_count"], 2)
            self.assertGreater(len(result["groups"][0]["chunks"][0]["text"]), 384)
            data = "布" * 2200
            long = parse_file("specs.txt", data.encode(), Options())
            chunks = long["groups"][0]["chunks"]
            self.assertEqual("".join(c["text"] for c in chunks), data)
            for chunk in chunks:
                self.assertLessEqual(len(tokenize(chunk["text"], truncation=False)["input_ids"]), 384)

            def unavailable(text, *, truncation):
                if "其他型号" in text:
                    raise RuntimeError("offline tokenizer failure")
                return tokenize(text, truncation=truncation)

            encoder.return_value.tokenizer.side_effect = unavailable
            recovered = parse_file("specs.csv", content, Options())
            self.assertEqual(recovered["length_unit"], "characters")
            self.assertIn("按字符切片", recovered["warnings"][0])
            self.assertEqual(len(recovered["groups"][0]["chunks"]), 2)
        self.assertEqual(recovered["groups"], self.preview("specs.csv", content))

    def test_empty_markdown_and_chunk_limit(self):
        with self.assertRaisesRegex(InvalidFile, "没有找到"):
            self.preview("image.md", b"![](image.png)")
        with self.assertRaisesRegex(TooLarge, "2000"):
            self.preview("rows.csv", b"a,b\n" + b"x,y\n" * 2001)

    def test_limits_and_type_mismatch(self):
        with self.assertRaises(TooLarge):
            self.preview("huge.txt", b"A" * 500001)
        for filename in ["empty.txt", "wrong.xlsx", "wrong.docx", "wrong.pdf", "unknown.xls"]:
            with self.subTest(filename=filename), self.assertRaises(InvalidFile):
                self.preview(filename, b"   ")
