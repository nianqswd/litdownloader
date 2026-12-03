"""Read paper lists (xlsx / csv / tsv / txt) without extra dependencies."""
from __future__ import annotations

import sys
import csv
import hashlib
import re
import urllib.parse
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>]+", re.IGNORECASE)
_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"
SUPPORTED_SUFFIXES = (".xlsx", ".xlsm", ".csv", ".tsv", ".txt")


def normalize_doi(value) -> str:
    text = urllib.parse.unquote(str(value or "")).strip()
    match = DOI_RE.search(text)
    if not match:
        return ""
    doi = re.split(r"[?#]", match.group(0))[0].rstrip(".,;:")  # drop URL query/fragment (…?af=r)
    while doi.endswith(")") and doi.count(")") > doi.count("("):
        doi = doi[:-1]
    return doi


@dataclass
class Record:
    doi: str
    title: str = ""
    year: str = ""
    rows: list[int] = field(default_factory=list)
    fields: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return self.doi.casefold()


@dataclass
class ParsedInput:
    path: Path
    sheet: str
    header: list[str]
    records: list[Record]
    no_doi_rows: list[dict]
    fingerprint: str


def _column_index(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha())
    index = 0
    for ch in letters.upper():
        index = index * 26 + (ord(ch) - 64)
    return index - 1


def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
    try:
        root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
    except KeyError:
        return []
    return ["".join(t.text or "" for t in si.iter(f"{_MAIN}t")) for si in root.iter(f"{_MAIN}si")]


