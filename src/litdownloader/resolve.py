"""Turn pasted lines (DOI, DOI link, title, whole reference) into DOIs.

Lines that contain a DOI are used as they are. Other lines are searched as titles on Crossref;
a hit is taken automatically only when its title is practically identical, otherwise the
candidates are returned for a person (or the calling agent's user) to choose from.
"""
from __future__ import annotations

import sys
import difflib
import html
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import common
from . import inputs

CROSSREF = "https://api.crossref.org/works"
USER_AGENT = f"{common.APP_NAME}/{common.VERSION} (local literature tool)"
CONFIDENT = 0.92          # title similarity needed to accept a hit without asking
CLEAR_LEAD = 0.05         # …and the runner-up must be this much worse (or be a preprint of it)
CACHE_DAYS = 30
_PREPRINT_TYPES = {"posted-content", "dataset", "peer-review", "component"}
_cache_lock = threading.Lock()


@dataclass
class Item:
    raw: str                      # the line as typed
    kind: str                     # "doi" | "title" | "bad"
    doi: str = ""
    query: str = ""
    note: str = ""
    title: str = ""
    journal: str = ""
    year: str = ""
    status: str = ""              # for titles: "matched" | "choose" | "notfound" | "error"
    candidates: list = field(default_factory=list)


def clean_text(value: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", "", str(value or "")))
    return re.sub(r"\s+", " ", text).strip()


def _norm(text: str) -> str:
    text = clean_text(text).casefold()
    text = re.sub(r"[‐-―]", "-", text)
    return " ".join(re.findall(r"[0-9a-z一-鿿]+", text))


def similarity(query: str, title: str) -> float:
    """1.0 = same title. A whole reference that contains the title also scores high."""
    q, t = _norm(query), _norm(title)
    if not q or not t:
        return 0.0
    ratio = difflib.SequenceMatcher(None, q, t, autojunk=False).ratio()
    words = t.split()
    if len(words) >= 5 and len(q) > len(t) * 1.25:  # query looks like a full reference
        if f" {t} " in f" {q} ":
            return max(ratio, 0.97)
        q_words = set(q.split())
        coverage = sum(w in q_words for w in words) / len(words)
        return max(ratio, coverage * 0.9)
    return ratio


def split_lines(text: str) -> list[Item]:
    """One item per DOI found; lines without a DOI become title queries."""
    items: list[Item] = []
    for line in str(text or "").replace("\r", "\n").split("\n"):
        line = line.strip().strip("​﻿")
        if not line:
            continue
        found = [inputs.normalize_doi(m.group(0)) for m in inputs.DOI_RE.finditer(line)]
        found = [d for d in dict.fromkeys(found) if d]
        if found:
            for doi in found:
                if doi.count("(") > doi.count(")"):
                    items.append(Item(raw=line, kind="bad", doi=doi, note=f"DOI 不完整：{doi}"))
                else:
                    items.append(Item(raw=line, kind="doi", doi=doi))
            continue
        query = re.sub(r"^\s*(?:\[\d+\]|\(\d+\)|\d+[.)、])\s*", "", line).strip(" .;；。")
        if len(re.findall(r"[A-Za-z一-鿿]", query)) < 6:
            items.append(Item(raw=line, kind="bad", note="太短，无法当作题目检索"))
        else:
            items.append(Item(raw=line, kind="title", query=query))
    return items


def _http_json(url: str, timeout: float = 25) -> dict:
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    # Crossref is not a publisher: it goes the way of the program's own downloads (settings
    # "component_proxy", by default the Windows proxy when one is set, then direct).
    openers = common.data_openers()
    last: Exception | None = None
    for attempt in range(max(2, len(openers))):
        opener = openers[min(attempt, len(openers) - 1)]
        try:
            with opener.open(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise
            last = exc
        except Exception as exc:  # timeouts, proxy hiccups
            last = exc
        time.sleep(1.5 * (attempt + 1))
    raise last if last else RuntimeError("request failed")


def _candidate(message: dict, query: str = "") -> dict:
    title = clean_text((message.get("title") or [""])[0])
    parts = ((message.get("issued") or {}).get("date-parts") or [[None]])[0]
    authors = message.get("author") or []
    first = clean_text((authors[0].get("family") or authors[0].get("name") or "")) if authors else ""
    names = []
    for author in authors:
        family, given = clean_text(author.get("family", "")), clean_text(author.get("given", ""))
        name = f"{family}, {given}" if family and given else (family or clean_text(author.get("name", "")))
        if name:
            names.append(name)
    return {"doi": str(message.get("DOI", "")), "title": title,
            "journal": clean_text((message.get("container-title") or [""])[0]),
            "year": str(parts[0]) if parts and parts[0] else "",
            "author": first + (" 等" if len(authors) > 1 and first else ""),
            "authors": names, "volume": str(message.get("volume", "")), "issue": str(message.get("issue", "")),
            "pages": str(message.get("page", "")), "publisher": clean_text(message.get("publisher", "")),
            "type": str(message.get("type", "")),
            "score": round(similarity(query, title), 3) if query else 1.0}


def _cache_get(key: str):
    with _cache_lock:
        entry = (common.read_json(common.RESOLVE_CACHE, {}) or {}).get(key)
    if entry and time.time() - float(entry.get("at", 0)) < CACHE_DAYS * 86400:
        return entry.get("value")
    return None


def _cache_put(key: str, value) -> None:
    with _cache_lock:
        data = common.read_json(common.RESOLVE_CACHE, {}) or {}
        if len(data) > 3000:
            data = dict(sorted(data.items(), key=lambda kv: kv[1].get("at", 0))[-2000:])
        data[key] = {"at": time.time(), "value": value}
        common.write_json(common.RESOLVE_CACHE, data)


def search_title(query: str, rows: int = 6) -> list[dict]:
    """Crossref candidates for a title or reference line, best first."""
    import urllib.parse

    key = "t:" + _norm(query)
    cached = _cache_get(key)
    if cached is not None:
        return cached
    params = urllib.parse.urlencode({"query.bibliographic": query[:400], "rows": rows,
                                     "select": "DOI,title,container-title,issued,author,type,volume,issue,page,publisher"})
    items = (_http_json(f"{CROSSREF}?{params}").get("message") or {}).get("items") or []
    candidates = [c for c in (_candidate(m, query) for m in items) if c["doi"] and c["title"]]
    candidates.sort(key=lambda c: c["score"], reverse=True)
    _cache_put(key, candidates)
    return candidates


def lookup_doi(doi: str) -> dict | None:
    """Title/journal/year of a DOI (None when Crossref does not know it, e.g. DataCite DOIs)."""
    import urllib.error
    import urllib.parse

    key = "m:" + doi.casefold()  # "m": entries with full metadata
    cached = _cache_get(key)
    if cached is not None:
        return cached or None
    try:
        message = _http_json(f"{CROSSREF}/{urllib.parse.quote(doi, safe='/')}").get("message") or {}
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            _cache_put(key, {})
            return None
        raise
    value = _candidate(message)
    _cache_put(key, value)
    return value


def choose(candidates: list[dict]) -> tuple[dict | None, bool]:
    """(best candidate, whether it may be accepted without asking)."""
    if not candidates:
        return None, False
    best = candidates[0]
    if best["score"] < CONFIDENT:
        return best, False
    close = [c for c in candidates if c["score"] >= best["score"] - CLEAR_LEAD
             and c["doi"].casefold() != best["doi"].casefold()]
    if not close:
        return best, True
    # Same title twice is usually the article plus its preprint: prefer the published one.
    strong = [c for c in [best] + close if c["score"] >= CONFIDENT]
    published = [c for c in strong if c["type"] not in _PREPRINT_TYPES]
    if len(published) == 1:
        return published[0], True
    return best, False


def resolve_item(item: Item) -> Item:
    if item.kind != "title":
        return item
    try:
        item.candidates = search_title(item.query)
    except Exception as exc:
        item.status, item.note = "error", f"检索失败：{type(exc).__name__}（网络问题，可重试）"
        return item
    best, confident = choose(item.candidates)
    if best is None:
        item.status, item.note = "notfound", "Crossref 没有找到匹配的文献"
    elif confident:
        item.status = "matched"
        item.doi, item.title, item.journal, item.year = best["doi"], best["title"], best["journal"], best["year"]
        item.note = f"按题目匹配（相似度 {best['score']:.2f}）"
    else:
        item.status, item.note = "choose", f"找到 {len(item.candidates)} 个候选，需要确认"
    return item


def resolve_all(items: list[Item], workers: int = 3, progress=None) -> list[Item]:
    titles = [item for item in items if item.kind == "title"]
    if titles:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for done in pool.map(resolve_item, titles):
                if progress:
                    progress(done)
    return items


def write_list(records: list[tuple[str, str]], prefix: str) -> Path:
    """Save (doi, title) pairs as the list file a run is started from."""
    import csv

    common.LIST_DIR.mkdir(parents=True, exist_ok=True)
    path = common.LIST_DIR / f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}.csv"
    counter = 1
    while path.exists():
        counter += 1
        path = path.with_name(f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}-{counter}.csv")
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["DOI", "英文题目"])
        writer.writerows(records)
    return path


def as_dict(item: Item) -> dict:
    return asdict(item)
