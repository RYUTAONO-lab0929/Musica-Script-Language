"""IMSLP metadata collector.

Policy (checked 2026-12-09, see docs/datasets/IMSLP.md):

* Metadata is read through the MediaWiki API (``/api.php``), which robots.txt
  does not disallow, at no more than one request every ``Crawl-delay`` seconds.
* Score/recording files are served from ``/images/`` and ``/imglnks/`` and the
  download handler ``Special:ImagefromIndex``; robots.txt disallows all of these
  for automated agents. The collector therefore records file metadata (size,
  remote SHA-1, MIME, licence, edition, performers) but does not fetch file
  bodies from IMSLP. Download attempts are opt-in (``--allow-downloads``); each
  URL is checked against robots.txt first and recorded as ``blocked_robots`` when
  disallowed. Redirects are never followed.
* Files a person downloaded manually (after accepting IMSLP's disclaimer) can be
  registered with ``import-file``: the remote SHA-1 is checked, the file is
  validated, SHA-256 is computed and the file is stored content-addressed.
"""

from .collector import CollectorConfig, collect
from .storage import CollectorStopped, StorageGuard

__all__ = ["CollectorConfig", "CollectorStopped", "StorageGuard", "collect"]
