"""The verification notice: the broker starts alert.py once per episode and closes it at the end."""
import subprocess

from litdownloader import alert, broker


class FakeProcess:
    started: list = []

    def __init__(self, argv, **_kwargs):
        self.argv, self.ended = argv, False
        FakeProcess.started.append(self)

    def poll(self):
        return 0 if self.ended else None

    def terminate(self):
        self.ended = True


def test_alert_card_starts_once_and_closes(monkeypatch):
    FakeProcess.started = []
    monkeypatch.setattr(subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(broker, "STATUS", type("S", (), {"data": {"human": {"since": "2026-12-03T10:00:00"}}})(),
                        raising=False)
    monkeypatch.setitem(broker.CURRENT_JOB, "doi", "10.1/x")
    monkeypatch.setitem(broker.CURRENT_JOB, "title", "A paper")
    card = broker.AlertCard()
    card.show("challenge", "Wiley", "10.1/x", 3, "title", "text")
    card.show("challenge", "Wiley", "10.1/x", 3, "title", "text")  # a reminder while it is still open
    assert len(FakeProcess.started) == 1
    argv = FakeProcess.started[0].argv
    assert "litdownloader.alert" in argv and argv[argv.index("--kind") + 1] == "challenge"
    assert argv[argv.index("--paper") + 1] == "A paper" and argv[argv.index("--number") + 1] == "3"
    card.close()
    assert FakeProcess.started[0].ended
    card.show("login", "Springer Nature", "10.1/y", 4, "title", "text")  # next episode: a new card
    assert len(FakeProcess.started) == 2 and FakeProcess.started[1].argv[FakeProcess.started[1].argv.index("--paper") + 1] == ""


def test_alert_texts_cover_every_kind():
    assert set(alert.TEXTS) == {"challenge", "login", "stuck"}
    assert alert.parse_since("2026-12-03T10:00:00") > 0 and alert.parse_since("bad") > 0
