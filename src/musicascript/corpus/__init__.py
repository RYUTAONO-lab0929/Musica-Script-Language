"""Local, incremental index over the external corpora listed in `<root>/MANIFEST.json` (#155).

The corpora are read-only; the SQLite index lives under the corpora root
(`_index/corpus_index.sqlite3`) and stores only metadata, derived numbers and paths relative
to each dataset. See docs/CORPUS_INDEX.md.
"""

from musicascript.corpus.indexer import (
    FeatureReport,
    IndexReport,
    compute_features,
    index_corpora,
)
from musicascript.corpus.manifest import DatasetSpec, ManifestError, load_manifest
from musicascript.corpus.query import QueryError, get_piece, query, stats
from musicascript.corpus.schema import DB_FILENAME, SCHEMA_VERSION, connect, default_db_path

__all__ = [
    "DB_FILENAME",
    "SCHEMA_VERSION",
    "DatasetSpec",
    "FeatureReport",
    "IndexReport",
    "ManifestError",
    "QueryError",
    "compute_features",
    "connect",
    "default_db_path",
    "get_piece",
    "index_corpora",
    "load_manifest",
    "query",
    "stats",
]
