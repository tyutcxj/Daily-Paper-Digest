"""Refresh public research recommendations using the existing Zotero profile."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from .arxiv_fetcher import arxiv_key
from .conference_sources import fetch_conference_papers
from .personalized_recommender import _title_key
from .report_sources import fetch_technical_reports

logger = logging.getLogger(__name__)
CATALOG_PATH = Path("data/research_recommendations.json")
FEEDS = {
    "conferences": fetch_conference_papers,
    "reports": fetch_technical_reports,
}
PUBLIC_FIELDS = ("title", "url", "label", "date", "date_label", "pdf_url", "document_type")


def refresh_catalogs(recommender, today, *, min_score, max_results, path=CATALOG_PATH):
    """Replace successful feed snapshots and keep the last results for failed feeds."""
    current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    updated = current.copy()
    with ThreadPoolExecutor(max_workers=len(FEEDS)) as executor:
        requests = {kind: executor.submit(fetch, today) for kind, fetch in FEEDS.items()}
        for kind, request in requests.items():
            try:
                fetched = request.result()
                if not fetched:
                    logger.warning("研究推荐 %s 本次无来源可确认，保留上次结果", kind)
                    continue
                ranked = _rank_feeds(fetched, recommender, min_score, max_results)
            except Exception as error:
                logger.warning("研究推荐 %s 暂不可更新（%s），保留上次结果",
                               kind, type(error).__name__)
                continue
            updated[kind] = {**current.get(kind, {}), **ranked}

    if updated == current:
        return False

    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".tmp")
    pending.write_text(
        json.dumps(updated, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    pending.replace(path)
    return True


def _rank_feeds(feeds, recommender, min_score, max_results):
    selected = {source: [] for source in feeds}
    candidates = []
    seen = set()
    for source, papers in sorted(feeds.items()):
        for paper in sorted(papers, key=lambda entry: entry.get("date") or "", reverse=True):
            title = _title_key(paper.get("title") or "")
            if not title or not _public_link(paper.get("url")):
                continue
            identifier = arxiv_key(paper.get("id")) or paper["url"]
            if title in seen or identifier in seen:
                continue
            seen.update((title, identifier))
            candidates.append({**paper, "feed": source})

    ranked = recommender.rank_papers(candidates, top_n=len(candidates), min_score=min_score)
    for paper in ranked:
        matches = selected[paper["feed"]]
        if len(matches) >= max_results:
            continue
        public = {field: paper[field] for field in PUBLIC_FIELDS if paper.get(field)}
        if "pdf_url" in public and not _public_link(public["pdf_url"]):
            del public["pdf_url"]
        public["relevance_score"] = round(paper["relevance_score"], 4)
        matches.append(public)
    logger.info("研究推荐来源 %s：%d 篇候选，保留 %d 篇",
                ", ".join(selected), len(candidates), sum(map(len, selected.values())))
    return selected


def _public_link(value):
    if not isinstance(value, str):
        return False
    try:
        url = urlsplit(value)
        return url.scheme == "https" and bool(url.hostname) and url.username is None and url.password is None
    except ValueError:
        return False
