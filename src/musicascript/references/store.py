"""File-based reference library (ADR-0008).

Layout under the root (default `<MUSICASCRIPT_HOME>/references`, i.e.
`~/.musicascript/references`; override with `MUSICASCRIPT_REFERENCES` or an explicit root)::

    <root>/dossiers/<dossier-id>.json   # one self-contained dossier per request
    <root>/items/<item-id>.json         # shared item pool, one file per reference
    <root>/.lock                        # writers hold an exclusive flock while writing

Files are plain, sorted, indented JSON so a person can review and edit them. Every read is
size-limited and re-validated (ids, hashes and licence summary are recomputed), so a hand
edit that breaks an invariant is reported rather than trusted. Writes are atomic
(temporary file + `os.replace`). The root must not lie inside a MusicaScript checkout.
"""

from __future__ import annotations

import datetime
import errno
import fcntl
import json
import os
import stat
import tempfile
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from musicascript.references.models import (
    DOSSIER_ID_RE,
    ITEM_ID_RE,
    MAX_ITEMS,
    Dossier,
    DossierId,
    ItemResult,
    LicenceSummary,
    Outcome,
    ReferenceItem,
    RequestDescriptor,
    Sha256,
    is_looser,
    merge_item,
)

__all__ = [
    "DOSSIERS_DIR",
    "ENV_REFERENCES",
    "ITEMS_DIR",
    "LOCK_FILE",
    "MAX_ERRORS",
    "MAX_FILE_BYTES",
    "MAX_SUMMARY_BYTES",
    "MAX_LOC_CHARS",
    "AddReport",
    "DossierError",
    "DossierSummary",
    "ItemResult",  # re-exported from models for callers of the store
    "Outcome",  # re-exported
    "ReferenceStore",
    "default_root",
    "dump_json",
    "format_validation_error",
    "load_dossier_file",
    "load_item_file",
    "merge_into",
    "merge_item",  # re-exported
    "now_utc",
    "parse_item_input",
]

ENV_REFERENCES = "MUSICASCRIPT_REFERENCES"
MAX_FILE_BYTES = 8 * 1024 * 1024
# `summarize_dossiers` stops after reading this many bytes in one call (plus at most one file)
MAX_SUMMARY_BYTES = 32 * 1024 * 1024
DOSSIERS_DIR = "dossiers"
ITEMS_DIR = "items"
LOCK_FILE = ".lock"


class DossierError(ValueError):
    """A reference file could not be read, validated or written."""


def default_root() -> Path:
    """`$MUSICASCRIPT_REFERENCES`, else `<MUSICASCRIPT_HOME>/references`."""
    env = os.environ.get(ENV_REFERENCES)
    if env:
        return Path(env).expanduser()
    from musicascript.assets.config import home_dir

    return home_dir() / "references"


def _inside_checkout(path: Path) -> bool:
    """True if `path` is inside a MusicaScript source checkout (dossiers stay out of git)."""
    for d in (path, *path.parents):
        if (d / ".git").exists() and (d / "src" / "musicascript").is_dir():
            return True
    return False


def now_utc() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC).replace(microsecond=0)


def _read_json(path: Path, *, nofollow: bool = False) -> Any:
    """Parse one JSON file of at most MAX_FILE_BYTES.

    With `nofollow` the file is opened with `O_NOFOLLOW` and must be a regular file: a
    symlink is refused without being read, and the error names only the file itself (never
    the link's target or its contents).
    """
    if nofollow:
        raw = _read_regular_nofollow(path)
    else:
        try:
            with path.open("rb") as fh:
                raw = fh.read(MAX_FILE_BYTES + 1)
        except OSError as e:
            raise DossierError(f"{path.name}: cannot read: {e.strerror}") from e
    if len(raw) > MAX_FILE_BYTES:
        raise DossierError(f"{path.name}: larger than {MAX_FILE_BYTES} bytes")
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as e:
        raise DossierError(f"{path.name}: invalid JSON: {e}") from e


