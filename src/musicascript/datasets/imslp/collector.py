"""Resumable IMSLP metadata collection into an external storage root."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import functools
import json
import logging
import os
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

from .http import BASE, STOP_STATUSES, FetchError, PoliteClient, RobotsDisallowed, is_transient
from .storage import CollectorStopped, StorageGuard, log_event, now_iso, open_db
from .verify import CorruptFile, check_file, hashes
from .wikitext import PARSER_VERSION, clean, parse_composer, parse_work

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
    try_downloads: bool = False  # opt-in; even then every URL is checked against robots.txt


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
        {"action": "query", "prop": "revisions", "rvprop": "content", "titles": title},
        require=("query", "pages"),
    )
    pages = [p for p in data["query"]["pages"].values() if isinstance(p, dict)]
    page = pages[0] if pages else {"missing": ""}
    if "missing" in page:
        raise FetchError(f"composer category not found: {title}")
    text = _revision_text(page)
    if text is None:
        raise FetchError(f"composer category has no readable revision: {title}")
    _apply_composer(con, name, text)


def _revision_text(page: dict[str, Any]) -> str | None:
    revs = page.get("revisions")
    if not isinstance(revs, list) or not revs or not isinstance(revs[0], dict):
        return None
    text = revs[0].get("*")
    return text if isinstance(text, str) else None


def _apply_composer(con: sqlite3.Connection, name: str, text: str) -> None:
    info = parse_composer(text)
    title = f"Category:{name}"
    con.execute(
        """INSERT INTO composers(id,name,birth_date,death_date,birth_year,death_year,period,
             nationality,source_url,raw_wikitext,fetched_at,parser_version)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET name=excluded.name, birth_date=excluded.birth_date,
             death_date=excluded.death_date, birth_year=excluded.birth_year,
             death_year=excluded.death_year, period=excluded.period,
             nationality=excluded.nationality, source_url=excluded.source_url,
             raw_wikitext=excluded.raw_wikitext, fetched_at=excluded.fetched_at,
             parser_version=excluded.parser_version""",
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
            PARSER_VERSION,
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
        data = client.api(params, require=("query", "categorymembers"))
        for m in data["query"]["categorymembers"]:
            if not isinstance(m, dict) or "pageid" not in m or "title" not in m:
                continue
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


def _incomplete_pages(data: dict[str, Any], requested: Iterable[int] = ()) -> set[int]:
    """Page ids that must be asked for again: the response is incomplete if this is non-empty.

    These are pages returned without content and without a `missing`/`invalid` flag (MediaWiki
    does this when the response size limit is hit, and adds `continue`), and requested page ids
    absent from the response altogether. Such pages are never marked missing.
    """
    out: set[int] = set(requested)
    for page in data["query"]["pages"].values():
        if not isinstance(page, dict) or "pageid" not in page:
            continue
        out.discard(int(page["pageid"]))
        if "missing" in page or "invalid" in page:
            continue
        if _revision_text(page) is None:
            out.add(int(page["pageid"]))
    return out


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
        batch = pending[i : i + WORK_BATCH]
        while batch:  # re-ask for pages left out by the response size limit
            _checkpoint(guard)
            unresolved = _parse_work_batch(client, con, batch)
            if len(unresolved) >= len(batch):
                if unresolved:  # no progress: leave them 'listed' for a later run
                    log.warning("%d works returned without content; will retry", len(unresolved))
                break
            batch = unresolved


def _parse_work_batch(client: PoliteClient, con: sqlite3.Connection, batch: list[int]) -> list[int]:
    """Fetch and apply one batch; return page ids still unresolved (left 'listed')."""
    data = client.api(
        {
            "action": "query",
            "prop": "revisions",
            "rvprop": "content|ids",
            "pageids": "|".join(map(str, batch)),
        },
        require=("query", "pages"),
        cache_if=lambda d: not _incomplete_pages(d, batch),
    )
    wanted = set(batch)
    for page in data["query"]["pages"].values():
        if not isinstance(page, dict) or "pageid" not in page:
            continue
        pid = int(page["pageid"])
        if pid not in wanted:
            continue
        if "missing" in page or "invalid" in page:  # deleted / invalid page: do not retry
            con.execute(
                "UPDATE works SET status='missing', fetched_at=? WHERE pageid=?", (now_iso(), pid)
            )
            wanted.discard(pid)
            continue
        text = _revision_text(page)
        if text is None:
            continue  # truncated by the response size limit: stays 'listed'
        rev = page["revisions"][0]
        _apply_work(con, pid, page.get("title", ""), rev.get("revid"), text)
        wanted.discard(pid)
    con.commit()
    return [pid for pid in batch if pid in wanted]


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
            "UPDATE works SET status='redirect', title=?, revid=?, raw_wikitext=?, fetched_at=?,"
            " parser_version=? WHERE pageid=?",
            (clean(m.group(1)), revid, text, now_iso(), PARSER_VERSION, pid),
        )
        return
    w = parse_work(text)
    inf = w.info
    con.execute(
        """UPDATE works SET title=?, opus=?, composition_year=?, instrumentation=?,
           genre=?, piece_style=?, key=?, language=?, revid=?, raw_wikitext=?,
           status='parsed', fetched_at=?, parser_version=? WHERE pageid=?""",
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
            PARSER_VERSION,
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


def reparse_stored(con: sqlite3.Connection) -> int:
    """Re-apply the parsers to stored wikitext (no network); keeps parser fixes retroactive.

    Only rows parsed by another PARSER_VERSION (or before versions were recorded) are
    re-parsed. Returns the number of rows re-parsed.
    """
    stale = "raw_wikitext IS NOT NULL AND (parser_version IS NULL OR parser_version != ?)"
    n = 0
    for r in con.execute(
        f"SELECT id, raw_wikitext FROM composers WHERE {stale}", (PARSER_VERSION,)
    ).fetchall():
        _apply_composer(con, r["id"], r["raw_wikitext"])
        n += 1
    rows = con.execute(
        f"SELECT pageid, page_title, revid, raw_wikitext FROM works WHERE {stale}",
        (PARSER_VERSION,),
    ).fetchall()
    for r in rows:
        _apply_work(con, r["pageid"], r["page_title"] or "", r["revid"], r["raw_wikitext"])
        n += 1
    con.commit()
    return n


def _file_metadata(client: PoliteClient, guard: StorageGuard, con: sqlite3.Connection) -> None:
    rows = con.execute("SELECT id, file_name FROM files WHERE metadata_at IS NULL").fetchall()
    for i in range(0, len(rows), FILE_BATCH):
        _checkpoint(guard)
        titles: dict[str, list[int]] = {}
        for r in rows[i : i + FILE_BATCH]:  # one file name may appear on several work pages
            titles.setdefault(f"File:{r['file_name']}", []).append(r["id"])
        _imageinfo_batch(client, guard, con, titles)
        con.commit()


def _imageinfo_batch(
    client: PoliteClient,
    guard: StorageGuard,
    con: sqlite3.Connection,
    titles: dict[str, list[int]],
) -> None:
    """Fetch imageinfo for `titles` (title -> file row ids).

    On 5xx/network errors or 414 the batch is split and retried; single titles that still
    fail, and non-transient errors, are recorded per file. 401/403/429 and repeated failures
    stop the run (CollectorStopped, raised by the client).
    """
    try:
        data = client.api(
            {
                "action": "query",
                "prop": "imageinfo",
                "iiprop": "size|sha1|mime|url|timestamp",
                "titles": "|".join(titles),
            },
            require=("query", "pages"),
            count_failure=False,
        )
    except RobotsDisallowed:
        raise
    except FetchError as exc:
        if len(titles) > 1 and is_transient(exc):
            items = list(titles.items())
            half = len(items) // 2
            for part in (items[:half], items[half:]):
                _checkpoint(guard)
                _imageinfo_batch(client, guard, con, dict(part))
            return
        client.record_failure(exc)  # may raise CollectorStopped
        for title, fids in titles.items():
            for fid in fids:
                con.execute(
                    "UPDATE files SET error=? WHERE id=?", (f"metadata fetch failed: {exc}", fid)
                )
            log.error("file metadata failed for %s: %s", title, exc)
        return
    q = data["query"]
    norm = {
        n["from"]: n["to"]
        for n in q.get("normalized", [])
        if isinstance(n, dict) and "from" in n and "to" in n
    }
    by_title = {p["title"]: p for p in q["pages"].values() if isinstance(p, dict) and "title" in p}
    for title, fids in titles.items():
        page = by_title.get(norm.get(title, title))
        info = page.get("imageinfo") if page is not None and "missing" not in page else None
        if not isinstance(info, list) or not info or not isinstance(info[0], dict):
            for fid in fids:
                con.execute(
                    "UPDATE files SET metadata_at=?, error=? WHERE id=?",
                    (now_iso(), "file page missing on IMSLP", fid),
                )
            continue
        ii = info[0]
        url = str(ii.get("url", ""))
        for fid in fids:
            con.execute(
                """UPDATE files SET size_bytes=?, sha1_remote=?, mime=?, remote_url=?,
                   source_url=?, metadata_at=?, error=NULL WHERE id=?""",
                (
                    ii.get("size"),
                    ii.get("sha1"),
                    ii.get("mime"),
                    ("https:" + url) if url.startswith("//") else url,
                    str(ii.get("descriptionurl", "")).replace("http://", "https://"),
                    now_iso(),
                    fid,
                ),
            )


def _fsync_fd(fd: int) -> None:
    """Flush to stable storage; on macOS F_FULLFSYNC also flushes the drive's write cache."""
    full = getattr(fcntl, "F_FULLFSYNC", None)
    if full is not None:
        try:
            fcntl.fcntl(fd, full)
            return
        except OSError:
            pass  # not supported by this filesystem: fall back to fsync
    os.fsync(fd)


