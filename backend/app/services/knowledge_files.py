"""Convert supported files to ordered, source-addressable text before chunking."""
import codecs
import csv
import re
from dataclasses import dataclass
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import ZipFile

from openpyxl.utils import get_column_letter
from pydantic import BaseModel, ConfigDict, Field

from app.services.embeddings import local_encoder

MAX_FILE = 10 * 1024 * 1024
MAX_TEXT = 500_000
MAX_ROWS = 5000
MAX_COLS = 128
MAX_CHUNKS = 2000
CHUNK_SIZE = 384
MAX_CHUNK_CHARS = 1536
FORMATS = {".pdf", ".docx", ".xlsx", ".csv", ".md", ".markdown", ".txt"}


class InvalidFile(ValueError):
    pass


class TooLarge(InvalidFile):
    pass


class _TokenizerUnavailable(Exception):
    pass


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    encoding: str = Field(default="auto", pattern="^(auto|utf-8|gb18030)$")
    delimiter: str | None = Field(default=None, pattern="^[,;|]$")
    sheet: str | None = Field(default=None, max_length=100)
    header_row: int = Field(default=1, ge=1, le=MAX_ROWS)
    product_column: str | None = Field(default=None, max_length=200)
    product_id: str | None = Field(default=None, max_length=100)
    title: str | None = Field(default=None, max_length=180)


@dataclass
class Block:
    text: str
    section: str
    locator: dict
    product: str | None = None
    color: str | None = None
    row: bool = False


def _decode(data: bytes, encoding: str) -> str:
    if encoding == "auto":
        encoding = "utf-8-sig"
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encoding = "utf-16"
    try:
        value = data.decode(encoding).lstrip("\ufeff")
    except UnicodeError as exc:
        raise InvalidFile("无法解码文件，请检查编码或选择 GB18030。") from exc
    if "\x00" in value or any(ord(c) < 9 for c in value):
        raise InvalidFile("文件包含二进制内容，请检查格式。")
    return value


def _lines(text: str, markdown: bool):
    headings = {}
    fence = None
    for line_no, line in enumerate(text.splitlines(), 1):
        value = line.strip()
        if not value:
            continue
        kind = "paragraph"
        if markdown:
            marker = re.match(r"^(\x60{3,}|~{3,})", value)
            if fence:
                kind = "code"
                if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                    fence = None
            elif marker:
                kind, fence = "code", marker[1]
            elif title := re.match(r"^(#{1,6})\s+(.+)", value):
                level = len(title[1])
                headings = {k: v for k, v in headings.items() if k < level}
                headings[level] = title[2][:180]
                kind = "heading"
            else:
                value = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", value)
        yield Block(line if kind == "code" else value, " / ".join(headings.values()),
                    {"line": line_no, "kind": kind})


def _table(rows, name: str, options: Options):
    headers = None
    product_key = color_key = None
    for index, (values, locator) in enumerate(rows, 1):
        if index > MAX_ROWS or len(values) > MAX_COLS:
            raise TooLarge("表格最多支持 5000 行、128 列。")
        values = [str(value).strip() if value is not None else "" for value in values]
        if index < options.header_row or not any(values):
            continue
        if headers is None:
            headers = values
            if not all(headers) or len(set(headers)) != len(headers):
                raise InvalidFile(f"{name} 表头为空或重复，请指定正确的表头行。")
            product_key = options.product_column or next(
                (h for h in headers if h.lower() in {"型号", "面料型号", "产品型号", "product_id", "sku"}), None
            )
            if product_key and product_key not in headers:
                raise InvalidFile(f"{name} 中没有指定的型号列。")
            color_key = next((h for h in headers if h.lower() in {"色号", "color_code"}), None)
            header = locator
            continue
        if len(values) != len(headers):
            raise InvalidFile(f"{name} 第 {index} 条记录列数与表头不一致。")
        fields = dict(zip(headers, values, strict=True))
        product = fields.get(product_key)
        if product_key and not product:
            raise InvalidFile(f"{name} 第 {index} 条记录缺少型号。")
        if product and options.product_id and product != options.product_id:
            raise InvalidFile("指定的型号与表格内容不一致。")
        if color_key and not fields[color_key]:
            raise InvalidFile(f"{name} 第 {index} 条记录缺少色号。")
        locator["header"] = header
        locator["columns"] = headers
        text = "，".join(f"{key} {value or '（缺失）'}" for key, value in fields.items())
        yield Block(text, name, locator, product, fields.get(color_key), True)


def _csv(text: str, options: Options):
    delimiter = options.delimiter
    if not delimiter:
        try:
            delimiter = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.reader(StringIO(text, newline=""), delimiter=delimiter, strict=True)

    def rows():
        start = 1
        for record, values in enumerate(reader, 1):
            yield values, {"record": record, "lines": [start, reader.line_num]}
            start = reader.line_num + 1

    yield from _table(rows(), "CSV", options)


