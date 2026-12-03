"""Folder library: PDFs named Author_Year_Title.pdf, an index, and BibTeX / RIS / CSV exports.

Used when papers are not (only) sent to Zotero. The exports let any reference manager
(EndNote, NoteExpress, JabRef ...) import what was downloaded.
"""
from __future__ import annotations

import csv
import re
import shutil
import unicodedata
from pathlib import Path

from . import common

INDEX = "index.json"
EXPORTS = {"bib": "references.bib", "ris": "references.ris", "csv": "index.csv"}
_FORBIDDEN = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_BIB_TYPES = {"journal-article": "article", "proceedings-article": "inproceedings", "book-chapter": "incollection",
              "book": "book", "posted-content": "misc"}
_RIS_TYPES = {"journal-article": "JOUR", "proceedings-article": "CONF", "book-chapter": "CHAP", "book": "BOOK"}


def clean_name(text: str, limit: int = 80) -> str:
    text = _FORBIDDEN.sub(" ", str(text or ""))
    text = re.sub(r"\s+", " ", text).strip(" .")
    if len(text) > limit:
        text = text[:limit]
        space = text.rfind(" ")
        if space >= limit - 20:  # end on a whole word rather than "…reinforced plast"
            text = text[:space]
    return text.rstrip(" .")


def file_stem(meta: dict | None, doi: str) -> str:
    """Author_Year_Title when the metadata is known, otherwise the DOI."""
    meta = meta or {}
    title = clean_name(meta.get("title", ""))
    if not title:
        return clean_name(re.sub(r"[^\w.-]", "_", doi), 120) or "paper"
    authors = meta.get("authors") or []
    family = clean_name(str(authors[0]).split(",")[0], 30) if authors else ""
    parts = [part for part in (family, clean_name(meta.get("year", ""), 4), title) if part]
    return "_".join(parts)


def _ascii(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if ch.isascii() and ch.isalnum())


def bibtex(entries: list[dict]) -> str:
    used: set[str] = set()
    blocks = []
    for entry in entries:
        authors = entry.get("authors") or []
        family = _ascii(str(authors[0]).split(",")[0]) if authors else ""
        words = re.findall(r"[A-Za-z]{4,}", entry.get("title", ""))
        key = (family or "paper").lower() + str(entry.get("year", "")) + (words[0].lower() if words else "")
        base, suffix = key, 0
        while key in used:
            suffix += 1
            key = f"{base}{chr(96 + suffix)}"
        used.add(key)
        pages = str(entry.get("pages", "")).replace("-", "--") if entry.get("pages") else ""
        venue = "booktitle" if entry.get("type") in ("proceedings-article", "book-chapter") else "journal"
        fields = [("title", entry.get("title")), ("author", " and ".join(authors)), (venue, entry.get("journal")),
                  ("year", entry.get("year")), ("volume", entry.get("volume")), ("number", entry.get("issue")),
                  ("pages", pages), ("publisher", entry.get("publisher")), ("doi", entry.get("doi")),
                  ("file", entry.get("file"))]
        body = ",\n".join(f"  {name} = {{{str(value).replace('{', '(').replace('}', ')')}}}"
                          for name, value in fields if value)
        blocks.append(f"@{_BIB_TYPES.get(entry.get('type', ''), 'misc')}{{{key},\n{body}\n}}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def ris(entries: list[dict], root: Path) -> str:
    lines: list[str] = []
    for entry in entries:
        lines.append(f"TY  - {_RIS_TYPES.get(entry.get('type', ''), 'GEN')}")
        lines += [f"AU  - {author}" for author in entry.get("authors") or []]
        first, _, last = str(entry.get("pages", "")).partition("-")
        for tag, value in (("TI", entry.get("title")), ("T2", entry.get("journal")), ("PY", entry.get("year")),
                           ("VL", entry.get("volume")), ("IS", entry.get("issue")), ("SP", first), ("EP", last),
                           ("PB", entry.get("publisher")), ("DO", entry.get("doi")),
                           ("UR", "https://doi.org/" + entry["doi"] if entry.get("doi") else ""),
                           ("L1", str(root / entry["file"]) if entry.get("file") else "")):
            if value:
                lines.append(f"{tag}  - {value}")
        lines += ["ER  - ", ""]
    return "\n".join(lines)


class Library:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def entries(self) -> list[dict]:
        return common.read_json(self.root / INDEX, []) or []

    def find(self, doi: str) -> dict | None:
        """The stored paper for this DOI, as long as its file is still there."""
        wanted = doi.casefold()
        for entry in self.entries():
            if str(entry.get("doi", "")).casefold() == wanted and (self.root / str(entry.get("file", ""))).is_file():
                return entry
        return None

    def add(self, pdf: Path, doi: str, meta: dict | None, sha256: str) -> dict:
        """Copy the PDF in under a readable name, record it and refresh the exports."""
        existing = self.find(doi)
        if existing:
            return existing
        self.root.mkdir(parents=True, exist_ok=True)
        stem = file_stem(meta, doi)
        target = self.root / f"{stem}.pdf"
        number = 1
        while target.exists():
            number += 1
            target = self.root / f"{stem} ({number}).pdf"
        shutil.copyfile(pdf, target)
        meta = meta or {}
        entry = {"doi": doi, "title": meta.get("title", ""), "authors": list(meta.get("authors") or []),
                 "year": str(meta.get("year", "")), "journal": meta.get("journal", ""),
                 "volume": meta.get("volume", ""), "issue": meta.get("issue", ""), "pages": meta.get("pages", ""),
                 "publisher": meta.get("publisher", ""), "type": meta.get("type", ""), "file": target.name,
                 "sha256": sha256, "added_at": common.now_iso()}
        entries = [e for e in self.entries() if str(e.get("doi", "")).casefold() != doi.casefold()] + [entry]
        common.write_json(self.root / INDEX, entries)
        self.export(entries)
        return entry

    def export(self, entries: list[dict] | None = None) -> None:
        entries = self.entries() if entries is None else entries
        (self.root / EXPORTS["bib"]).write_text(bibtex(entries), encoding="utf-8")
        (self.root / EXPORTS["ris"]).write_text(ris(entries, self.root), encoding="utf-8")
        with (self.root / EXPORTS["csv"]).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["题目", "作者", "年份", "期刊/会议", "卷", "期", "页码", "DOI", "文件"])
            for e in entries:
                writer.writerow([e.get("title", ""), "; ".join(e.get("authors") or []), e.get("year", ""),
                                 e.get("journal", ""), e.get("volume", ""), e.get("issue", ""), e.get("pages", ""),
                                 e.get("doi", ""), e.get("file", "")])