def xlsx_sheet_names(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        return [sheet.get("name", "") for sheet in workbook.iter(f"{_MAIN}sheet")]


def read_xlsx(path: Path, sheet: str | None) -> tuple[str, list[tuple[int, list[str]]]]:
    with zipfile.ZipFile(path) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        sheets = [(s.get("name", ""), s.get(f"{_REL}id")) for s in workbook.iter(f"{_MAIN}sheet")]
        names = [name for name, _ in sheets]
        if sheet is None:
            sheet = "待下载" if "待下载" in names else names[0]
        if sheet not in names:
            raise ValueError(f"工作表不存在：{sheet}；可用：{', '.join(names)}")
        rel_id = dict(sheets)[sheet]
        rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        target = next(r.get("Target") for r in rels.iter(f"{_PKG}Relationship") if r.get("Id") == rel_id)
        target = target.lstrip("/")
        member = target if target.startswith("xl/") else "xl/" + target
        shared = _shared_strings(archive)
        root = ET.fromstring(archive.read(member))
    rows: list[tuple[int, list[str]]] = []
    for row in root.iter(f"{_MAIN}row"):
        number = int(row.get("r", len(rows) + 1))
        values: dict[int, str] = {}
        for cell in row.iter(f"{_MAIN}c"):
            kind = cell.get("t", "")
            value_node = cell.find(f"{_MAIN}v")
            raw = value_node.text if value_node is not None and value_node.text is not None else ""
            if kind == "s":
                text = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else ""
            elif kind == "inlineStr":
                text = "".join(t.text or "" for t in cell.iter(f"{_MAIN}t"))
            elif kind == "b":
                text = "TRUE" if raw == "1" else "FALSE"
            else:
                text = raw
                try:
                    number_value = float(raw)
                    if number_value.is_integer() and "e" not in raw.lower():
                        text = str(int(number_value))
                except ValueError:
                    pass
            values[_column_index(cell.get("r", "A1"))] = text.strip()
        width = max(values) + 1 if values else 0
        rows.append((number, [values.get(i, "") for i in range(width)]))
    return sheet, rows


def read_delimited(path: Path) -> list[tuple[int, list[str]]]:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    delimiter = "\t" if path.suffix.lower() == ".tsv" or "\t" in text.splitlines()[0] else ","
    return [(i + 1, [c.strip() for c in row]) for i, row in enumerate(csv.reader(text.splitlines(), delimiter=delimiter))]


def resolve_input(path: Path) -> Path:
    path = path.resolve()
    if path.is_dir():
        files = sorted(p for p in path.iterdir()
                       if p.suffix.lower() in SUPPORTED_SUFFIXES and not p.name.startswith(("~$", ".")))
        if len(files) != 1:
            listing = "\n  ".join(str(p) for p in files) or "（无）"
            raise ValueError(f"文件夹中有 {len(files)} 个可读清单，请用 --input 指定其中一个：\n  {listing}")
        return files[0]
    if not path.exists():
        raise ValueError(f"找不到文献清单：{path}")
    return path


def _find_column(header: list[str], exact: tuple[str, ...], contains: tuple[str, ...] = (),
                 exclude: tuple[str, ...] = ()) -> int | None:
    lowered = [h.strip().casefold() for h in header]
    for name in exact:
        if name.casefold() in lowered:
            return lowered.index(name.casefold())
    for index, value in enumerate(lowered):
        if any(c.casefold() in value for c in contains) and not any(e.casefold() in value for e in exclude):
            return index
    return None


def parse_filters(specs: list[str]) -> list[tuple[str, str, bool]]:
    parsed = []
    for spec in specs or []:
        negate = "!=" in spec
        column, _, value = spec.partition("!=" if negate else "=")
        if not column.strip() or not _:
            raise ValueError(f"筛选条件格式应为 列名=包含的文字 或 列名!=文字：{spec}")
        parsed.append((column.strip(), value.strip(), negate))
    return parsed


def parse_rows(spec: str) -> tuple[int, int] | None:
    if not spec:
        return None
    start, _, end = spec.partition("-")
    return int(start), int(end or start)


def load_records(path: Path, sheet: str | None = None, filters: list[str] | None = None,
                 rows: str = "", limit: int = 0) -> ParsedInput:
    path = resolve_input(path)
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        sheet, table = read_xlsx(path, sheet)
    elif suffix in (".csv", ".tsv"):
        sheet, table = "", read_delimited(path)
    elif suffix == ".txt":
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        # Virtual header row 0, so reported row numbers equal the txt's own line numbers.
        sheet, table = "", [(0, ["DOI"])] + [(i + 1, [line.strip()]) for i, line in enumerate(lines)]
    else:
        raise ValueError(f"不支持的清单格式：{path.suffix}")
    if not table:
        raise ValueError("清单为空")
    header_row, header = table[0]
    doi_col = _find_column(header, ("doi",), ("doi",), ("来源", "source"))
    title_col = _find_column(header, ("英文题目", "title", "题目", "标题", "篇名", "文献题目", "论文题目"),
                             ("title", "题目", "标题"), ("原表", "中文"))
    year_col = _find_column(header, ("年份", "year", "年"), ("year", "年份"))
    url_col = _find_column(header, ("链接", "url", "link"), ("url", "链接"))
    if doi_col is None and url_col is None:
        raise ValueError(f"第 {header_row} 行表头中找不到 DOI 列：{header}")
    filter_specs = parse_filters(filters or [])
    for column, _value, _neg in filter_specs:
        if column not in header:
            raise ValueError(f"筛选列不存在：{column}；表头：{', '.join(h for h in header if h)}")
    row_range = parse_rows(rows)

    def cell(values: list[str], index: int | None) -> str:
        return values[index] if index is not None and index < len(values) else ""

    by_key: dict[str, Record] = {}
    ordered: list[Record] = []
    no_doi: list[dict] = []
    for number, values in table[1:]:
        if not any(values):
            continue
        if row_range and not (row_range[0] <= number <= row_range[1]):
            continue
        keep = True
        for column, value, negate in filter_specs:
            text = cell(values, header.index(column))
            if (value in text) == negate:
                keep = False
                break
        if not keep:
            continue
        doi = normalize_doi(cell(values, doi_col)) or normalize_doi(cell(values, url_col))
        title = cell(values, title_col)
        if not doi:
            no_doi.append({"row": number, "title": title[:200], "reason": "缺少 DOI"})
            continue
        if doi.count("(") > doi.count(")"):  # e.g. "10.1016/s0924-0136(01" cut off in the sheet
            no_doi.append({"row": number, "title": title[:200], "reason": f"DOI 不完整：{doi}"})
            continue
        key = doi.casefold()
        if key in by_key:
            by_key[key].rows.append(number)
            continue
        record = Record(doi=doi, title=title, year=cell(values, year_col), rows=[number])
        by_key[key] = record
        ordered.append(record)
    if limit and limit > 0:
        ordered = ordered[:limit]
    digest = hashlib.sha256()
    digest.update(str(path).casefold().encode("utf-8"))
    digest.update(f"|{sheet}|{sorted(filters or [])}|{rows}|{limit}".encode("utf-8"))
    return ParsedInput(path=path, sheet=sheet, header=header, records=ordered, no_doi_rows=no_doi,
                       fingerprint=digest.hexdigest()[:16])