def _read_regular_nofollow(path: Path) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise DossierError(f"{path.name}: is a symlink; refused") from None
        raise DossierError(f"{path.name}: cannot read: {e.strerror}") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise DossierError(f"{path.name}: not a regular file; refused")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read(MAX_FILE_BYTES + 1)
    except OSError as e:
        raise DossierError(f"{path.name}: cannot read: {e.strerror}") from None
    finally:
        os.close(fd)


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite number {name} is not allowed")


MAX_ERRORS = 10
MAX_LOC_CHARS = 80


def format_validation_error(label: str, err: ValidationError) -> str:
    """One line per problem: `label: field.path: message`.

    Only the location and pydantic's message are shown (no input values, no doc URLs);
    long locations are truncated.
    """
    lines = []
    for e in err.errors(include_url=False, include_input=False)[:MAX_ERRORS]:
        loc = ".".join(str(p) for p in e["loc"]) or "<root>"
        if len(loc) > MAX_LOC_CHARS:
            loc = loc[: MAX_LOC_CHARS - 1] + "…"
        lines.append(f"{label}: {loc}: {e['msg']}")
    extra = err.error_count() - MAX_ERRORS
    if extra > 0:
        lines.append(f"{label}: ... and {extra} more")
    return "\n".join(lines)


def _validate[M: BaseModel](model: type[M], data: Any, label: str) -> M:
    if not isinstance(data, dict):
        raise DossierError(f"{label}: top level must be an object")
    try:
        return model.model_validate(data)
    except ValidationError as e:
        raise DossierError(format_validation_error(label, e)) from None


def dump_json(model: BaseModel) -> str:
    """Deterministic, human-editable JSON text for a dossier or item."""
    data = model.model_dump(mode="json", exclude_none=True)
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def load_dossier_file(path: Path, *, nofollow: bool = False) -> Dossier:
    """Load and fully validate one dossier file (any location; `nofollow`: see `_read_json`)."""
    return _validate(Dossier, _read_json(path, nofollow=nofollow), path.name)


def load_item_file(path: Path) -> ReferenceItem:
    return _validate(ReferenceItem, _read_json(path), path.name)


def parse_item_input(data: Any, label: str = "item") -> ReferenceItem:
    """A user-written item (JSON object), with or without `id`."""
    if not isinstance(data, dict):
        raise DossierError(f"{label}: top level must be an object")
    try:
        return ReferenceItem.from_input(data)
    except ValidationError as e:
        raise DossierError(format_validation_error(label, e)) from None
    except ValueError as e:
        raise DossierError(f"{label}: {e}") from None


# ----------------------------------------------------------------------- merging
@dataclass
class AddReport:
    results: list[ItemResult] = field(default_factory=list)

    def count(self, outcome: Outcome) -> int:
        return sum(1 for r in self.results if r.outcome == outcome)

    def to_dict(self) -> dict[str, Any]:
        return {
            "added": self.count("added"),
            "duplicate": self.count("duplicate"),
            "merged": self.count("merged"),
            "items": [{"id": r.id, "outcome": r.outcome, "note": r.note} for r in self.results],
        }


def merge_into(current: dict[str, ReferenceItem], new_items: Iterable[ReferenceItem]) -> AddReport:
    """Merge `new_items` into `current` (id -> item) in place."""
    report = AddReport()
    for it in new_items:
        old = current.get(it.id)
        if old is None:
            current[it.id] = it
            report.results.append(ItemResult(it.id, "added"))
        else:
            current[it.id], res = merge_item(old, it)
            report.results.append(res)
    return report


# ------------------------------------------------------------------------- store
@dataclass(frozen=True)
class DossierSummary:
    id: str
    request: dict[str, Any]
    items: int
    updated_at: str
    content_hash: str
    non_commercial: bool
    share_alike: bool
    no_derivatives: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}


