"""SQLite + FTS5 Literature Vault for AgyPDF."""

from __future__ import annotations

import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from .pdf_engine import extract_metadata, format_bibtex


def default_vault_db_path() -> Path:
    override = os.environ.get("AGYPDF_DB_PATH")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "agypdf" / "vault.db"


@dataclass
class PaperRecord:
    id: int
    path: str
    title: str
    authors: str
    year: str
    doi: str
    cite_key: str
    tags: str
    notes: str
    linked_calc_dir: str
    linked_molecule: str
    page_count: int
    mtime: float
    snippet: str = ""

    def to_bibtex(self) -> str:
        return format_bibtex(
            cite_key=self.cite_key,
            title=self.title,
            authors=self.authors,
            year=self.year,
            doi=self.doi,
            file_path=self.path,
        )


class LiteratureVault:
    """Local SQLite + FTS5 full-text index for PDF papers and lecture decks."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else default_vault_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS papers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                authors TEXT NOT NULL DEFAULT '',
                year TEXT NOT NULL DEFAULT '',
                doi TEXT NOT NULL DEFAULT '',
                cite_key TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                linked_calc_dir TEXT NOT NULL DEFAULT '',
                linked_molecule TEXT NOT NULL DEFAULT '',
                page_count INTEGER NOT NULL DEFAULT 0,
                mtime REAL NOT NULL DEFAULT 0,
                full_text TEXT NOT NULL DEFAULT '',
                indexed_at REAL NOT NULL DEFAULT 0
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(
                title, authors, doi, cite_key, tags, notes, full_text,
                content='papers', content_rowid='id'
            );
            CREATE TRIGGER IF NOT EXISTS papers_ai AFTER INSERT ON papers BEGIN
                INSERT INTO papers_fts(rowid, title, authors, doi, cite_key, tags, notes, full_text)
                VALUES (new.id, new.title, new.authors, new.doi, new.cite_key, new.tags, new.notes, new.full_text);
            END;
            CREATE TRIGGER IF NOT EXISTS papers_ad AFTER DELETE ON papers BEGIN
                INSERT INTO papers_fts(papers_fts, rowid, title, authors, doi, cite_key, tags, notes, full_text)
                VALUES ('delete', old.id, old.title, old.authors, old.doi, old.cite_key, old.tags, old.notes, old.full_text);
            END;
            CREATE TRIGGER IF NOT EXISTS papers_au AFTER UPDATE ON papers BEGIN
                INSERT INTO papers_fts(papers_fts, rowid, title, authors, doi, cite_key, tags, notes, full_text)
                VALUES ('delete', old.id, old.title, old.authors, old.doi, old.cite_key, old.tags, old.notes, old.full_text);
                INSERT INTO papers_fts(rowid, title, authors, doi, cite_key, tags, notes, full_text)
                VALUES (new.id, new.title, new.authors, new.doi, new.cite_key, new.tags, new.notes, new.full_text);
            END;
            CREATE TABLE IF NOT EXISTS watched_dirs (
                path TEXT PRIMARY KEY
            );
            """
        )
        self._conn.commit()

    def add_watched_dir(self, directory: Path) -> None:
        self._conn.execute("INSERT OR IGNORE INTO watched_dirs(path) VALUES (?)", (str(Path(directory).resolve()),))
        self._conn.commit()

    def list_watched_dirs(self) -> list[str]:
        rows = self._conn.execute("SELECT path FROM watched_dirs ORDER BY path").fetchall()
        return [r["path"] for r in rows]

    def index_pdf(self, pdf_path: Path, force: bool = False) -> PaperRecord:
        p = Path(pdf_path).resolve()
        mtime = p.stat().st_mtime if p.exists() else 0.0
        existing = self._conn.execute("SELECT * FROM papers WHERE path = ?", (str(p),)).fetchone()
        if existing and not force and abs(existing["mtime"] - mtime) < 1e-3:
            return self._row_to_record(existing)

        meta = extract_metadata(p)
        now = time.time()
        if existing:
            self._conn.execute(
                """
                UPDATE papers
                SET page_count = ?, mtime = ?, full_text = ?, indexed_at = ?,
                    doi = CASE WHEN doi = '' THEN ? ELSE doi END,
                    year = CASE WHEN year = '' THEN ? ELSE year END
                WHERE id = ?
                """,
                (meta.page_count, mtime, meta.full_text, now, meta.doi, meta.year, existing["id"]),
            )
        else:
            self._conn.execute(
                """
                INSERT INTO papers(
                    path, title, authors, year, doi, cite_key, page_count, mtime, full_text, indexed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(p),
                    meta.title,
                    meta.authors,
                    meta.year,
                    meta.doi,
                    meta.cite_key,
                    meta.page_count,
                    mtime,
                    meta.full_text,
                    now,
                ),
            )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM papers WHERE path = ?", (str(p),)).fetchone()
        return self._row_to_record(row)

    def index_directory(self, directory: Path, recursive: bool = True) -> int:
        root = Path(directory).resolve()
        self.add_watched_dir(root)
        pattern = "**/*.pdf" if recursive else "*.pdf"
        count = 0
        for pdf in sorted(root.glob(pattern)):
            if pdf.is_file():
                self.index_pdf(pdf)
                count += 1
        return count

    def get_by_path(self, pdf_path: Path) -> PaperRecord | None:
        row = self._conn.execute("SELECT * FROM papers WHERE path = ?", (str(Path(pdf_path).resolve()),)).fetchone()
        return self._row_to_record(row) if row else None

    def update_metadata(
        self,
        paper_id: int,
        *,
        title: str | None = None,
        authors: str | None = None,
        year: str | None = None,
        doi: str | None = None,
        cite_key: str | None = None,
        tags: str | None = None,
        notes: str | None = None,
        linked_calc_dir: str | None = None,
        linked_molecule: str | None = None,
    ) -> PaperRecord | None:
        fields: dict[str, str] = {}
        for k, v in (
            ("title", title),
            ("authors", authors),
            ("year", year),
            ("doi", doi),
            ("cite_key", cite_key),
            ("tags", tags),
            ("notes", notes),
            ("linked_calc_dir", linked_calc_dir),
            ("linked_molecule", linked_molecule),
        ):
            if v is not None:
                fields[k] = v
        if not fields:
            return None
        assignments = ", ".join(f"{k} = ?" for k in fields)
        values = list(fields.values()) + [paper_id]
        self._conn.execute(f"UPDATE papers SET {assignments} WHERE id = ?", values)
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
        return self._row_to_record(row) if row else None

    def search(self, query: str = "", tag: str = "", limit: int = 200) -> list[PaperRecord]:
        q = (query or "").strip()
        t = (tag or "").strip().lower()
        if not q:
            rows = self._conn.execute("SELECT * FROM papers ORDER BY indexed_at DESC LIMIT ?", (limit,)).fetchall()
            recs = [self._row_to_record(r) for r in rows]
        else:
            tokens = [tok.replace('"', "") for tok in q.split() if tok.strip()]
            fts_q = " ".join(f'"{tok}"*' for tok in tokens)
            try:
                rows = self._conn.execute(
                    """
                    SELECT p.*, snippet(papers_fts, 6, '[', ']', '...', 14) AS snip
                    FROM papers_fts
                    JOIN papers p ON p.id = papers_fts.rowid
                    WHERE papers_fts MATCH ?
                    ORDER BY bm25(papers_fts)
                    LIMIT ?
                    """,
                    (fts_q, limit),
                ).fetchall()
                recs = [self._row_to_record(r, r["snip"] or "") for r in rows]
            except sqlite3.OperationalError:
                like = f"%{q}%"
                rows = self._conn.execute(
                    """
                    SELECT * FROM papers
                    WHERE title LIKE ? OR authors LIKE ? OR doi LIKE ? OR cite_key LIKE ? OR notes LIKE ? OR full_text LIKE ?
                    ORDER BY indexed_at DESC LIMIT ?
                    """,
                    (like, like, like, like, like, like, limit),
                ).fetchall()
                recs = [self._row_to_record(r) for r in rows]
        if t:
            recs = [r for r in recs if t in [x.strip().lower() for x in r.tags.split(",") if x.strip()]]
        return recs

    def export_bibtex(self, records: list[PaperRecord] | None = None) -> str:
        recs = self.search(limit=10000) if records is None else records
        return "\n\n".join(r.to_bibtex() for r in recs)

    def append_to_bib_file(self, record: PaperRecord, bib_path: Path) -> bool:
        """Append a record's BibTeX entry to bib_path if cite_key is not already present."""
        bp = Path(bib_path)
        existing = bp.read_text(encoding="utf-8", errors="replace") if bp.exists() else ""
        if f"{{{record.cite_key}," in existing:
            return False
        prefix = "\n\n" if existing and not existing.endswith("\n\n") else ""
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(existing + prefix + record.to_bibtex() + "\n", encoding="utf-8")
        return True

    @staticmethod
    def _row_to_record(row: sqlite3.Row, snippet: str = "") -> PaperRecord:
        return PaperRecord(
            id=int(row["id"]),
            path=str(row["path"]),
            title=str(row["title"]),
            authors=str(row["authors"]),
            year=str(row["year"]),
            doi=str(row["doi"]),
            cite_key=str(row["cite_key"]),
            tags=str(row["tags"]),
            notes=str(row["notes"]),
            linked_calc_dir=str(row["linked_calc_dir"]),
            linked_molecule=str(row["linked_molecule"]),
            page_count=int(row["page_count"]),
            mtime=float(row["mtime"]),
            snippet=snippet,
        )