def _fsync_path(path: Path, *, directory: bool = False) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        _fsync_fd(fd)
    except OSError:
        if not directory:  # some filesystems cannot fsync a directory; data is already synced
            raise
    finally:
        os.close(fd)


def _copy_exclusive(src: Path, dest: Path) -> None:
    """Copy `src` into a *new* file `dest` (O_EXCL); FileExistsError if it already exists."""
    fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
            shutil.copyfileobj(inp, out, 1 << 20)
            out.flush()
            _fsync_fd(out.fileno())
    except BaseException:
        dest.unlink(missing_ok=True)  # the partial file is ours (O_EXCL succeeded)
        raise


RENAME_EXCL = 0x00000004  # <sys/stdio.h> on macOS


def _rename_excl(src: Path, dest: Path) -> bool:
    """Atomically rename without overwriting (macOS `renamex_np(RENAME_EXCL)`).

    Returns False when unavailable/unsupported here; raises FileExistsError if `dest` exists.
    """
    fn = getattr(_libc(), "renamex_np", None) if sys.platform == "darwin" else None
    if fn is None:
        return False
    if fn(os.fsencode(src), os.fsencode(dest), ctypes.c_uint(RENAME_EXCL)) == 0:
        return True
    err = ctypes.get_errno()
    if err == errno.EEXIST:
        raise FileExistsError(err, os.strerror(err), str(dest))
    if err in _UNSUPPORTED:
        return False
    raise OSError(err, os.strerror(err), str(dest))