def _workbook(data: bytes, options: Options, warnings: list):
    from openpyxl import load_workbook

    book = load_workbook(BytesIO(data), data_only=False, keep_links=False)
    try:
        available = [s.title for s in book if s.sheet_state == "visible"]
        if options.sheet and options.sheet not in available:
            raise InvalidFile("找不到指定的可见工作表。")
        for sheet in book:
            if sheet.title not in available or options.sheet and options.sheet != sheet.title:
                continue
            if sheet.max_row > MAX_ROWS or sheet.max_column > MAX_COLS:
                raise TooLarge("工作表最多支持 5000 行、128 列。")
            hidden = set()
            for dim in sheet.column_dimensions.values():
                if dim.hidden:
                    hidden.update(range(dim.min, dim.max + 1))
            cols = [i for i in range(1, sheet.max_column + 1) if i not in hidden]
            if hidden or any(d.hidden for d in sheet.row_dimensions.values()):
                warnings.append(f"{sheet.title} 已排除隐藏行列。")
            if sheet.merged_cells.ranges:
                warnings.append(f"{sheet.title} 含合并单元格，请核对表头和空白字段。")

            def rows():
                for n in range(1, sheet.max_row + 1):
                    values = []
                    if not sheet.row_dimensions[n].hidden:
                        for col in cols:
                            cell = sheet.cell(n, col)
                            if cell.data_type in {"f", "e"}:
                                raise InvalidFile(f"{sheet.title}!{cell.coordinate} 含公式或错误，请核对后转为值。")
                            value = cell.value
                            if isinstance(value, int) and re.fullmatch(r"0{2,}", cell.number_format):
                                value = str(value).zfill(len(cell.number_format))
                            values.append(value)
                    yield values, {"sheet": sheet.title, "row": n,
                                   "letters": [get_column_letter(i) for i in cols]}

            yield from _table(rows(), sheet.title, options)
    finally:
        book.close()


def _word(data: bytes, options: Options, warnings: list):
    from docx import Document
    from docx.table import Table

    doc = Document(BytesIO(data))
    if doc.element.xpath("//w:ins | //w:del"):
        raise InvalidFile("请先在 DOCX 中确认修订后重新导入。")
    if doc.inline_shapes:
        warnings.append("DOCX 中的图片未提取文字，请核对图片中的关键内容。")
    paragraph = table = 0
    section = ""
    for item in doc.iter_inner_content():
        if isinstance(item, Table):
            table += 1
            rows = (([cell.text for cell in row.cells], {"table": table, "row": n})
                    for n, row in enumerate(item.rows, 1))
            yield from _table(rows, f"{section} 表 {table}".strip(), options)
        else:
            paragraph += 1
            text = item.text.strip()
            if not text:
                continue
            if item.style and item.style.name.startswith("Heading"):
                section = text[:180]
            yield Block(text, section, {"paragraph": paragraph})


def _pdf(data: bytes, warnings: list):
    from pypdf import PdfReader

    if not data.startswith(b"%PDF-"):
        raise InvalidFile("文件内容不是 PDF。")
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted:
        raise InvalidFile("不支持加密 PDF。")
    if len(reader.pages) > 200:
        raise TooLarge("PDF 最多 200 页。")
    warnings.append("PDF 按文本层顺序读取，请核对多栏文字、表格和数字单位。")
    for number, page in enumerate(reader.pages, 1):
        text = page.extract_text()
        if not text.strip():
            raise InvalidFile(f"PDF 第 {number} 页没有可提取的文字，请先完成 OCR 或移除空白页。")
        for line, value in enumerate(text.splitlines(), 1):
            if value.strip():
                yield Block(value.strip(), f"第 {number} 页", {"page": number, "line": line})


def _blocks(data: bytes, ext: str, options: Options, warnings: list):
    if ext in {".xlsx", ".docx"}:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 2500 or sum(e.file_size for e in entries) > 40 * 1024**2:
                raise TooLarge("压缩文档解压后不能超过 40 MB。")
            required = "xl/workbook.xml" if ext == ".xlsx" else "word/document.xml"
            if required not in archive.namelist() or any(e.flag_bits & 1 for e in entries):
                raise InvalidFile("文档格式不正确或已加密。")
        parser = _workbook if ext == ".xlsx" else _word
        yield from parser(data, options, warnings)
    elif ext == ".pdf":
        yield from _pdf(data, warnings)
    else:
        text = _decode(data, options.encoding)
        if ext == ".csv":
            yield from _csv(text, options)
        else:
            yield from _lines(text, ext != ".txt")


