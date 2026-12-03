import zipfile

import pytest

from litdownloader import inputs


@pytest.mark.parametrize("raw, expected", [
    ("10.1016/j.compstruct.2016.02.084", "10.1016/j.compstruct.2016.02.084"),
    ("https://doi.org/10.1007/s00170-024-14533-4", "10.1007/s00170-024-14533-4"),
    ("doi:10.1109/aim.2012.6266022.", "10.1109/aim.2012.6266022"),
    ("https://onlinelibrary.wiley.com/doi/10.1002/pc.27997?af=r", "10.1002/pc.27997"),
    ("(see 10.1016/S0007-8506(07)60001-X)", "10.1016/S0007-8506(07)60001-X"),
    ("no doi here", ""),
])
def test_normalize_doi(raw, expected):
    assert inputs.normalize_doi(raw) == expected


def test_txt_list_keeps_line_numbers_and_merges_duplicates(tmp_path):
    path = tmp_path / "dois.txt"
    path.write_text("10.1000/a\n\nhttps://doi.org/10.1000/b\n10.1000/A\nno doi\n10.1016/s0924-0136(01\n", encoding="utf-8")
    parsed = inputs.load_records(path)
    assert [(r.doi, r.rows) for r in parsed.records] == [("10.1000/a", [1, 4]), ("10.1000/b", [3])]
    reasons = {row["row"]: row["reason"] for row in parsed.no_doi_rows}
    assert reasons[5] == "缺少 DOI" and reasons[6].startswith("DOI 不完整")


def test_csv_filter_and_limit(tmp_path):
    path = tmp_path / "list.csv"
    path.write_text("DOI,英文题目,下载方式\n10.1000/a,Alpha,订阅\n10.1000/b,Beta,开放获取\n10.1000/c,Gamma,订阅\n", encoding="utf-8-sig")
    parsed = inputs.load_records(path, filters=["下载方式=订阅"], limit=1)
    assert [(r.doi, r.title) for r in parsed.records] == [("10.1000/a", "Alpha")]
    with pytest.raises(ValueError):
        inputs.load_records(path, filters=["不存在的列=x"])


def _xlsx(path, sheets):
    """Smallest workbook our reader understands: inline strings only."""
    def cell(ref, value):
        return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'
    with zipfile.ZipFile(path, "w") as archive:
        names = "".join(f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>' for i, name in enumerate(sheets, 1))
        archive.writestr("xl/workbook.xml",
                         '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                         'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                         f"<sheets>{names}</sheets></workbook>")
        rels = "".join(f'<Relationship Id="rId{i}" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1))
        archive.writestr("xl/_rels/workbook.xml.rels",
                         f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>')
        for i, rows in enumerate(sheets.values(), 1):
            body = "".join(f'<row r="{r}">' + "".join(cell(f"{chr(65 + c)}{r}", v) for c, v in enumerate(row)) + "</row>"
                           for r, row in enumerate(rows, 1))
            archive.writestr(f"xl/worksheets/sheet{i}.xml",
                             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                             f"<sheetData>{body}</sheetData></worksheet>")


def test_xlsx_prefers_sheet_named_pending_and_reads_doi_from_link(tmp_path):
    path = tmp_path / "book.xlsx"
    _xlsx(path, {"总表": [["DOI", "英文题目"], ["10.9999/zzz", "Other"]],
                 "待下载": [["DOI", "英文题目", "链接"], ["10.1000/a", "Alpha", ""], ["", "Beta", "https://doi.org/10.1000/b"]]})
    parsed = inputs.load_records(path)
    assert parsed.sheet == "待下载"
    assert [r.doi for r in parsed.records] == ["10.1000/a", "10.1000/b"]
    assert [r.doi for r in inputs.load_records(path, sheet="总表").records] == ["10.9999/zzz"]


def test_folder_with_two_lists_is_refused(tmp_path):
    (tmp_path / "a.txt").write_text("10.1000/a", encoding="utf-8")
    (tmp_path / "b.csv").write_text("DOI\n10.1000/b", encoding="utf-8")
    with pytest.raises(ValueError):
        inputs.resolve_input(tmp_path)
