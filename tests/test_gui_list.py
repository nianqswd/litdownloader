"""The list window must not bring back papers the user removed from the list."""
from litdownloader import gui


class FakeTree:
    def __init__(self):
        self.rows = {}

    def insert(self, parent, index, iid, values, tags):
        self.rows[iid] = values

    def delete(self, iid):
        del self.rows[iid]

    def see(self, iid):
        pass


def make_app(own_run: bool) -> gui.App:
    app = gui.App.__new__(gui.App)  # no window: only the list bookkeeping is exercised
    app.items, app.by_doi, app.counter, app.dismissed, app.tree = {}, {}, 0, set(), FakeTree()
    app.own_run = own_run
    for name in ("schedule_stripes", "schedule_save", "refresh", "limited", "row_values", "row_tags"):
        setattr(app, name, lambda *args, **kwargs: ())
    return app


RECORDS = [{"doi": "10.1/a", "title": "A", "result": "completed", "message": "已保存"},
           {"doi": "10.1/b", "title": "B", "result": "pending", "stage": ""}]
SNAP = {"running": True, "broker": {}}


def dois(app: gui.App) -> list[str]:
    return sorted(item["doi"] for item in app.items.values())


def test_own_run_does_not_bring_back_removed_papers():
    app = make_app(own_run=True)
    app.new_item(doi="10.1/b", title="B")  # A was in this run but the user cleared it
    app.run_records = RECORDS
    app.apply_records(SNAP)
    assert dois(app) == ["10.1/b"] and app.items[app.by_doi["10.1/b"]]["status"] == "queued"


def test_export_lists_only_papers_not_downloaded():
    app = make_app(own_run=False)
    app.new_item(doi="10.1/done", title="Done", status="completed")
    app.new_item(doi="10.1/u", title="Unsupported paper", status="unsupported", journal="J", year="2020",
                 publisher="Some Press")
    app.new_item(doi="10.1/f", title="Failed paper", status="failed", message="出版社页面没有 PDF")
    app.new_item(raw="一篇中文文献的题目", query="一篇中文文献的题目", status="notfound")
    app.new_item(doi="10.1/q", status="queued")
    app.new_item(doi="10.1/n", status="unsupported", publisher="未知")  # title not known
    items = [item for item in app.items.values() if item["status"] in gui.EXPORTED]
    text = gui.export_text(items, "2026-12-11 10:00")
    assert text.startswith("文献下载工具：未下载成功的文献，共 4 篇（导出于 2026-12-11 10:00）")
    assert "Done" not in text and "10.1/q" not in text
    assert "== 不支持的出版社（2 篇）==\n\n1. Unsupported paper\n   DOI：10.1/u\n   链接：https://doi.org/10.1/u\n" \
           "   出处：J，2020，Some Press\n\n2. 10.1/n\n   链接：https://doi.org/10.1/n\n\n" in text
    assert "3. Failed paper" in text and "   说明：出版社页面没有 PDF" in text
    assert "== 未找到 DOI（1 篇）==\n\n4. 一篇中文文献的题目\n" in text


def test_task_started_elsewhere_is_shown_but_removed_rows_stay_removed():
    app = make_app(own_run=False)
    app.run_records = RECORDS
    app.apply_records(SNAP)
    assert dois(app) == ["10.1/a", "10.1/b"]
    app.remove(app.by_doi["10.1/a"])
    app.apply_records(SNAP)
    assert dois(app) == ["10.1/b"]


class FakeZot:
    """Stands in for the zotero module and one Zotero(collection) object."""
    WRITE_MIN_VERSION = (10,)

    def __init__(self, has_pdf: bool, collections: list[str], current=(10, 0, 10)):
        self.has_pdf, self.collections, self.current = has_pdf, collections, current
        self.collection_name, self.collection_label, self.collection_key = "打印", "打印", ""

    def version(self):
        return self.current

    def preflight(self):
        self.collection_key = "COLL"

    def describe_existing(self, item):
        return {"key": item["key"], "title": "T", "has_pdf": self.has_pdf,
                "in_collection": self.collection_key in self.collections, "item_link": ""}


def todo(monkeypatch, zot, fill=True, add=False, state=None):
    app = make_app(own_run=False)
    app.module = lambda name: zot
    monkeypatch.setattr(gui.common, "zotero_options", lambda: {"fill_pdf": fill, "add_to_collection": add})
    monkeypatch.setattr(gui.common, "zotero_write_state", lambda: state if state is not None else {"key": "k"})
    return app.zotero_todo(zot, {"key": "ITEM"})


def test_paper_in_zotero_still_needing_work_is_left_for_the_task(monkeypatch):
    note, adds = todo(monkeypatch, FakeZot(has_pdf=True, collections=["OTHER"]), add=True)
    assert adds and note == "Zotero 里已有：开始后加进“打印”（不重新下载）"
    note, adds = todo(monkeypatch, FakeZot(has_pdf=False, collections=["COLL"]), add=True)
    assert not adds and note.startswith("Zotero 里已有，但没有 PDF：开始后下载并补到原有条目下")
    note, adds = todo(monkeypatch, FakeZot(has_pdf=False, collections=[]), add=True)
    assert adds and note.endswith("，再加进“打印”")


def test_paper_in_zotero_with_nothing_to_do(monkeypatch):
    assert todo(monkeypatch, FakeZot(has_pdf=True, collections=["COLL"]), add=True) == ("", False)
    assert todo(monkeypatch, FakeZot(has_pdf=True, collections=[]), add=False) == ("", False)
    assert todo(monkeypatch, FakeZot(has_pdf=False, collections=[]), fill=False) == ("", False)
    assert todo(monkeypatch, FakeZot(has_pdf=False, collections=[]), state={"declined_at": "x"}) == ("", False)
    assert todo(monkeypatch, FakeZot(has_pdf=False, collections=[], current=(7, 0)), add=True) == ("", False)


def test_rows_follow_what_zotero_still_needs():
    app = make_app(own_run=False)
    app.set_status = lambda iid, status, message=None: app.items[iid].update(status=status, message=message or "")
    ready = app.new_item(doi="10.1/a")
    gone = app.new_item(doi="10.1/b", status="unsupported")
    pdf_only = app.new_item(doi="10.1/c", status="not_subscribed")
    marked = app.new_item(doi="10.1/d", status="existing", link="zotero://select/library/items/D")
    app.on_existing_message(ready, "zotero://select/library/items/A", "A", "Zotero", "加进", True)
    app.on_existing_message(gone, "zotero://select/library/items/B", "B", "Zotero", "加进", True)
    app.on_existing_message(pdf_only, "zotero://select/library/items/C", "C", "Zotero", "补 PDF", False)
    app.on_existing_message(marked, "zotero://select/library/items/D", "D", "Zotero", "补 PDF", False)
    status = {item["doi"]: item["status"] for item in app.items.values()}
    assert status == {"10.1/a": "ready", "10.1/b": "ready", "10.1/c": "not_subscribed", "10.1/d": "ready"}
    app.on_existing_message(ready, "zotero://select/library/items/A", "A", "Zotero")
    assert app.items[ready]["status"] == "existing"
