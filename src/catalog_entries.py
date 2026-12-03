"""Select the public catalog entries shared by the reader and its build job."""

import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit

RECOMMENDATIONS_PATH = Path("data/research_recommendations.json")
READINGS_PATH = Path("data/research_readings.json")
CONFIGURED_REPORTS = Path(__file__).resolve().parent.parent / "config/model_reports.json"
RECOMMENDATION_LIMIT = 12


def public_https(value):
    if not isinstance(value, str):
        return False
    try:
        url = urlsplit(value)
        return url.scheme == "https" and bool(url.hostname) and url.username is None and url.password is None
    except ValueError:
        return False


def recommended_entries(feeds, *, limit=RECOMMENDATION_LIMIT):
    candidates = [entry for entries in feeds.values() for entry in entries]
    selected = []
    urls = set()
    titles = set()
    for item in sorted(candidates, key=lambda entry: entry.get("relevance_score", 0), reverse=True):
        title = " ".join((item.get("title") or "").split())
        url = item.get("url")
        if not title or not public_https(url) or url in urls or title.casefold() in titles:
            continue
        urls.add(url)
        titles.add(title.casefold())
        selected.append({**item, "title": title})
        if len(selected) == limit:
            break
    return selected


def reader_id(entry):
    identifier = hashlib.sha256(entry["url"].encode("utf-8")).hexdigest()[:16]
    return f"article-{identifier}"


def reader_targets(recommendations, reports):
    readers = {}
    for kind in ("conferences", "reports"):
        limit = RECOMMENDATION_LIMIT if kind == "conferences" else None
        for entry in recommended_entries(recommendations.get(kind, {}), limit=limit):
            readers[reader_id(entry)] = {"kind": kind, "entry": entry}

    for report in reports:
        if not public_https(report.get("url")) or not report.get("title"):
            continue
        entry = readers.setdefault(reader_id(report), {
            "kind": "reports",
            "entry": {
                "title": report["title"],
                "url": report["url"],
                "label": report.get("organization") or report.get("family") or "",
                "date": str(report.get("year") or ""),
                "date_label": "发布年份",
            },
        })["entry"]
        entry["reading_note"] = report.get("description", "")
        if not entry.get("document_type"):
            entry["document_type"] = ("官方系统卡" if "system card" in entry["title"].casefold() else
                                      "官方模型卡" if urlsplit(entry["url"]).hostname == "deepmind.google" else "技术报告")
    return readers


def abstract_excerpt(value):
    """Keep only a short attributed sample of the source abstract."""
    words = re.findall(r"\S+", value or "")
    return " ".join(words[:24]) + ("…" if len(words) > 24 else "")
