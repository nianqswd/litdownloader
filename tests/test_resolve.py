from litdownloader import resolve


def test_split_lines_classifies_each_line():
    items = resolve.split_lines("10.1000/a\n[3] A review of research on robot machining chatter.\nabc\n"
                                "Ref text, doi:10.1000/b and https://doi.org/10.1000/c\n10.1016/s0924-0136(01\n")
    kinds = [(item.kind, item.doi or item.query) for item in items]
    assert kinds == [("doi", "10.1000/a"), ("title", "A review of research on robot machining chatter"),
                     ("bad", ""), ("doi", "10.1000/b"), ("doi", "10.1000/c"), ("bad", "10.1016/s0924-0136(01")]


def test_similarity_exact_partial_and_reference():
    title = "A review of research on robot machining chatter"
    assert resolve.similarity(title, title.upper()) == 1.0
    assert resolve.similarity("Drilling of CFRP/Ti stacks", "Drilling of CFRP/Ti-6Al-4V Stacks") < resolve.CONFIDENT
    reference = "Wang B, Li X. A review of research on robot machining chatter. Int J Adv Manuf Technol 2024;135:49-79"
    assert resolve.similarity(reference, title) >= resolve.CONFIDENT


def _c(doi, score, kind="journal-article"):
    return {"doi": doi, "title": "T", "score": score, "type": kind}


def test_choose_accepts_only_clear_matches():
    assert resolve.choose([]) == (None, False)
    assert resolve.choose([_c("10.1/a", 0.80)])[1] is False                      # not similar enough
    assert resolve.choose([_c("10.1/a", 0.99), _c("10.1/b", 0.60)]) == (_c("10.1/a", 0.99), True)
    assert resolve.choose([_c("10.1/a", 1.0), _c("10.1/b", 1.0)])[1] is False    # two published versions: ask
    best, sure = resolve.choose([_c("10.21203/rs.1", 1.0, "posted-content"), _c("10.1/b", 1.0)])
    assert sure and best["doi"] == "10.1/b"                                       # article beats its preprint


def test_write_list_roundtrip(tmp_path, monkeypatch):
    from litdownloader import common, inputs

    monkeypatch.setattr(common, "LIST_DIR", tmp_path)
    path = resolve.write_list([("10.1000/a", "Alpha, with comma"), ("10.1000/b", "")], "get")
    parsed = inputs.load_records(path)
    assert [(r.doi, r.title) for r in parsed.records] == [("10.1000/a", "Alpha, with comma"), ("10.1000/b", "")]
