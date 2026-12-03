import subprocess
import sys

import pytest

from litdownloader import common, engine, zotero


@pytest.mark.parametrize("reason, state, result", [
    ("challenge_or_viewer_timeout", "", "auth_pending"),
    ("", "sso_required", "auth_pending"),
    ("pdf_not_captured", "", "no_access"),
    ("NotEntitled: institution login completed", "", "not_licensed"),
    ("network_error", "", "failed"),
    ("broker_died", "", "failed"),
    ("something new", "", "failed"),
])
def test_classify(reason, state, result):
    assert engine.classify(reason, state)[0] == result


def test_publisher_of_known_and_unknown_prefixes():
    assert engine.publisher_of("10.1016/j.x")[0] == "elsevier"
    assert engine.publisher_of("10.1007/s1")[1] == "Springer Nature"
    assert engine.publisher_of("10.1177/0021998320957743") == ("", "")


def test_record_id_is_filesystem_safe_and_stable():
    import re

    rid = engine.record_id("10.1016/S0007-8506(07)60001-X")
    assert re.fullmatch(r"[\w.-]+", rid) and rid == engine.record_id("10.1016/S0007-8506(07)60001-X")
    assert rid[-6:] == engine.record_id("10.1016/s0007-8506(07)60001-x")[-6:]   # the hash ignores letter case
    assert rid != engine.record_id("10.1016/S0007-8506(07)60001-Y")


def test_recognition_verdict_messages():
    rec = {"doi": "10.1/a", "pdf": {"pages": 5}, "library": {"name": "A_2020_T.pdf"},
           "zotero": {"native_title": "T", "native_doi": "10.1/a", "doi_match": True, "collection_ok": True,
                      "item_link": "zotero://select/library/items/K"}}
    result, message = engine.recognition_verdict(rec)
    assert result == "completed" and "A_2020_T.pdf" in message
    rec["zotero"]["doi_match"] = False
    assert engine.recognition_verdict(rec)[0] == "needs_review"


def _cli(*args):
    return subprocess.run([sys.executable, "-m", "litdownloader", *args, "--home", str(common.BASE)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)


def test_cli_refuses_to_download_before_setup_and_setup_enables_it(tmp_path):
    common.save_settings({})
    listing = tmp_path / "one.txt"
    listing.write_text("10.1177/0021998320957743\n", encoding="utf-8")
    refused = _cli("run", "--input", str(listing), "--no-window")
    assert refused.returncode == 8 and "setup" in refused.stdout
    partial = _cli("setup", "--institution", "测试大学", "--store", "folder", "--library", str(tmp_path / "lib"))
    assert partial.returncode == 8 and "--accept" in partial.stdout
    done = _cli("setup", "--accept")
    assert done.returncode == 0 and common.setup_done()
    # an unsupported publisher needs neither browser nor Zotero: the whole run is local
    ran = _cli("run", "--input", str(listing), "--no-window")
    assert ran.returncode == 0 and "暂不支持的出版社 1" in ran.stdout
    common.save_settings({})


def test_zotero_diagnose_without_zotero(monkeypatch):
    monkeypatch.setattr(zotero, "ping", lambda: False)
    monkeypatch.setattr(zotero, "find_zotero_exe", lambda: None)
    steps = zotero.diagnose()
    assert len(steps) == 1 and not steps[0]["ok"] and "zotero.org" in steps[0]["detail"]


def _make_pdf(path, pages):
    import pymupdf

    document = pymupdf.open()
    for text in pages:
        page = document.new_page()
        page.insert_textbox(pymupdf.Rect(50, 50, 550, 800), text, fontsize=9)
    document.save(path)
    document.close()
    return path


BODY = "Results and discussion of the experiments. " * 60
TITLE = "Augmentation of the Delamination Factor in Drilling of Carbon Fibre-Reinforced Polymer Composites"


def test_verify_pdf_accepts_the_paper_and_rejects_a_journal_flyer(tmp_path):
    rec = {"doi": "10.3390/polym12112461", "title": TITLE}
    paper = _make_pdf(tmp_path / "paper.pdf", [TITLE + "\nhttps://doi.org/10.3390/polym12112461\n" + BODY, BODY])
    info = engine.verify_pdf(paper, rec)
    assert info["pages"] == 2 and info["doi_on_first_pages"] and info["title_match"] == 1.0
    no_doi = _make_pdf(tmp_path / "old.pdf", [TITLE + "\n" + BODY])           # older papers print no DOI
    assert engine.verify_pdf(no_doi, rec)["title_match"] == 1.0
    flyer = _make_pdf(tmp_path / "flyer.pdf", ["Polymers, an Open Access Journal by MDPI. Carbon fibre polymer composites. " + BODY])
    with pytest.raises(ValueError):
        engine.verify_pdf(flyer, rec, instsci_verified=True)                  # the core's loose check is not enough
    with pytest.raises(ValueError):
        engine.verify_pdf(flyer, {"doi": rec["doi"], "title": ""}, instsci_verified=True)
    assert engine.verify_pdf(paper, {"doi": rec["doi"], "title": ""})          # no title: the printed DOI will do
    short = _make_pdf(tmp_path / "short.pdf", ["Access denied"])
    with pytest.raises(ValueError):
        engine.verify_pdf(short, rec)


def test_ensure_title_asks_crossref_only_when_needed(monkeypatch):
    from litdownloader import resolve

    calls = []
    monkeypatch.setattr(resolve, "lookup_doi", lambda doi: calls.append(doi) or {"title": TITLE})
    rec = {"doi": "10.3390/polym12112461", "title": ""}
    engine.ensure_title(rec)
    assert rec["title"] == TITLE and calls == ["10.3390/polym12112461"]
    engine.ensure_title(rec)
    assert len(calls) == 1
    monkeypatch.setattr(resolve, "lookup_doi", lambda doi: (_ for _ in ()).throw(OSError("offline")))
    offline = {"doi": "10.1000/x", "title": ""}
    engine.ensure_title(offline)
    assert offline["title"] == ""