class _DossierHead(BaseModel):
    """The top-level fields of a dossier file, for a listing: the items are only counted and
    their licence flags read, not validated (`load_dossier` validates everything)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    format_version: Literal["0.1.0"] = "0.1.0"
    id: DossierId
    request: RequestDescriptor
    updated_at: AwareDatetime
    content_hash: Sha256
    licence_summary: LicenceSummary
    items: list[Any] = Field(max_length=MAX_ITEMS)


def _raw_flag(items: list[Any], flag: str) -> bool:
    """True if any unvalidated item sets the licence flag (so a summary never under-reports)."""
    for it in items:
        lic = it.get("license") if isinstance(it, dict) else None
        if isinstance(lic, dict) and lic.get(flag) is True:
            return True
    return False


def _summary_error(dossier_id: str, error: str) -> DossierSummary:
    return DossierSummary(dossier_id, {}, 0, "", "", False, False, error=error)


class ReferenceStore:
    """The accumulating reference library on disk."""

    def __init__(self, root: Path | None = None, *, clock: Callable[[], Any] = now_utc) -> None:
        self.root = (root if root is not None else default_root()).expanduser()
        self._clock = clock

    # ----------------------------------------------------------------- paths
    @property
    def dossiers_dir(self) -> Path:
        return self.root / DOSSIERS_DIR

    @property
    def items_dir(self) -> Path:
        return self.root / ITEMS_DIR

    def dossier_path(self, dossier_id: str) -> Path:
        if not DOSSIER_ID_RE.match(dossier_id):
            raise DossierError(f"not a dossier id: {dossier_id!r}")
        return self.dossiers_dir / f"{dossier_id}.json"

    def item_path(self, item_id: str) -> Path:
        if not ITEM_ID_RE.match(item_id):
            raise DossierError(f"not an item id: {item_id!r}")
        return self.items_dir / f"{item_id}.json"

    # ----------------------------------------------------------------- writes
    def _check_root(self) -> None:
        resolved = self.root.resolve()
        if _inside_checkout(resolved):
            raise DossierError(
                "the reference root must not be inside a MusicaScript checkout "
                f"(set {ENV_REFERENCES} or MUSICASCRIPT_HOME)"
            )
        # The root itself may be a symlink (e.g. to an SSD); the entries inside it may not,
        # so writes cannot be redirected elsewhere.
        for name in (DOSSIERS_DIR, ITEMS_DIR, LOCK_FILE):
            if (self.root / name).is_symlink():
                raise DossierError(f"'{name}' in the reference root must not be a symlink")

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._check_root()
        self.root.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.root / LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    @staticmethod
    def _write_atomic(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _pool_merge(self, items: Iterable[ReferenceItem]) -> AddReport:
        """Merge into the shared pool; caller holds the lock."""
        report = AddReport()
        for it in items:
            p = self.item_path(it.id)
            if p.exists():
                merged, res = merge_item(load_item_file(p), it)
                if res.outcome == "merged":
                    self._write_atomic(p, dump_json(merged))
            else:
                self._write_atomic(p, dump_json(it))
                res = ItemResult(it.id, "added")
            report.results.append(res)
        return report

    def add_items(self, items: Iterable[ReferenceItem]) -> AddReport:
        """Add items to the shared pool (no dossier). Duplicates are not rewritten."""
        with self._locked():
            return self._pool_merge(list(items))

    def save_dossier(self, dossier: Dossier) -> tuple[Dossier, Path]:
        """Register the dossier's items in the pool and write the dossier.

        Licence restrictions the pool already holds for these items are merged into the
        saved dossier (it is rebuilt from the pooled items), so saving can never loosen a
        flag. Returns the dossier as saved and its path.
        """
        with self._locked():
            self._pool_merge(dossier.items)
            pooled = [load_item_file(self.item_path(it.id)) for it in dossier.items]
            saved = Dossier.build(
                dossier.request,
                [*dossier.items, *pooled],
                created_at=dossier.created_at,
                updated_at=dossier.updated_at,
            )
            p = self.dossier_path(saved.id)
            self._write_atomic(p, dump_json(saved))
            return saved, p

    def open_dossier(self, request: RequestDescriptor) -> tuple[Dossier, bool]:
        """Reuse the dossier for `request`, or create and save an empty one.

        Returns `(dossier, created)`.
        """
        with self._locked():
            p = self.dossier_path(request.dossier_id())
            if os.path.lexists(p):
                return load_dossier_file(p, nofollow=True), False
            d = Dossier.build(request, [], created_at=self._clock())
            self._write_atomic(p, dump_json(d))
            return d, True

    def append(self, dossier_id: str, items: Iterable[ReferenceItem]) -> tuple[Dossier, AddReport]:
        """Append items to an existing dossier (deduplicated) and to the shared pool.

        Items already in the dossier are not duplicated; licence flags only accumulate.
        The dossier is rewritten only if something changed.
        """
        new = list(items)
        with self._locked():
            p = self.dossier_path(dossier_id)
            if not os.path.lexists(p):
                raise DossierError(f"no dossier {dossier_id}")
            d = load_dossier_file(p, nofollow=True)
            pool_report = self._pool_merge(new)
            # the pool may already hold a more restrictive licence for an item: use it
            pooled = [load_item_file(self.item_path(r.id)) for r in pool_report.results]
            current = {it.id: it for it in d.items}
            report = merge_into(current, pooled)
            # ...and the dossier's own copy may be stricter than the pool (a hand-edited pool
            # file): keep the stricter flags and restore them in the pool, with a note.
            for i, (r, pool_item) in enumerate(zip(report.results, pooled, strict=True)):
                kept = current[r.id]
                if is_looser(pool_item.license, kept.license):
                    repaired = merge_item(pool_item, kept)[0]
                    self._write_atomic(self.item_path(r.id), dump_json(repaired))
                    note = "pool copy had a looser licence; kept the dossier's stricter flags"
                    report.results[i] = ItemResult(r.id, r.outcome, f"{note}; {r.note}".strip("; "))
            if all(r.outcome == "duplicate" for r in report.results):
                return d, report
            d = Dossier.build(
                d.request, current.values(), created_at=d.created_at, updated_at=self._clock()
            )
            self._write_atomic(p, dump_json(d))
            return d, report

    # ------------------------------------------------------------------ reads
    def _dossier_file(self, dossier_id: str) -> Path:
        """The path of an existing dossier file. Like the writers, reads refuse a symlinked
        `dossiers` directory; the file itself is opened with `O_NOFOLLOW` by the caller."""
        p = self.dossier_path(dossier_id)
        if self.dossiers_dir.is_symlink():
            raise DossierError(f"'{DOSSIERS_DIR}' in the reference root must not be a symlink")
        if not os.path.lexists(p):
            raise DossierError(f"no dossier {dossier_id}")
        return p

    def load_dossier(self, dossier_id: str) -> Dossier:
        """Load and fully validate a dossier; a symlinked file is refused, never followed."""
        return load_dossier_file(self._dossier_file(dossier_id), nofollow=True)

    def find_dossier(self, request: RequestDescriptor) -> Dossier | None:
        did = request.dossier_id()
        if not os.path.lexists(self.dossier_path(did)):
            return None
        return self.load_dossier(did)

    def load_item(self, item_id: str) -> ReferenceItem:
        p = self.item_path(item_id)
        if not p.exists():
            raise DossierError(f"no item {item_id}")
        return load_item_file(p)

    def dossier_ids(self) -> list[str]:
        """Ids of the dossier files, sorted. Symlinked files (and a symlinked `dossiers`
        directory) are left out: they are never read."""
        d = self.dossiers_dir
        if d.is_symlink() or not d.is_dir():
            return []
        with os.scandir(d) as it:
            return sorted(
                e.name[: -len(".json")]
                for e in it
                if e.name.endswith(".json")
                and DOSSIER_ID_RE.fullmatch(e.name[: -len(".json")])
                and not e.is_symlink()
            )

    def item_ids(self) -> list[str]:
        if not self.items_dir.is_dir():
            return []
        return sorted(
            p.stem
            for p in self.items_dir.iterdir()
            if p.suffix == ".json" and ITEM_ID_RE.match(p.stem)
        )

    def list_dossiers(self) -> list[DossierSummary]:
        """One summary per dossier file; a broken file is listed with its error."""
        out: list[DossierSummary] = []
        for did in self.dossier_ids():
            try:
                d = self.load_dossier(did)
            except DossierError as e:
                out.append(_summary_error(did, str(e)))
                continue
            out.append(
                DossierSummary(
                    id=d.id,
                    request=d.request.model_dump(exclude_none=True),
                    items=len(d.items),
                    updated_at=d.updated_at.isoformat(),
                    content_hash=d.content_hash,
                    non_commercial=d.licence_summary.non_commercial,
                    share_alike=d.licence_summary.share_alike,
                    no_derivatives=d.licence_summary.no_derivatives,
                )
            )
        return out

    def summarize_dossier(self, dossier_id: str) -> tuple[DossierSummary, int]:
        """A cheap summary of one dossier and the bytes read for it.

        Only the top-level fields are validated (id, request, dates, hash, licence summary)
        and the items are counted, not validated, so a file listed here can still fail
        `load_dossier`. A licence flag is set if the stored summary or any item sets it.
        A broken file gives a summary with `error`.
        """
        try:
            p = self._dossier_file(dossier_id)
            raw = _read_regular_nofollow(p)
        except DossierError as e:
            # refused or failed before any content was returned: nothing to charge
            return _summary_error(dossier_id, str(e)), 0
        # every byte read from here on is charged to the caller's budget, errors included
        if len(raw) > MAX_FILE_BYTES:
            msg = f"{p.name}: larger than {MAX_FILE_BYTES} bytes"
            return _summary_error(dossier_id, msg), len(raw)
        try:
            data = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
            head = _validate(_DossierHead, data, p.name)
            if head.id != dossier_id or head.id != head.request.dossier_id():
                raise DossierError(f"{p.name}: id does not match the file name or the request")
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as e:
            msg = str(e) if isinstance(e, DossierError) else f"{p.name}: invalid JSON: {e}"
            return _summary_error(dossier_id, msg), len(raw)
        ls = head.licence_summary
        return (
            DossierSummary(
                id=head.id,
                request=head.request.model_dump(exclude_none=True),
                items=len(head.items),
                updated_at=head.updated_at.isoformat(),
                content_hash=head.content_hash,
                non_commercial=ls.non_commercial or _raw_flag(head.items, "non_commercial"),
                share_alike=ls.share_alike or _raw_flag(head.items, "share_alike"),
                no_derivatives=ls.no_derivatives or _raw_flag(head.items, "no_derivatives"),
            ),
            len(raw),
        )

    def summarize_dossiers(
        self, limit: int, *, max_bytes: int = MAX_SUMMARY_BYTES
    ) -> tuple[list[DossierSummary], int, bool]:
        """Cheap summaries of at most `limit` dossiers in id order.

        Reading stops once `max_bytes` have been read (the file that crosses it is still
        listed). Returns `(summaries, number of dossier files, truncated)`.
        """
        ids = self.dossier_ids()
        out: list[DossierSummary] = []
        used = 0
        for did in ids[: max(limit, 0)]:
            if used >= max_bytes:
                break
            summary, n = self.summarize_dossier(did)
            out.append(summary)
            used += n
        return out, len(ids), len(out) < len(ids)