def _split(text, count):
    offset = 0
    while offset < len(text):
        # Restrict tokenization to a short window even for single-line files.
        window = text[offset:offset + MAX_CHUNK_CHARS]
        stop = len(window)
        if count(window) > CHUNK_SIZE:
            lo, hi = 1, stop
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if count(window[:mid]) <= CHUNK_SIZE:
                    lo = mid
                else:
                    hi = mid - 1
            stop = lo
        if offset + stop < len(text):
            boundaries = [m.end() for m in re.finditer(r"[。！？；.!?](?!\d)|\s+", window[:stop])
                          if m.end() >= stop * 2 // 3]
            if boundaries:
                stop = boundaries[-1]
            # Avoid breaking a model number, a decimal value or its unit.
            number = re.search(r"[A-Za-z0-9.+%-]+\s*(?:克|千克|厘米|米|/|平方)*$", window[:stop])
            if number and number.start() > stop // 2:
                stop = number.start()
            # A shorter prefix can tokenize differently after moving to a boundary.
            while count(window[:stop]) > CHUNK_SIZE:
                if stop == 1:
                    raise _TokenizerUnavailable
                stop //= 2
        yield offset, offset + stop
        offset += stop


def _chunks(blocks, count, remaining):
    body = "\n".join(block.text for block in blocks)
    chunks = []
    start = 0
    current = None
    for block in blocks:
        for left, right in _split(block.text, count):
            a, b = start + left, start + right
            if (current is None or current["section_path"] != block.section or block.row
                    or current["row"] or b - current["start_char"] > MAX_CHUNK_CHARS
                    or count(body[current["start_char"]:b]) > CHUNK_SIZE):
                if len(chunks) >= remaining:
                    raise TooLarge("切片超过 2000 段，请分批导入。")
                current = {"section_path": block.section, "start_char": a, "source_spans": [],
                           "row": block.row}
                chunks.append(current)
            current["end_char"] = b
            current["source_spans"].append({
                "body_span": [a, b], "locator": block.locator, "block_span": [left, right],
            })
        start += len(block.text) + 1
    for chunk in chunks:
        chunk.pop("row")
        chunk["text"] = body[chunk["start_char"]:chunk["end_char"]]
    return body, chunks


def parse_file(filename: str, data: bytes, options: Options) -> dict:
    ext = Path(filename).suffix.lower()
    if ext not in FORMATS:
        raise InvalidFile("仅支持 PDF、DOCX、XLSX、CSV、Markdown 和 TXT。")
    if not data:
        raise InvalidFile("文件为空。")
    if len(data) > MAX_FILE:
        raise TooLarge("文件不能超过 10 MB。")
    warnings, groups = [], {}
    total = 0
    try:
        for block in _blocks(data, ext, options, warnings):
            if not block.text.strip():
                continue
            total += len(block.text) + 1
            if total > MAX_TEXT:
                raise TooLarge("提取后的正文不能超过 50 万字符。")
            if "\x00" in block.text:
                raise InvalidFile("文档包含无法保存的字符。")
            key = (block.product or options.product_id, block.color)
            groups.setdefault(key, []).append(block)
            if len(groups) > 100:
                raise TooLarge("单次最多导入 100 个型号和色号分组。")
    except InvalidFile:
        raise
    except Exception as exc:
        raise InvalidFile("解析失败，请检查文件格式、编码、表头与内容是否完整。") from exc
    if not groups:
        raise InvalidFile("没有找到可导入的正文或表格数据行。")
    model = local_encoder()
    if model is not None:
        def count(text):
            try:
                return len(model.tokenizer(text, truncation=False)["input_ids"])
            except Exception as exc:
                raise _TokenizerUnavailable from exc

        try:
            return _manifest(filename, groups, options, warnings, count, "tokens")
        except _TokenizerUnavailable:
            # Rebuild all groups using a single unit, including any already processed.
            warnings.append("分词器不可用，已对整份文件按字符切片，请核对切片边界。")
    return _manifest(filename, groups, options, warnings, len, "characters")


def _manifest(filename, groups, options, warnings, count, unit):
    result = []
    total_chunks = 0
    for index, ((product, color), blocks) in enumerate(groups.items(), 1):
        body, chunks = _chunks(blocks, count, MAX_CHUNKS - total_chunks)
        total_chunks += len(chunks)
        title = " · ".join(v for v in [options.title or Path(filename).stem[:180], product, color] if v)
        result.append({"group_id": str(index), "title": title, "product_id": product,
                       "color_code": color, "body": body, "chunks": chunks})
    return {"groups": result, "warnings": warnings, "options": options.model_dump(),
            "length_unit": unit, "chunk_count": total_chunks}