@functools.cache
def _libc() -> Any:
    try:
        return ctypes.CDLL(None, use_errno=True)
    except OSError:
        return None


_UNSUPPORTED = (
    errno.EPERM,
    errno.ENOTSUP,
    errno.EOPNOTSUPP,
    errno.EXDEV,
    errno.EMLINK,
    errno.ENOSYS,
    errno.EINVAL,
)


def _publish(tmp: Path, dest: Path) -> str | None:
    """Move the complete, fsynced `tmp` to `dest` without overwriting (store lock held).

    Returns "moved" if `dest` is now `tmp`'s file (same content), "copied" if its bytes were
    copied (the caller must re-verify them), or None if `dest` already existed.

    Order: atomic exclusive rename, then hard link, then (volumes with neither, e.g. exFAT) a
    plain rename once `dest` is confirmed absent — safe because every writer publishes only
    while holding the store lock — and, only if even that fails because `tmp` is on another
    device, an O_EXCL copy. Only that last path can leave a partial `dest` after a crash; such
    a blob is not referenced by any row, `verify` reports it and the next store of that
    content quarantines it.
    """
    try:
        if _rename_excl(tmp, dest):
            _fsync_path(dest.parent, directory=True)
            return "moved"
        try:
            os.link(tmp, dest)
            how = "moved"
        except OSError as exc:
            if isinstance(exc, FileExistsError) or exc.errno not in _UNSUPPORTED:
                raise
            log.info("no exclusive rename or hard links here (%s); renaming under the lock", exc)
            how = _rename_locked(tmp, dest)
    except FileExistsError:
        return None
    _fsync_path(dest.parent, directory=True)
    return how


