"""Incremental, resumable indexing of the corpora listed in `MANIFEST.json`.

Pass 1 (`index_corpora`) reads metadata. For every candidate (see `discover`) it stats the
files; a file whose size and mtime match the `files` table keeps its stored sha256, otherwise
it is hashed. The piece fingerprint covers the file hashes, the DCML metadata row and
`PARSER_VERSION`; an unchanged fingerprint means the candidate is skipped without parsing.
So a re-run only parses new or changed files, a dataset newly added to the manifest is picked
up on the next run, and an interrupted run continues where it stopped (work is committed every
`COMMIT_EVERY` candidates). `limit` caps how many candidates are *parsed* in one run.

Pass 2 (`compute_features`) derives features for pieces whose features are missing or were
computed from an older fingerprint, again bounded by `limit`.

The corpus files are only ever opened for reading. The only writes go to the index database.
A file that fails to parse is stored with `status = 'error'` and a one-line message (paths
inside it are relative); it is not retried until it changes.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from musicascript.corpus import features as feat
from musicascript.corpus.discover import Candidate, discover
from musicascript.corpus.formats import (
    FormatError,
    NotAScore,
    PieceInfo,
    dcml_info,
    looks_like_rntxt,
    parse_score,
    read_text,
    rntxt_info,
)
from musicascript.corpus.manifest import DatasetSpec, ManifestError, load_manifest, select
from musicascript.corpus.normalize import fold, meters_field
from musicascript.corpus.schema import connect, default_db_path

PARSER_VERSION = 1
COMMIT_EVERY = 25
HASH_CHUNK = 1024 * 1024

Progress = Callable[[str], None]


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class DatasetReport:
    name: str
    candidates: int = 0
    unchanged: int = 0
    parsed: int = 0
    pieces_ok: int = 0
    pieces_error: int = 0
    pieces_skipped: int = 0
    removed: int = 0
    complete: bool = False
    missing: bool = False
    error: str | None = None  # the dataset could not be scanned (e.g. broken metadata.tsv)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class IndexReport:
    datasets: list[DatasetReport] = field(default_factory=list)
    limit_reached: bool = False
    interrupted: bool = False
    seconds: float = 0.0

    @property
    def parsed(self) -> int:
        return sum(d.parsed for d in self.datasets)

    def as_dict(self) -> dict[str, Any]:
        return {
            "datasets": [d.as_dict() for d in self.datasets],
            "parsed": self.parsed,
            "limit_reached": self.limit_reached,
            "interrupted": self.interrupted,
            "seconds": round(self.seconds, 2),
        }


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(HASH_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _safe_message(exc: BaseException, ds_dir: Path) -> str:
    msg = f"{type(exc).__name__}: {exc}".replace("\n", " ")
    for p in {str(ds_dir), str(ds_dir.resolve())}:
        msg = msg.replace(p + "/", "").replace(p, "")
    return msg[:300]


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _upsert_dataset(con: sqlite3.Connection, s: DatasetSpec) -> None:
    con.execute(
        """INSERT INTO datasets(name, local_path, licence_name, licence_url, non_commercial,
             share_alike, licence_note, composers, url, commit_id, manifest_sha256, in_manifest)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,1)
           ON CONFLICT(name) DO UPDATE SET local_path=excluded.local_path,
             licence_name=excluded.licence_name, licence_url=excluded.licence_url,
             non_commercial=excluded.non_commercial, share_alike=excluded.share_alike,
             licence_note=excluded.licence_note, composers=excluded.composers, url=excluded.url,
             commit_id=excluded.commit_id, manifest_sha256=excluded.manifest_sha256,
             in_manifest=1""",
        (
            s.name,
            s.local_path,
            s.licence_name,
            s.licence_url,
            None if s.non_commercial is None else int(s.non_commercial),
            None if s.share_alike is None else int(s.share_alike),
            s.licence_note,
            json.dumps(list(s.composers), ensure_ascii=False),
            s.url,
            s.commit,
            s.manifest_sha256,
        ),
    )


class _FileHasher:
    """sha256 per file, reusing the stored hash when size and mtime are unchanged."""

    def __init__(self, con: sqlite3.Connection, dataset: str, ds_dir: Path) -> None:
        self.con, self.dataset, self.ds_dir = con, dataset, ds_dir
        self.pending: dict[str, tuple[int, int, str]] = {}
        self.hashed = 0

    def stat_hash(self, rel: str) -> str:
        st = (self.ds_dir / rel).stat()
        row = self.con.execute(
            "SELECT size, mtime_ns, sha256 FROM files WHERE dataset=? AND relpath=?",
            (self.dataset, rel),
        ).fetchone()
        if row is not None and row["size"] == st.st_size and row["mtime_ns"] == st.st_mtime_ns:
            return str(row["sha256"])
        digest = sha256_file(self.ds_dir / rel)
        self.hashed += 1
        self.pending[rel] = (st.st_size, st.st_mtime_ns, digest)
        return digest

    def flush(self) -> None:
        self.con.executemany(
            """INSERT INTO files(dataset, relpath, size, mtime_ns, sha256) VALUES (?,?,?,?,?)
               ON CONFLICT(dataset, relpath) DO UPDATE SET size=excluded.size,
                 mtime_ns=excluded.mtime_ns, sha256=excluded.sha256""",
            [(self.dataset, rel, *v) for rel, v in self.pending.items()],
        )
        self.pending.clear()


def _fingerprint(cand: Candidate, hasher: _FileHasher) -> str:
    h = hashlib.sha256(f"parser:{PARSER_VERSION}\n{cand.layout}\n{cand.context}\n".encode())
    for f in sorted(cand.files, key=lambda x: x.path):
        h.update(f"{f.path}\t{f.role}\t{f.format}\t{hasher.stat_hash(f.path)}\n".encode())
    return h.hexdigest()


def _parse_candidate(cand: Candidate, ds_dir: Path, spec: DatasetSpec) -> list[PieceInfo]:
    if cand.layout == "dcml":
        infos = [dcml_info(cand.metadata)]
    else:
        if cand.format == "rntxt" and cand.relpath.lower().endswith(".txt"):
            if not looks_like_rntxt(read_text(ds_dir / cand.relpath)):
                raise NotAScore("text file is not RomanText")
        infos = parse_score(ds_dir / cand.relpath, cand.format)
    for f in cand.files:
        if f.role != "harmony":
            continue
        for info in infos:
            info.has_harmony = True
        if f.format == "rntxt" and any(i.key is None or not i.composer for i in infos):
            _merge_analysis(infos, ds_dir / f.path)
    return _fill_composer(infos, spec, cand.relpath)


def _merge_analysis(infos: list[PieceInfo], path: Path) -> None:
    """Fill key/composer/title from a companion RomanText analysis (key_source says so)."""
    try:
        ana = rntxt_info(path)
    except (FormatError, OSError, ValueError):
        return
    for info in infos:
        if info.key is None and ana.key:
            info.key, info.key_source = ana.key, "rntxt-companion"
        if not info.composer and ana.composer:
            info.composer = ana.composer
        if not info.title and ana.title:
            info.title = ana.title
        if not info.meters and ana.meters:
            info.meters = ana.meters


def _fill_composer(infos: list[PieceInfo], spec: DatasetSpec, relpath: str) -> list[PieceInfo]:
    """Missing composer: the manifest's only composer, or a manifest composer named by a
    directory of the path (e.g. `Beethoven/...`)."""
    folded = {fold(c): c for c in spec.composers}
    dirs = [fold(part) for part in relpath.split("/")[:-1]]
    from_path = next(
        (
            name
            for d in dirs
            for key, name in folded.items()
            if key and (d == key or d.split(" ")[0] == key.split(" ")[-1])
        ),
        None,
    )
    for info in infos:
        if info.composer:
            continue
        if len(spec.composers) == 1:
            info.composer, info.extra["composer_from"] = spec.composers[0], "manifest"
        elif from_path:
            info.composer, info.extra["composer_from"] = from_path, "path"
    return infos


def _write_pieces(
    con: sqlite3.Connection,
    spec: DatasetSpec,
    cand: Candidate,
    fp: str,
    infos: list[PieceInfo],
    status: str,
    error: str | None,
) -> None:
    con.execute("DELETE FROM pieces WHERE dataset=? AND relpath=?", (spec.name, cand.relpath))
    files_json = json.dumps([f.__dict__ for f in cand.files], ensure_ascii=False)
    formats = meters_field(cand.formats)
    ts = now_iso()
    if not infos:
        infos = [PieceInfo()]
    for info in infos:
        key = f"{spec.name}:{cand.relpath}" + (f"#{info.fragment}" if info.fragment else "")
        con.execute(
            """INSERT INTO pieces(piece_key, dataset, relpath, fragment, files, fingerprint,
                 status, error, composer, composer_norm, title, form, format, formats, key,
                 key_source, key_signature, meter, meters, n_parts, instruments, n_measures,
                 length_qb, n_notes, has_harmony, extra, indexed_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                key,
                spec.name,
                cand.relpath,
                info.fragment,
                files_json,
                fp,
                status,
                error,
                info.composer,
                fold(info.composer),
                info.title,
                info.form,
                cand.format,
                formats,
                info.key,
                info.key_source,
                info.key_signature,
                info.meters[0] if info.meters else None,
                meters_field(info.meters),
                info.n_parts,
                json.dumps(info.instruments, ensure_ascii=False),
                info.n_measures,
                info.length_qb,
                info.n_notes,
                int(info.has_harmony),
                json.dumps(info.extra, ensure_ascii=False, sort_keys=True),
                ts,
            ),
        )


