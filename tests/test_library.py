from litdownloader import library as lib

META = {"title": 'Drilling of CFRP/Ti stacks: a "review"?', "authors": ["Xu, Jinyang", "Mkaddem, Ali"], "year": "2016",
        "journal": "Composite Structures", "volume": "135", "issue": "", "pages": "316-338",
        "publisher": "Elsevier BV", "type": "journal-article"}


def _pdf(tmp_path, name="in.pdf"):
    path = tmp_path / name
    path.write_bytes(b"%PDF-1.4 fake")
    return path


def test_file_stem_is_windows_safe():
    stem = lib.file_stem(META, "10.1016/j.x")
    assert stem == "Xu_2016_Drilling of CFRP Ti stacks a review"
    assert lib.file_stem(None, "10.1016/j.x(1)") == "10.1016_j.x_1_"
    long_title = "Experimental and numerical analysis on drilling of carbon fibre reinforced plastic and aluminium stacks"
    assert lib.clean_name(long_title) == "Experimental and numerical analysis on drilling of carbon fibre reinforced"
    assert len(lib.clean_name("x" * 200)) == 80                              # nothing to break on: hard cut


def test_add_find_dedupe_and_exports(tmp_path):
    library = lib.Library(tmp_path / "library")
    entry = library.add(_pdf(tmp_path), "10.1016/J.X", META, "abc")
    assert (library.root / entry["file"]).read_bytes().startswith(b"%PDF")
    assert library.find("10.1016/j.x")["file"] == entry["file"]          # DOI match ignores case
    assert library.add(_pdf(tmp_path, "again.pdf"), "10.1016/j.x", META, "abc")["file"] == entry["file"]
    assert len(library.entries()) == 1
    other = library.add(_pdf(tmp_path, "other.pdf"), "10.1016/j.y", META, "def")
    assert other["file"].endswith("(2).pdf")                                 # same name, different paper
    bib = (library.root / "references.bib").read_text(encoding="utf-8")
    assert "@article{xu2016drilling," in bib and "pages = {316--338}" in bib and "@article{xu2016drillinga," in bib
    ris = (library.root / "references.ris").read_text(encoding="utf-8")
    assert "TY  - JOUR" in ris and "AU  - Mkaddem, Ali" in ris and "SP  - 316" in ris and "EP  - 338" in ris
    assert "10.1016/J.X" in (library.root / "index.csv").read_text(encoding="utf-8-sig")


def test_missing_file_means_not_found(tmp_path):
    library = lib.Library(tmp_path / "library")
    entry = library.add(_pdf(tmp_path), "10.1/a", {}, "x")
    (library.root / entry["file"]).unlink()
    assert library.find("10.1/a") is None
