"""Papers Zotero already has: put into the chosen collection, a missing PDF filled in (no live Zotero needed)."""
import pytest

from litdownloader import engine, zotero


class FakeRun:
    def __init__(self, root):
        self.root, self.work_dir, self.state_dir = root, root / "work", root / "state"
        self.lines = []

    def save(self):
        pass

    def log(self, message="", *, console=True):
        self.lines.append(message)


class FakeZotero:
    collection_key = "COLL"
    server_id = "S"

    def __init__(self, has_pdf=True, in_collection=False, found=True):
        self.info = {"key": "K", "title": "A paper", "has_stored_pdf": has_pdf, "has_pdf": has_pdf,
                     "in_collection": in_collection, "item_link": "zotero://select/library/items/K"}
        self.found = found

    def find_doi(self, doi):
        return [{"key": "K", "data": {}}] if self.found else []

    def describe_existing(self, item):
        return dict(self.info)


class FakeWriter:
    def __init__(self):
        self.added, self.attached = [], []

    def add_to_collection(self, item_key, collection_key):
        self.added.append((item_key, collection_key))
        return True

    def attach_pdf(self, parent_key, pdf, filename):
        self.attached.append((parent_key, pdf.name, filename))
        return {"attachment_key": "A1", "stored_path": "C:/Zotero/storage/A1/x.pdf"}


class FakeLibrary:
    def __init__(self, root, name=None):
        self.root, self.name = root, name

    def find(self, doi):
        return {"file": self.name} if self.name else None


def record():
    return {"rid": "r1", "doi": "10.1/a", "publisher": "Elsevier", "publisher_key": "elsevier", "result": "pending"}


def context(zot, writer=None, fill=True, add=False, problem="", library=None):
    return {"zotero": zot, "library": library, "writer": writer, "write_problem": problem,
            "zotero_options": {"fill_pdf": fill, "add_to_collection": add}}


@pytest.fixture(autouse=True)
def collection(monkeypatch):
    monkeypatch.setattr(engine, "COLLECTION", "课题A")


def test_existing_paper_is_put_into_the_collection_when_turned_on(tmp_path):
    run, rec, writer = FakeRun(tmp_path), record(), FakeWriter()
    assert engine.look_for_existing(run, rec, context(FakeZotero(), writer, add=True))
    assert rec["result"] == "existing" and "已加进“课题A”" in rec["message"]
    assert writer.added == [("K", "COLL")]


def test_existing_paper_stays_where_it_is_when_turned_off(tmp_path):
    run, rec, writer = FakeRun(tmp_path), record(), FakeWriter()
    assert engine.look_for_existing(run, rec, context(FakeZotero(), writer, add=False))
    assert "不在“课题A”" in rec["message"] and writer.added == []


def test_item_without_pdf_is_downloaded_for_filling_in(tmp_path):
    run, rec = FakeRun(tmp_path), record()
    assert not engine.look_for_existing(run, rec, context(FakeZotero(has_pdf=False), FakeWriter()))
    assert rec["zotero_fill"] == "K" and "result" in rec and rec["result"] == "pending"


def test_without_permission_the_item_is_reported_and_left_alone(tmp_path):
    run, rec = FakeRun(tmp_path), record()
    ctx = context(FakeZotero(has_pdf=False), None, add=True, problem="本工具未获 Zotero 授权")
    assert engine.look_for_existing(run, rec, ctx)
    assert rec["result"] == "existing"
    assert "没能补上" in rec["message"] and "没能加进去" in rec["message"]


def test_fill_turned_off_keeps_the_old_behaviour(tmp_path):
    run, rec = FakeRun(tmp_path), record()
    assert engine.look_for_existing(run, rec, context(FakeZotero(has_pdf=False), FakeWriter(), fill=False))
    assert rec["result"] == "existing" and "没有 PDF" in rec["message"] and "没能" not in rec["message"]


def test_paper_already_there_is_existing_even_for_an_unsupported_publisher(tmp_path):
    run, rec = FakeRun(tmp_path), dict(record(), publisher_key="", publisher="未知出版社")
    engine.process_record(run, rec, context(FakeZotero(), FakeWriter()))
    assert rec["result"] == "existing"


def test_unsupported_publisher_mentions_the_item_still_without_pdf(tmp_path):
    run, rec = FakeRun(tmp_path), dict(record(), publisher_key="", publisher="未知出版社")
    engine.process_record(run, rec, context(FakeZotero(has_pdf=False), FakeWriter()))
    assert rec["result"] == "unsupported" and "Zotero 里已有《A paper》（没有 PDF" in rec["message"]


def test_copy_in_the_folder_fills_the_zotero_item_without_downloading(tmp_path, monkeypatch):
    (tmp_path / "A_2020_T.pdf").write_bytes(b"%PDF-1.4 test")
    parent = {"key": "K", "data": {"title": "A paper", "date": "2020"}, "meta": {"creatorSummary": "Smith"}}
    monkeypatch.setattr(zotero, "request", lambda path, *a, **k: (200, parent, {}))
    monkeypatch.setattr(engine, "download", lambda *a: pytest.fail("must not download"))
    run, rec, writer = FakeRun(tmp_path), record(), FakeWriter()
    ctx = context(FakeZotero(has_pdf=False), writer, add=True, library=FakeLibrary(tmp_path, "A_2020_T.pdf"))
    engine.process_record(run, rec, ctx)
    assert writer.attached == [("K", "A_2020_T.pdf", "Smith - 2020 - A paper.pdf")] and writer.added == [("K", "COLL")]
    assert rec["result"] == "completed" and "已补进 Zotero 里原有的条目《A paper》，已加进“课题A”" in rec["message"]


def test_attachment_name_follows_zoteros_style_and_is_safe_on_windows():
    parent = {"data": {"title": "Cu/Ni: a test? <x>", "date": "May 2020"}, "meta": {"creatorSummary": "Li et al."}}
    assert zotero.attachment_name(parent) == "Li et al. - 2020 - Cu Ni a test x.pdf"
    assert zotero.attachment_name({"data": {}}) == "PDF.pdf"


def test_writer_keeps_the_collections_the_item_is_in(monkeypatch):
    sent = []
    versions = iter([5, 6])

    def fake_request(path, *a, **k):
        return 200, {"key": "K", "version": next(versions), "data": {"collections": ["OLD"]}}, {}

    def fake_send(method, path, body=None, headers=None, timeout=60):
        sent.append((method, body, headers["If-Unmodified-Since-Version"]))
        return (412 if len(sent) == 1 else 204), None, {}

    monkeypatch.setattr(zotero, "request", fake_request)
    monkeypatch.setattr(zotero, "send", fake_send)
    assert zotero.Writer("key", "S").add_to_collection("K", "NEW")
    assert sent == [("PATCH", {"collections": ["OLD", "NEW"]}, "5"), ("PATCH", {"collections": ["OLD", "NEW"]}, "6")]


def test_writer_notices_a_cleared_permission(monkeypatch):
    monkeypatch.setattr(zotero, "send", lambda *a, **k: (401, "Invalid or expired API key", {}))
    assert not zotero.Writer("key", "S").works()
    monkeypatch.setattr(zotero, "send", lambda *a, **k: (400, "No items provided", {}))
    assert zotero.Writer("key", "S").works()