def _index_dataset(
    con: sqlite3.Connection,
    root: Path,
    spec: DatasetSpec,
    budget: list[int | None],
    progress: Progress | None,
) -> DatasetReport:
    rep = DatasetReport(spec.name)
    ds_dir = root / spec.local_path
    if not ds_dir.is_dir() or not _inside(ds_dir, root):
        rep.missing = True
        return rep
    try:
        candidates = discover(ds_dir)
    except (Exception, RecursionError) as e:  # recorded; the run continues with other datasets
        rep.error = _safe_message(e, ds_dir)
        return rep
    rep.candidates = len(candidates)
    hasher = _FileHasher(con, spec.name, ds_dir)
    seen: set[str] = set()
    stored = {
        r["relpath"]: r["fingerprint"]
        for r in con.execute(
            "SELECT relpath, fingerprint FROM pieces WHERE dataset=? GROUP BY relpath",
            (spec.name,),
        )
    }
    for cand in candidates:
        seen.add(cand.relpath)
        try:
            fp = _fingerprint(cand, hasher)
        except OSError as e:
            fp = "unreadable:" + _safe_message(e, ds_dir)
        if stored.get(cand.relpath) == fp:
            rep.unchanged += 1
            continue
        if budget[0] is not None and budget[0] <= 0:
            hasher.flush()
            return rep  # limit reached; the rest is picked up by the next run
        status, error, infos = "ok", None, []
        try:
            if cand.skip_reason:
                status, error = "skipped", cand.skip_reason
            elif fp.startswith("unreadable:"):
                raise OSError(fp.removeprefix("unreadable:"))
            else:
                infos = _parse_candidate(cand, ds_dir, spec)
        except NotAScore as e:
            status, error = "skipped", _safe_message(e, ds_dir)
        except (Exception, RecursionError) as e:  # recorded, never re-raised
            status, error = "error", _safe_message(e, ds_dir)
        _write_pieces(con, spec, cand, fp, infos, status, error)
        hasher.flush()
        rep.parsed += 1
        n = max(1, len(infos))
        if status == "ok":
            rep.pieces_ok += n
        elif status == "skipped":
            rep.pieces_skipped += n
        else:
            rep.pieces_error += 1
        if budget[0] is not None:
            budget[0] -= 1
        if rep.parsed % COMMIT_EVERY == 0:
            con.commit()
            if progress:
                progress(f"{spec.name}: {rep.parsed} parsed, {rep.unchanged} unchanged")
    hasher.flush()
    gone = [r for r in stored if r not in seen]
    for rel in gone:
        con.execute("DELETE FROM pieces WHERE dataset=? AND relpath=?", (spec.name, rel))
    rep.removed = len(gone)
    referenced = {
        f["path"]
        for r in con.execute("SELECT files FROM pieces WHERE dataset=?", (spec.name,))
        for f in json.loads(r["files"])
    }
    stale_files = [
        r["relpath"]
        for r in con.execute("SELECT relpath FROM files WHERE dataset=?", (spec.name,))
        if r["relpath"] not in referenced
    ]
    con.executemany(
        "DELETE FROM files WHERE dataset=? AND relpath=?", [(spec.name, r) for r in stale_files]
    )
    con.execute("UPDATE datasets SET last_scan_completed=? WHERE name=?", (now_iso(), spec.name))
    rep.complete = True
    return rep


