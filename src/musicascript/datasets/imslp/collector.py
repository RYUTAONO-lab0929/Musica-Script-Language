"""Resumable IMSLP metadata collection into an external storage root."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

from .http import BASE, FetchError, PoliteClient, RobotsDisallowed
from .storage import CollectorStopped, StorageGuard, log_event, now_iso, open_db
from .verify import CorruptFile, check_file, hashes
from .wikitext import clean, parse_composer, parse_work

log = logging.getLogger("musicascript.imslp")

WORK_BATCH = 20  # pages per revisions request
FILE_BATCH = 20  # titles per imageinfo request (long URLs made IMSLP return 502)
SCORE_FORMATS = {"pdf", "xml", "musicxml", "mxl", "mei", "mid", "midi"}
AUDIO_FORMATS = {"wav", "flac", "mp3", "ogg", "aif", "aiff"}


@dataclass
class CollectorConfig:
    root: Path
    composers: list[str]
    max_works: int | None = 10  # per composer; None = all listed works
    formats: set[str] = field(default_factory=lambda: SCORE_FORMATS | AUDIO_FORMATS)
    try_downloads: bool = True  # still subject to robots.txt


def wiki_url(title: str) -> str:
    return f"{BASE}/wiki/{title.replace(' ', '_')}"


def display_name(category_name: str) -> str:
    if "," in category_name:
        last, first = (p.strip() for p in category_name.split(",", 1))
        return f"{first} {last}"
    return category_name


class _Stop:
    requested = False


@contextmanager
def _signals() -> Iterator[None]:
    def handler(signum: int, frame: FrameType | None) -> None:
        _Stop.requested = True
        log.warning("stop requested by signal %s; finishing current step", signum)

    old = {s: signal.signal(s, handler) for s in (signal.SIGINT, signal.SIGTERM)}
    _Stop.requested = False
    try:
        yield
    finally:
        for s, h in old.items():
            signal.signal(s, h)


def _checkpoint(guard: StorageGuard, incoming: int = 0) -> None:
    if _Stop.requested:
        raise CollectorStopped("stop requested")
    guard.check(incoming)


def _continue_token(data: dict[str, Any], key: str) -> str | None:
    for block in ("continue", "query-continue"):
        c = data.get(block)
        if isinstance(c, dict):
            if key in c:
                return str(c[key])
            inner = c.get("categorymembers")
            if isinstance(inner, dict) and key in inner:
                return str(inner[key])
    return None


def _composer(client: PoliteClient, con: sqlite3.Connection, name: str) -> None:
    row = con.execute("SELECT fetched_at FROM composers WHERE id=?", (name,)).fetchone()
    if row and row["fetched_at"]:
        return
    title = f"Category:{name}"
    data = client.api(
        {"action": "query", "prop": "revisions", "rvprop": "content", "titles": title}
    )
    page = next(iter(data["query"]["pages"].values()))
    if "missing" in page:
        raise FetchError(f"composer category not found: {title}")
    _apply_composer(con, name, page["revisions"][0]["*"])


def _apply_composer(con: sqlite3.Connection, name: str, text: str) -> None:
    info = parse_composer(text)
    title = f"Category:{name}"
    con.execute(
        """INSERT INTO composers(id,name,birth_date,death_date,birth_year,death_year,period,
             nationality,source_url,raw_wikitext,fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET name=excluded.name, birth_date=excluded.birth_date,
             death_date=excluded.death_date, birth_year=excluded.birth_year,
             death_year=excluded.death_year, period=excluded.period,
             nationality=excluded.nationality, source_url=excluded.source_url,
             raw_wikitext=excluded.raw_wikitext, fetched_at=excluded.fetched_at""",
        (
            name,
            display_name(name),
            info.birth_date,
            info.death_date,
            info.birth_year,
            info.death_year,
            info.period,
            info.nationality,
            wiki_url(title),
            text,
            now_iso(),
        ),
    )
    con.commit()


def _list_works(
    client: PoliteClient, guard: StorageGuard, con: sqlite3.Connection, name: str, cap: int | None
) -> None:
    while True:
        row = con.execute(
            "SELECT list_continue, list_done FROM composers WHERE id=?", (name,)
        ).fetchone()
        have = con.execute("SELECT COUNT(*) FROM works WHERE composer_id=?", (name,)).fetchone()[0]
        if row["list_done"] or (cap is not None and have >= cap):
            return
        _checkpoint(guard)
        params = {
            "action": "query",
            "list": "categorymembers",
            "cmnamespace": "0",
            "cmtitle": f"Category:{name}",
            "cmlimit": str(min(50, cap - have) if cap is not None else 50),
        }
        if row["list_continue"]:
            params["cmcontinue"] = row["list_continue"]
        data = client.api(params)
        for m in data["query"]["categorymembers"]:
            con.execute(
                "INSERT OR IGNORE INTO works(pageid, composer_id, page_title, source_url, status)"
                " VALUES (?,?,?,?, 'listed')",
                (m["pageid"], name, m["title"], wiki_url(m["title"])),
            )
        token = _continue_token(data, "cmcontinue")
        con.execute(
            "UPDATE composers SET list_continue=?, list_done=? WHERE id=?",
            (token, 0 if token else 1, name),
        )
        con.commit()


def _recording_year(f: dict[str, str]) -> str | None:
    for k, v in f.items():
        if re.search(r"record|year", k, re.I) and re.search(r"\d{4}", v):
            return clean(v)
    return None


def _parse_works(
    client: PoliteClient, guard: StorageGuard, con: sqlite3.Connection, name: str, cap: int | None
) -> None:
    q = "SELECT pageid FROM works WHERE composer_id=? AND status='listed' ORDER BY rowid"
    pending = [r[0] for r in con.execute(q, (name,))]
    if cap is not None:
        done = con.execute(
            "SELECT COUNT(*) FROM works WHERE composer_id=? AND status!='listed'", (name,)
        ).fetchone()[0]
        pending = pending[: max(0, cap - done)]
    for i in range(0, len(pending), WORK_BATCH):
        _checkpoint(guard)
        batch = pending[i : i + WORK_BATCH]
        data = client.api(
            {
                "action": "query",
                "prop": "revisions",
                "rvprop": "content|ids",
                "pageids": "|".join(map(str, batch)),
            }
        )
        for page in data["query"]["pages"].values():
            pid = int(page["pageid"]) if "pageid" in page else None
            if pid is None or "revisions" not in page:
                continue
            rev = page["revisions"][0]
            _apply_work(con, pid, page.get("title", ""), rev.get("revid"), rev.get("*", ""))
        con.commit()


REDIRECT = re.compile(r"^\s*#REDIRECT\s*\[\[([^\]]+)\]\]", re.I)


def file_kind(fmt: str, template_kind: str) -> str:
    if fmt in AUDIO_FORMATS:
        return "recording"
    if fmt in ("mid", "midi"):
        return "midi"
    return "score" if template_kind == "score" else "other"


def _apply_work(
    con: sqlite3.Connection, pid: int, page_title: str, revid: int | None, text: str
) -> None:
    m = REDIRECT.match(text)
    if m:  # e.g. a work now attributed to another composer
        con.execute(
            "UPDATE works SET status='redirect', title=?, revid=?, raw_wikitext=?, fetched_at=?"
            " WHERE pageid=?",
            (clean(m.group(1)), revid, text, now_iso(), pid),
        )
        return
    w = parse_work(text)
    inf = w.info
    con.execute(
        """UPDATE works SET title=?, opus=?, composition_year=?, instrumentation=?,
           genre=?, piece_style=?, key=?, language=?, revid=?, raw_wikitext=?,
           status='parsed', fetched_at=? WHERE pageid=?""",
        (
            inf.get("Work Title") or page_title,
            inf.get("Opus/Catalogue Number"),
            inf.get("Year/Date of Composition"),
            inf.get("Instrumentation"),
            inf.get("Genre Categories") or inf.get("Tags"),
            inf.get("Piece Style"),
            inf.get("Key"),
            inf.get("Language"),
            revid,
            text,
            now_iso(),
            pid,
        ),
    )
    for fe in w.files:
        f = fe.fields
        kind = file_kind(fe.fmt, fe.kind)
        con.execute(
            """INSERT INTO files(work_pageid, kind, file_name, section, description,
                 edition, editor, arranger, image_type, performers, recording_year,
                 license, misc_notes, format, source_url)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(work_pageid, file_name) DO UPDATE SET
                 kind=excluded.kind, section=excluded.section,
                 description=excluded.description, edition=excluded.edition,
                 editor=excluded.editor, arranger=excluded.arranger,
                 image_type=excluded.image_type, performers=excluded.performers,
                 recording_year=excluded.recording_year, license=excluded.license,
                 misc_notes=excluded.misc_notes, format=excluded.format""",
            (
                pid,
                kind,
                fe.file_name,
                fe.section,
                fe.description,
                clean(f.get("Publisher Information", "")) or None,
                clean(f.get("Editor", "")) or None,
                clean(f.get("Arranger", "")) or None,
                clean(f.get("Image Type", "")) or None,
                clean(f.get("Performers", "")) or None,
                _recording_year(f) if fe.kind == "recording" else None,
                clean(f.get("Copyright", "")) or None,
                clean(f.get("Misc. Notes", "")) or None,
                fe.fmt,
                wiki_url("File:" + fe.file_name),
            ),
        )


def reparse_stored(con: sqlite3.Connection) -> None:
    """Re-apply the parsers to stored wikitext (no network); keeps parser fixes retroactive."""
    for r in con.execute(
        "SELECT id, raw_wikitext FROM composers WHERE raw_wikitext IS NOT NULL"
    ).fetchall():
        _apply_composer(con, r["id"], r["raw_wikitext"])
    rows = con.execute(
        "SELECT pageid, page_title, revid, raw_wikitext FROM works WHERE raw_wikitext IS NOT NULL"
    ).fetchall()
    for r in rows:
        _apply_work(con, r["pageid"], r["page_title"] or "", r["revid"], r["raw_wikitext"])
    con.commit()


def _file_metadata(client: PoliteClient, guard: StorageGuard, con: sqlite3.Connection) -> None:
    rows = con.execute("SELECT id, file_name FROM files WHERE metadata_at IS NULL").fetchall()
    for i in range(0, len(rows), FILE_BATCH):
        _checkpoint(guard)
        _imageinfo_batch(
            client,
            guard,
            con,
            {f"File:{r['file_name']}": r["id"] for r in rows[i : i + FILE_BATCH]},
        )
        con.commit()


def _imageinfo_batch(
    client: PoliteClient, guard: StorageGuard, con: sqlite3.Connection, titles: dict[str, int]
) -> None:
    """Fetch imageinfo; on persistent errors split the batch, finally record per-file errors."""
    try:
        data = client.api(
            {
                "action": "query",
                "prop": "imageinfo",
                "iiprop": "size|sha1|mime|url|timestamp",
                "titles": "|".join(titles),
            }
        )
    except RobotsDisallowed:
        raise
    except FetchError as exc:
        if len(titles) > 1:
            items = list(titles.items())
            half = len(items) // 2
            for part in (items[:half], items[half:]):
                _checkpoint(guard)
                _imageinfo_batch(client, guard, con, dict(part))
            return
        fid = next(iter(titles.values()))
        con.execute("UPDATE files SET error=? WHERE id=?", (f"metadata fetch failed: {exc}", fid))
        log.error("file metadata failed for %s: %s", next(iter(titles)), exc)
        return
    q = data["query"]
    norm = {n["from"]: n["to"] for n in q.get("normalized", [])}
    by_title = {p["title"]: p for p in q["pages"].values()}
    for title, fid in titles.items():
        page = by_title.get(norm.get(title, title))
        if page is None or "missing" in page or not page.get("imageinfo"):
            con.execute(
                "UPDATE files SET metadata_at=?, error=? WHERE id=?",
                (now_iso(), "file page missing on IMSLP", fid),
            )
            continue
        ii = page["imageinfo"][0]
        url = ii.get("url", "")
        con.execute(
            """UPDATE files SET size_bytes=?, sha1_remote=?, mime=?, remote_url=?,
               source_url=?, metadata_at=?, error=NULL WHERE id=?""",
            (
                ii.get("size"),
                ii.get("sha1"),
                ii.get("mime"),
                ("https:" + url) if url.startswith("//") else url,
                ii.get("descriptionurl", "").replace("http://", "https://"),
                now_iso(),
                fid,
            ),
        )


def store_file(
    guard: StorageGuard, con: sqlite3.Connection, file_id: int, src: Path, status: str
) -> str:
    """Verify `src` against the file row and store it content-addressed. Never overwrites."""
    row = con.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    if row is None:
        raise KeyError(file_id)
    size = src.stat().st_size
    _checkpoint(guard, size)
    sha1, sha256 = hashes(src)
    if row["sha1_remote"] and sha1 != row["sha1_remote"]:
        raise CorruptFile(f"SHA-1 {sha1} does not match IMSLP's {row['sha1_remote']}")
    if row["size_bytes"] and size != row["size_bytes"]:
        raise CorruptFile(f"size {size} does not match IMSLP's {row['size_bytes']}")
    check_file(src, row["format"])
    rel = Path("files") / sha256[:2] / f"{sha256}.{row['format']}"
    dest = guard.root / rel
    if dest.exists():
        if hashes(dest)[1] != sha256:
            raise CorruptFile(f"existing blob {rel} has wrong content; left untouched")
        outcome = "duplicate"
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + f".part-{os.getpid()}")
        shutil.copyfile(src, tmp)
        with tmp.open("rb") as fh:
            os.fsync(fh.fileno())
        try:
            os.link(tmp, dest)  # fails if dest appeared meanwhile: never overwrite
        finally:
            tmp.unlink()
        if hashes(dest)[1] != sha256:
            raise CorruptFile("copy verification failed")
        outcome = "stored"
    con.execute(
        "UPDATE files SET status=?, sha256=?, local_path=?, retrieved_at=?, error=NULL WHERE id=?",
        (status, sha256, str(rel), now_iso(), file_id),
    )
    con.commit()
    return outcome


def _downloads(
    client: PoliteClient, guard: StorageGuard, con: sqlite3.Connection, cfg: CollectorConfig
) -> None:
    rows = con.execute(
        "SELECT id, remote_url, format, size_bytes FROM files "
        "WHERE status='metadata' AND remote_url IS NOT NULL"
    ).fetchall()
    for r in rows:
        if r["format"] not in cfg.formats:
            continue
        _checkpoint(guard, r["size_bytes"] or 0)
        if not client.allowed(r["remote_url"]):
            con.execute(
                "UPDATE files SET status='blocked_robots', error=? WHERE id=?",
                ("robots.txt disallows automated download of this URL", r["id"]),
            )
            continue
        tmp = guard.root / "incoming" / f"dl-{r['id']}.{r['format']}"
        try:
            tmp.write_bytes(client.get(r["remote_url"]))
            store_file(guard, con, r["id"], tmp, "downloaded")
        except RobotsDisallowed:
            con.execute("UPDATE files SET status='blocked_robots' WHERE id=?", (r["id"],))
        except (FetchError, CorruptFile) as exc:
            con.execute("UPDATE files SET status='failed', error=? WHERE id=?", (str(exc), r["id"]))
        finally:
            tmp.unlink(missing_ok=True)
    con.commit()


def setup_logging(root: Path) -> None:
    day = datetime.now(UTC).strftime("%Y%m%d")
    handler = logging.FileHandler(root / "logs" / f"collector-{day}.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def collect(
    cfg: CollectorConfig, client: PoliteClient | None = None, guard: StorageGuard | None = None
) -> dict[str, Any]:
    guard = guard or StorageGuard(cfg.root)
    guard.ensure_dirs()
    if not log.handlers:
        setup_logging(guard.root)
    con = open_db(guard.root)
    client = client or PoliteClient(cache_dir=guard.root / "cache" / "api")
    client.log = lambda level, msg: getattr(log, level)(msg)
    free = guard.check()
    log_event(
        con,
        "info",
        "run started",
        json.dumps(
            {
                "composers": cfg.composers,
                "max_works": cfg.max_works,
                "free_bytes": free,
                "reserve_bytes": guard.reserve_bytes(),
            }
        ),
    )
    stopped: str | None = None
    with _signals():
        try:
            client.load_robots()
            reparse_stored(con)
            for name in cfg.composers:
                _checkpoint(guard)
                try:
                    _composer(client, con, name)
                    _list_works(client, guard, con, name, cfg.max_works)
                    _parse_works(client, guard, con, name, cfg.max_works)
                except FetchError as exc:
                    log.error("composer %s failed: %s", name, exc)
                    log_event(
                        con,
                        "error",
                        "composer failed",
                        json.dumps({"composer": name, "error": str(exc)}),
                    )
                    continue
                log.info("composer %s: metadata up to date", name)
            _file_metadata(client, guard, con)
            if cfg.try_downloads:
                _downloads(client, guard, con, cfg)
        except CollectorStopped as exc:
            stopped = str(exc)
            log.warning("safe stop: %s", exc)
            try:
                log_event(con, "warning", "safe stop", stopped)
            except sqlite3.Error:
                pass
    summary = status(con, guard.root)
    summary["stopped"] = stopped
    summary["http_requests"] = client.requests_made
    try:
        log_event(con, "info", "run finished", json.dumps(summary))
    except sqlite3.Error:
        pass
    con.close()
    return summary


def _du(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        if p.is_file() and not p.is_symlink():
            total += p.stat().st_size
    return total


def status(con: sqlite3.Connection, root: Path) -> dict[str, Any]:
    def one(q: str) -> int:
        return int(con.execute(q).fetchone()[0])

    by_status = {
        r[0]: r[1] for r in con.execute("SELECT status, COUNT(*) FROM files GROUP BY status")
    }
    return {
        "composers": one("SELECT COUNT(*) FROM composers WHERE fetched_at IS NOT NULL"),
        "works_parsed": one("SELECT COUNT(*) FROM works WHERE status='parsed'"),
        "works_listed_pending": one("SELECT COUNT(*) FROM works WHERE status='listed'"),
        "works_redirected": one("SELECT COUNT(*) FROM works WHERE status='redirect'"),
        "score_files": one("SELECT COUNT(*) FROM files WHERE kind='score'"),
        "recording_files": one("SELECT COUNT(*) FROM files WHERE kind='recording'"),
        "midi_files": one("SELECT COUNT(*) FROM files WHERE kind='midi'"),
        "other_files": one("SELECT COUNT(*) FROM files WHERE kind='other'"),
        "files_by_status": by_status,
        "remote_bytes_described": one("SELECT COALESCE(SUM(size_bytes),0) FROM files"),
        "stored_files": one("SELECT COUNT(DISTINCT sha256) FROM files WHERE sha256 IS NOT NULL"),
        "metadata_errors": one(
            "SELECT COUNT(*) FROM files WHERE error IS NOT NULL AND status='metadata'"
        ),
        "metadata_fetch_failed": one(
            "SELECT COUNT(*) FROM files WHERE error LIKE 'metadata fetch failed%'"
        ),
        "failed_files": by_status.get("failed", 0),
        "bytes_on_disk": _du(root / "files") if (root / "files").exists() else 0,
        "state_bytes": sum(p.stat().st_size for p in root.glob("imslp_state.sqlite3*")),
        "cache_bytes": _du(root / "cache") if (root / "cache").exists() else 0,
    }
