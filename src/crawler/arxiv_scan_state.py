"""Persist arXiv batch progress and identify papers already in the digest."""

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from .arxiv_fetcher import arxiv_key


def paper_keys(paper):
    return {arxiv_key(paper.get(field)) for field in ("id", "pdf_url", "doi")} - {""}


def utc_timestamp(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _announcement_time(value):
    try:
        announced = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return utc_timestamp(announced) if announced and announced.tzinfo else None


def read_history(directory: Path):
    """Load published IDs and infer the first cursor from the latest RSS-only issue."""
    archived_ids = set()
    last_batch = None
    for index, path in enumerate(sorted(directory.glob("papers_????-??-??.json"), reverse=True)):
        papers = json.loads(path.read_text(encoding="utf-8"))
        for paper in papers:
            archived_ids.update(paper_keys(paper))
        if index == 0:
            timestamps = {_announcement_time(paper.get("published")) for paper in papers}
            if len(timestamps) == 1:
                last_batch = timestamps.pop()
    return archived_ids, last_batch


@dataclass
class ScanState:
    checkpoints: dict[str, str]
    last_successful_scan_at: str | None = None

    @classmethod
    def load(cls, path: Path, categories, seed_batch=None):
        if not path.is_file():
            return cls({category: seed_batch for category in categories} if seed_batch else {})
        payload = json.loads(path.read_text(encoding="utf-8"))
        checkpoints = payload["rss_checkpoints"]
        if not isinstance(checkpoints, dict):
            raise ValueError("Invalid arXiv scan checkpoint")
        for timestamp in checkpoints.values():
            datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ")
        return cls(checkpoints, payload.get("last_successful_scan_at"))

    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        pending = path.with_suffix(".tmp")
        payload = {
            "last_successful_scan_at": self.last_successful_scan_at,
            "rss_checkpoints": self.checkpoints,
        }
        pending.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        pending.replace(path)