def index_corpora(
    root: Path,
    *,
    db_path: Path | None = None,
    sources: Sequence[str] | None = None,
    limit: int | None = None,
    progress: Progress | None = None,
) -> IndexReport:
    """Pass 1: incremental metadata index of every (selected) manifest source."""
    import time

    t0 = time.monotonic()
    specs = load_manifest(root)
    chosen = select(specs, sources)
    if sources and not chosen:
        raise ManifestError(f"no manifest source matches {', '.join(sources)}")
    con = connect(db_path or default_db_path(root))
    report = IndexReport()
    run_id = con.execute(
        "INSERT INTO runs(started_at, status, sources, piece_limit) VALUES (?,?,?,?)",
        (now_iso(), "running", ",".join(sources or []), limit),
    ).lastrowid
    try:
        for s in specs:
            _upsert_dataset(con, s)
        if not sources:
            names = [s.name for s in specs]
            marks = ",".join("?" * len(names))
            con.execute(f"UPDATE datasets SET in_manifest=0 WHERE name NOT IN ({marks})", names)
        con.commit()
        budget: list[int | None] = [limit]
        for s in chosen:
            if progress:
                progress(f"indexing {s.name}")
            rep = _index_dataset(con, root, s, budget, progress)
            report.datasets.append(rep)
            con.commit()
            if not rep.complete and not rep.missing and rep.error is None:
                report.limit_reached = True
                break
        status = "limit" if report.limit_reached else "done"
    except KeyboardInterrupt:
        # Drop the uncommitted tail (at most COMMIT_EVERY candidates, possibly one half-written):
        # every committed candidate is complete, so the next run redoes exactly the rest.
        con.rollback()
        report.interrupted = True
        status = "interrupted"
    report.seconds = time.monotonic() - t0
    con.execute(
        "UPDATE runs SET finished_at=?, status=?, counts=? WHERE id=?",
        (now_iso(), status, json.dumps(report.as_dict()), run_id),
    )
    con.commit()
    con.close()
    return report


