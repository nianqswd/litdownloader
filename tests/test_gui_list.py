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


def test_task_started_elsewhere_is_shown_but_removed_rows_stay_removed():
    app = make_app(own_run=False)
    app.run_records = RECORDS
    app.apply_records(SNAP)
    assert dois(app) == ["10.1/a", "10.1/b"]
    app.remove(app.by_doi["10.1/a"])
    app.apply_records(SNAP)
    assert dois(app) == ["10.1/b"]
