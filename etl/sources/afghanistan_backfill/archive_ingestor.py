"""Sub-adapter B1: Pre-November 2024 Cricsheet archive ingestor for Afghanistan Men's matches."""

from __future__ import annotations

import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from etl.base import BaseIngestor, MatchBundle, SourcePriority
from etl.entity_resolution.resolver import EntityResolver
from etl.entity_resolution.taxonomy import normalize_name
from etl.sources.cricsheet.parser import parse_cricsheet_json


def _is_afghanistan_mens_match(data: dict[str, Any]) -> bool:
    info = data.get("info") or {}
    gender = str(info.get("gender") or "male").strip().lower()
    if gender != "male":
        return False
    teams = [normalize_name(str(t)) for t in (info.get("teams") or [])]
    return "afghanistan" in teams


class AfghanistanArchiveIngestor(BaseIngestor):
    """Filters and ingests Afghanistan Men's matches from pre-Nov 2024 Cricsheet archives."""

    source_name = "afg_backfill_archive"
    source_priority = SourcePriority.AFG_BACKFILL_ARCHIVE

    def __init__(self, archive_path: str | Path) -> None:
        self.archive_path = Path(archive_path)

    def iter_bundles(
        self,
        *,
        resolver: EntityResolver,
        limit: int | None = None,
    ) -> Iterator[MatchBundle]:
        yielded = 0
        if self.archive_path.is_file() and self.archive_path.suffix.lower() == ".zip":
            with zipfile.ZipFile(self.archive_path, "r") as zf:
                for member in sorted(n for n in zf.namelist() if n.lower().endswith(".json")):
                    if limit is not None and yielded >= limit:
                        break
                    raw_bytes = zf.read(member)
                    data = json.loads(raw_bytes.decode("utf-8"))
                    if not _is_afghanistan_mens_match(data):
                        continue
                    yield parse_cricsheet_json(
                        data,
                        source_match_id=Path(member).stem,
                        resolver=resolver,
                        source_name=self.source_name,
                        source_priority=self.source_priority,
                        raw_bytes=raw_bytes,
                    )
                    yielded += 1
        elif self.archive_path.is_dir():
            for json_file in sorted(self.archive_path.rglob("*.json")):
                if limit is not None and yielded >= limit:
                    break
                raw_bytes = json_file.read_bytes()
                data = json.loads(raw_bytes.decode("utf-8"))
                if not _is_afghanistan_mens_match(data):
                    continue
                yield parse_cricsheet_json(
                    data,
                    source_match_id=json_file.stem,
                    resolver=resolver,
                    source_name=self.source_name,
                    source_priority=self.source_priority,
                    raw_bytes=raw_bytes,
                )
                yielded += 1
        else:
            raise FileNotFoundError(f"Afghanistan archive path not found: {self.archive_path}")