@dataclass
class FeatureReport:
    computed: int = 0
    errors: int = 0
    stale: int = 0
    remaining: int = 0
    interrupted: bool = False

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _files_unchanged(con: sqlite3.Connection, dataset: str, ds_dir: Path, files: list[Any]) -> bool:
    for f in files:
        row = con.execute(
            "SELECT size, mtime_ns FROM files WHERE dataset=? AND relpath=?", (dataset, f["path"])
        ).fetchone()
        try:
            st = (ds_dir / f["path"]).stat()
        except OSError:
            return False
        if row is None or row["size"] != st.st_size or row["mtime_ns"] != st.st_mtime_ns:
            return False
    return True


def compute_features(
    root: Path,
    *,
    db_path: Path | None = None,
    sources: Sequence[str] | None = None,
    limit: int | None = None,
    progress: Progress | None = None,
) -> FeatureReport:
    """Pass 2: derive features for indexed pieces that lack them (or whose files changed)."""
    con = connect(db_path or default_db_path(root))
    rep = FeatureReport()
    where = (
        "p.status='ok' AND (f.piece_id IS NULL OR f.fingerprint != p.fingerprint "
        "OR f.status NOT IN ('ok','error') "
        "OR COALESCE(json_extract(f.data, '$.version'), 0) != ?)"
    )
    params: list[Any] = [feat.FEATURES_VERSION]
    if sources:
        names = [s.name for s in select(load_manifest(root), sources)]
        if not names:
            con.close()
            raise ManifestError(f"no manifest source matches {', '.join(sources)}")
        where += f" AND p.dataset IN ({','.join('?' * len(names))})"
        params += names
    pending = con.execute(
        f"""SELECT p.id, p.dataset, p.fragment, p.files, p.fingerprint, d.local_path
            FROM pieces p JOIN datasets d ON d.name = p.dataset
            LEFT JOIN features f ON f.piece_id = p.id WHERE {where} ORDER BY p.id""",
        params,
    ).fetchall()
    rep.remaining = len(pending)
    try:
        for row in pending:
            if limit is not None and rep.computed + rep.errors + rep.stale >= limit:
                break
            ds_dir = root / row["local_path"]
            files = json.loads(row["files"])
            status, error = "ok", None
            data = json.dumps({"version": feat.FEATURES_VERSION})
            if not _files_unchanged(con, row["dataset"], ds_dir, files):
                status, error = "stale", "files changed since indexing; run `corpus index`"
                rep.stale += 1
            else:
                try:
                    data = json.dumps(feat.compute(ds_dir, files, row["fragment"]), sort_keys=True)
                    rep.computed += 1
                except (Exception, RecursionError) as e:
                    status, error = "error", _safe_message(e, ds_dir)
                    rep.errors += 1
            con.execute(
                """INSERT INTO features(piece_id, fingerprint, status, error, data, computed_at)
                   VALUES (?,?,?,?,?,?) ON CONFLICT(piece_id) DO UPDATE SET
                   fingerprint=excluded.fingerprint, status=excluded.status,
                   error=excluded.error, data=excluded.data, computed_at=excluded.computed_at""",
                (row["id"], row["fingerprint"], status, error, data, now_iso()),
            )
            done = rep.computed + rep.errors + rep.stale
            if done % COMMIT_EVERY == 0:
                con.commit()
                if progress:
                    progress(f"features: {done}/{len(pending)}")
    except KeyboardInterrupt:
        rep.interrupted = True
    rep.remaining -= rep.computed + rep.errors + rep.stale
    con.commit()
    con.close()
    return rep


__all__ = [
    "FormatError",
    "IndexReport",
    "FeatureReport",
    "compute_features",
    "index_corpora",
    "sha256_file",
]