def _rename_locked(tmp: Path, dest: Path) -> str:
    """Plain rename after checking `dest` is absent; the store lock keeps other writers out."""
    if os.path.lexists(dest):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dest))
    try:
        os.rename(tmp, dest)
        return "moved"
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    _copy_exclusive(tmp, dest)
    return "copied"


STORE_LOCK = "store.lock"  # flock()ed while a blob is published or quarantined
STORE_LOCK_MARKER = "store.lock.excl"  # O_EXCL marker where flock() is not supported
STORE_LOCK_WAIT_S = 600.0
STORE_LOCK_POLL_S = 0.5
_NO_FLOCK = (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOLCK, errno.EINVAL, errno.ENOSYS)


@contextmanager
def _store_lock(
    root: Path,
    *,
    shared: bool = False,
    wait_s: float | None = None,
    poll_s: float | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[None]:
    """Hold the storage root's blob lock (all processes sharing `root`).

    Store and quarantine judge a blob by its content and then act on its *name*; without the
    lock, a writer still copying into a blob (the O_EXCL-copy fallback) could see another
    writer's in-progress copy as "bad, unreferenced" and quarantine it, or move aside a good
    blob published after it looked. Writers take the lock exclusively; `verify` takes it
    `shared`, so it never sees a half-published blob or a blob whose file row is not committed
    yet, and several `verify` runs may overlap. The lock is `flock()` on `<root>/store.lock`,
    which the kernel releases if the process dies. Where the volume does not support `flock()`,
    an `O_CREAT|O_EXCL` marker `<root>/store.lock.excl` is used instead (always exclusive, also
    when `shared`); a crash can leave that marker behind, and it then has to be removed by hand
    (the error shows the pid, time and host recorded in it and, on the same host, whether that
    process is still running). Waits up to `wait_s` (default STORE_LOCK_WAIT_S), or until a
    stop signal is requested, then raises CollectorStopped; a marker whose process is known to
    be gone ends the wait at once.

    Not re-entrant: a second `_store_lock` on the same root inside the first one (even in the
    same process or thread) waits for the first and then raises CollectorStopped.
    """
    deadline = time.monotonic() + (STORE_LOCK_WAIT_S if wait_s is None else wait_s)
    poll_s = STORE_LOCK_POLL_S if poll_s is None else poll_s
    fd = os.open(root / STORE_LOCK, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        op = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        flocked = _acquire_flock(fd, op, deadline, poll_s, sleep, root / STORE_LOCK)
    except BaseException:
        os.close(fd)
        raise
    if flocked:
        try:
            yield
        finally:
            os.close(fd)  # releases the flock
        return
    os.close(fd)
    marker = root / STORE_LOCK_MARKER
    _acquire_marker(marker, deadline, poll_s, sleep)
    try:
        yield
    finally:
        marker.unlink(missing_ok=True)


def _acquire_flock(
    fd: int, op: int, deadline: float, poll_s: float, sleep: Callable[[float], None], path: Path
) -> bool:
    """True once locked; False if this filesystem has no flock(); CollectorStopped on timeout."""
    while True:
        try:
            fcntl.flock(fd, op | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            pass  # held by another process (or another open file in this one)
        except OSError as exc:
            if exc.errno in _NO_FLOCK:
                log.info("flock() not supported here (%s); using an O_EXCL lock marker", exc)
                return False
            raise
        if _Stop.requested or time.monotonic() >= deadline:
            raise CollectorStopped(
                f"another process is writing to or verifying the store ({path} is locked)"
            )
        sleep(poll_s)


def _acquire_marker(
    marker: Path, deadline: float, poll_s: float, sleep: Callable[[float], None]
) -> None:
    while True:
        try:
            fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            owner, stale = _marker_owner(marker)
            if stale or _Stop.requested or time.monotonic() >= deadline:
                raise CollectorStopped(
                    f"store lock {marker} is held ({owner}); if no other collector, import or "
                    "verify is running (e.g. after a crash), remove that file and retry"
                ) from None
            sleep(poll_s)
            continue
        try:
            with os.fdopen(fd, "w") as f:
                f.write(f"pid {os.getpid()} at {now_iso()} host {socket.gethostname()}\n")
        except BaseException:
            marker.unlink(missing_ok=True)  # ours (O_EXCL succeeded): never leave it behind
            raise
        return


_MARKER_PID = re.compile(r"\bpid (\d+)\b")
_MARKER_HOST = re.compile(r"\bhost (\S+)")


def _pid_alive(pid: int) -> bool | None:
    """True/False if process `pid` on this host is running or not; None if it cannot be told."""
    if pid <= 0:  # os.kill(0, ...) would address our own process group
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by another user
    except OSError:
        return None
    return True


def _marker_owner(marker: Path) -> tuple[str, bool]:
    """Who wrote the lock marker (as recorded in it) and whether it is surely stale.

    Only a marker written on this host whose pid is not running counts as stale. Pid reuse can
    make a stale marker look alive, never the other way round.
    """
    try:
        text = marker.read_text(encoding="utf-8", errors="replace")[:200].strip()
    except OSError as exc:
        return f"owner unknown: {exc.strerror or exc}", False
    if not text:
        return "empty marker", False
    owner = f"written by {text}"
    pid_m, host_m = _MARKER_PID.search(text), _MARKER_HOST.search(text)
    if pid_m is None:
        return owner, False
    pid = int(pid_m.group(1))
    if host_m is None:
        return f"{owner}; no host recorded, so pid {pid} cannot be checked", False
    if host_m.group(1) != socket.gethostname():
        return f"{owner}; written on another host, so pid {pid} cannot be checked here", False
    alive = _pid_alive(pid)
    if alive is False:
        return f"{owner}; process {pid} is not running on this host, the marker is stale", True
    if alive:
        return f"{owner}; process {pid} is still running on this host", False
    return f"{owner}; could not check whether process {pid} is running", False


def _quarantine(root: Path, blob: Path) -> Path:
    """Move a bad, unreferenced blob aside (never delete). Returns its new path.

    Call with the store lock held (see `_store_lock`). Each target name is reserved first —
    by `renamex_np(RENAME_EXCL)`, else by creating an empty placeholder with O_EXCL that the
    rename then replaces — so an existing quarantined file is never overwritten.
    """
    qdir = root / "quarantine"
    qdir.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    n = 0
    while True:
        target = qdir / f"{blob.name}.{stamp}.{n}"
        try:
            if not _rename_excl(blob, target):
                os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
                try:
                    os.rename(blob, target)  # same volume; replaces only our placeholder
                except BaseException:
                    target.unlink(missing_ok=True)
                    raise
        except FileExistsError:
            n += 1
            continue
        _fsync_path(qdir, directory=True)
        return target


def store_file(
    guard: StorageGuard, con: sqlite3.Connection, file_id: int, src: Path, status: str
) -> str:
    """Verify `src` against the file row and store it content-addressed. Never overwrites.

    The slow part (hashing `src`, copying it to a staging file under ``incoming/`` on the
    same volume and re-hashing that copy) happens before the store lock is taken. Under the
    lock only an already existing blob is checked, the staged copy is published (normally a
    rename) and the file row is committed. CorruptFile rejects `src`; storage that cannot be
    written (an OSError on the storage side, store lock busy, stop requested) raises
    CollectorStopped.
    """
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
    # pid plus a random token: unique even across hosts sharing a marker-only volume
    staged = guard.root / "incoming" / f"{rel.name}.part-{os.getpid()}-{secrets.token_hex(8)}"
    try:
        try:
            _stage(src, staged, sha256)
            _checkpoint(guard)
            with _store_lock(guard.root, wait_s=guard.lock_wait_s):
                outcome = _store_blob(guard.root, con, rel, staged, sha256)
                con.execute(
                    "UPDATE files SET status=?, sha256=?, local_path=?, retrieved_at=?,"
                    " error=NULL WHERE id=?",
                    (status, sha256, str(rel), now_iso(), file_id),
                )
                con.commit()  # before the lock is released, so `verify` sees no orphan
        finally:
            staged.unlink(missing_ok=True)
    except OSError as exc:  # `_stage` turns errors reading `src` into CorruptFile
        raise CollectorStopped(f"cannot write to the store: {exc}") from exc
    return outcome


class SourceUnreadable(CorruptFile):
    """The file to be stored could not be read (it vanished, I/O error, permissions).

    `import-file` rejects the given file (exit 1); `collect` wrote the download itself, so
    there it is a storage problem and stops the run. The message names only the file name.
    """

    def __init__(self, src: Path, exc: OSError) -> None:
        super().__init__(f"cannot read {src.name}: {exc.strerror or type(exc).__name__}")


def _stage(src: Path, staged: Path, sha256: str) -> None:
    """Copy `src` to a new `staged` file (store's volume), flush it and check the copy's hash.

    Errors reading `src` (e.g. it vanished after hashing) raise SourceUnreadable; errors
    writing `staged` are OSErrors, i.e. the storage side.
    """
    try:
        inp = src.open("rb")
    except OSError as exc:
        raise SourceUnreadable(src, exc) from exc
    with inp:
        staged.parent.mkdir(parents=True, exist_ok=True)
        with staged.open("xb") as out:  # never reuse an existing file
            while True:
                try:
                    chunk = inp.read(1 << 20)
                except OSError as exc:
                    raise SourceUnreadable(src, exc) from exc
                if not chunk:
                    break
                out.write(chunk)
            out.flush()
            _fsync_fd(out.fileno())
    if hashes(staged)[1] != sha256:
        raise CorruptFile("staged copy does not match the source (changed while copying?)")


def _store_blob(root: Path, con: sqlite3.Connection, rel: Path, staged: Path, sha256: str) -> str:
    """Publish the verified `staged` copy as blob `rel` (store lock held).

    Returns "stored" if this call created the blob, else "duplicate".
    """
    dest = root / rel
    if dest.exists():
        if hashes(dest)[1] == sha256:
            return "duplicate"
        if _referenced(con, rel):
            raise CorruptFile(f"existing blob {rel} has wrong content; left untouched")
        # e.g. a partial copy left by a crash: nothing points at it, so move it aside
        moved = _quarantine(root, dest)
        log.warning("quarantined unreferenced bad blob %s -> %s", rel, moved)
        log_event(con, "warning", "quarantined bad blob", json.dumps({"blob": str(rel)}))
    dest.parent.mkdir(parents=True, exist_ok=True)
    how = _publish(staged, dest)  # None: created meanwhile by something outside the lock
    if how == "moved":
        return "stored"  # the very file whose hash _stage checked
    if hashes(dest)[1] != sha256:
        if how == "copied":  # only ever remove the blob this call just created
            dest.unlink(missing_ok=True)
            raise CorruptFile("copy verification failed; removed the new blob")
        raise CorruptFile(f"existing blob {rel} has wrong content; left untouched")
    return "stored" if how == "copied" else "duplicate"


def _referenced(con: sqlite3.Connection, rel: Path) -> bool:
    return (
        con.execute("SELECT 1 FROM files WHERE local_path=? LIMIT 1", (str(rel),)).fetchone()
        is not None
    )


_BLOB_NAME = re.compile(r"^[0-9a-f]{64}\.[A-Za-z0-9]+$")


def verify_store(con: sqlite3.Connection, root: Path, *, wait_s: float | None = None) -> list[str]:
    """Re-check stored files; return problems (empty list = all good).

    Checks every referenced blob (SHA-256 and format), and every file under ``files/``:
    unreferenced blobs (orphans, e.g. left by a crash), leftover ``.part-*`` temp files and
    blobs whose content hash does not match their name.

    Runs under the store lock in shared mode (see `_store_lock`): it waits up to `wait_s` for
    a writer that is publishing a blob, and writers wait for it. So a blob being published,
    or one whose file row is not committed yet, is never reported as ORPHAN or BAD. Staging
    copies under ``incoming/`` are not looked at.
    """
    with _store_lock(root, shared=True, wait_s=wait_s):
        return _verify_locked(con, root)


def _verify_locked(con: sqlite3.Connection, root: Path) -> list[str]:
    problems: list[str] = []
    digests: dict[str, str] = {}

    def sha(path: Path) -> str:
        key = str(path)
        if key not in digests:
            digests[key] = hashes(path)[1]
        return digests[key]

    referenced: set[str] = set()
    stored = con.execute(
        "SELECT DISTINCT sha256, local_path, format FROM files WHERE sha256 IS NOT NULL"
    ).fetchall()
    for r in stored:
        referenced.add(r["local_path"])
        p = root / r["local_path"]
        try:
            if sha(p) != r["sha256"]:
                raise CorruptFile("sha256 mismatch")
            check_file(p, r["format"])
        except (OSError, RuntimeError, CorruptFile) as exc:
            problems.append(f"BAD {r['local_path']}: {exc}")
    files_dir = root / "files"
    if files_dir.is_dir():
        for p in sorted(files_dir.rglob("*")):
            if not p.is_file() or p.is_symlink():
                continue
            rel = str(p.relative_to(root))
            if rel not in referenced:
                problems.append(f"ORPHAN {rel}: not referenced by any file row")
            if not _BLOB_NAME.match(p.name):
                if rel in referenced:
                    problems.append(f"BAD {rel}: unexpected blob name")
                continue
            try:
                if sha(p) != p.name.split(".", 1)[0]:
                    problems.append(f"BAD {rel}: content hash does not match blob name")
            except OSError as exc:
                problems.append(f"BAD {rel}: {exc}")
    return problems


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
        if not client.allowed(r["remote_url"]):  # before any space check: no I/O wasted
            con.execute(
                "UPDATE files SET status='blocked_robots', error=? WHERE id=?",
                ("robots.txt disallows automated download of this URL", r["id"]),
            )
            con.commit()
            continue
        _checkpoint(guard)  # stops on signal, unmount or when the reserve is already breached
        if (r["size_bytes"] or 0) > guard.headroom():
            _skip_space(con, r["id"], r["size_bytes"])
            continue
        tmp = guard.root / "incoming" / f"dl-{r['id']}.{r['format']}"
        try:
            body = client.get(r["remote_url"])
            client.failure_streak = 0
            if len(body) > guard.headroom():
                _skip_space(con, r["id"], len(body))
                continue
            try:
                tmp.write_bytes(body)
            except OSError as exc:  # the store, not the file: stop, keep the row retryable
                raise CollectorStopped(f"cannot write to the store: {exc}") from exc
            try:
                store_file(guard, con, r["id"], tmp, "downloaded")
            except (SourceUnreadable, OSError) as exc:
                # we wrote `tmp` ourselves: failing to read it back is the store's problem
                raise CollectorStopped(f"cannot read back from the store: {exc}") from exc
        except RobotsDisallowed:
            con.execute("UPDATE files SET status='blocked_robots' WHERE id=?", (r["id"],))
        except (FetchError, CorruptFile) as exc:
            con.execute(
                "UPDATE files SET status='failed', error=? WHERE id=?",
                (_row_error(exc, guard.root), r["id"]),
            )
            con.commit()
            if isinstance(exc, FetchError):
                if exc.status in STOP_STATUSES:
                    raise CollectorStopped(f"server refused access ({exc}); stopping") from exc
                if is_transient(exc):
                    client.record_failure(exc)  # 5xx/network in a row: safe stop
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
        con.commit()
    con.commit()


def _row_error(exc: BaseException, root: Path) -> str:
    """Error text for a file row's `error` column, without the storage root's absolute path."""
    text = str(exc)
    for prefix in {str(root), os.path.realpath(root)}:
        text = text.replace(prefix + os.sep, "").replace(prefix, "<root>")
    return text


def _skip_space(con: sqlite3.Connection, file_id: int, size: int | None) -> None:
    msg = f"{size} bytes would not fit above the free-space reserve"
    log.warning("skipping file %s: %s", file_id, msg)
    con.execute("UPDATE files SET status='skipped_space', error=? WHERE id=?", (msg, file_id))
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
    try:
        return _run(cfg, client or PoliteClient(cache_dir=guard.root / "cache" / "api"), guard, con)
    finally:
        con.close()  # also on unexpected errors: never leave the WAL database open


def _run(
    cfg: CollectorConfig, client: PoliteClient, guard: StorageGuard, con: sqlite3.Connection
) -> dict[str, Any]:
    client.log = lambda level, msg: getattr(log, level)(msg)
    client.should_stop = lambda: _Stop.requested
    free = guard.check()
    log_event(
        con,
        "info",
        "run started",
        json.dumps(
            {
                "composers": cfg.composers,
                "max_works": cfg.max_works,
                "downloads": cfg.try_downloads,
                "free_bytes": free,
                "reserve_bytes": guard.reserve_bytes(),
            }
        ),
    )
    stopped: str | None = None
    with _signals():
        try:
            client.load_robots()
            reparsed = reparse_stored(con)
            if reparsed:
                log.info("re-parsed %d stored pages with parser v%d", reparsed, PARSER_VERSION)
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
                con.commit()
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
        "works_missing": one("SELECT COUNT(*) FROM works WHERE status='missing'"),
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
