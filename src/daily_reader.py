"""Convert a saved daily arXiv entry into the shared article-reader material."""

import re
from datetime import date
from urllib.parse import unquote, urlsplit

from .catalog_entries import abstract_excerpt

ARXIV_ID = re.compile(r"(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})(v\d+)?", re.IGNORECASE)
ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}
ARXIV_PATHS = {"abs", "pdf", "html", "e-print"}
DOI_PREFIX = "10.48550/arxiv."
RSS_HEADER = re.compile(r"\AarXiv:(\S+)\s+Announce Type:[^\r\n]*\s+Abstract:\s*", re.IGNORECASE)
SUMMARY_FIELDS = {
    "速览": "overview",
    "研究问题": "question",
    "主要方法": "methods",
    "关键结果": "results",
    "关键贡献": "contributions",
    "主要贡献": "contributions",
    "适用范围与局限": "limitations",
    "局限": "limitations",
}
SUMMARY_LABEL = re.compile(
    r"^[ \t]*(?:(?:[-+*]|\d+[.)、]|\#{1,6})[ \t]+)?"
    rf"(?:\*\*)?({'|'.join(SUMMARY_FIELDS)})(?:\*\*)?[ \t]*[：:](?:\*\*)?[ \t]*",
    re.MULTILINE,
)


def daily_reader_id(issue_date, index):
    """Use the issue and its existing card ordinal as a permanent reader address."""
    if date.fromisoformat(issue_date).isoformat() != issue_date or type(index) is not int or index < 0:
        raise ValueError("Invalid issue date or paper position")
    return f"daily-{issue_date}-{index}"


def daily_reader(paper, summary, issue_date, index):
    """Return a reader record without fetching sources or regenerating summaries."""
    abstract = (paper.get("abstract") or "").strip()
    header = RSS_HEADER.match(abstract)
    reference = _paper_reference(paper, header[1] if header else "")
    if header:
        abstract = abstract[header.end():].strip()

    entry = {
        "title": paper.get("title") or "未命名论文",
        "url": f"https://arxiv.org/abs/{reference}" if reference else "",
        "authors": _authors(paper),
        "label": "arXiv",
        "document_type": "每日论文",
        "date": issue_date,
        "date_label": "收录日期",
        "issue_date": issue_date,
        "paper_anchor": f"entry-{index}",
    }
    material = {"abstract": abstract_excerpt(abstract)}
    if reference:
        material.update(pdf_url=f"https://arxiv.org/pdf/{reference}", pdf_mode="frame")
    if isinstance(summary, dict):
        summary = summary.get("summary")
    if isinstance(summary, str) and (summary := summary.strip()):
        material["basis"] = "abstract"
        if sections := _summary_sections(summary):
            material["analysis"] = sections
        else:
            material["legacy_summary"] = summary
    return {"kind": "daily", "entry": entry, "material": material}


def _authors(paper):
    authors = paper.get("authors") or []
    if isinstance(authors, str):
        authors = [authors]
    if len(authors) == 1 and "," in (paper.get("published") or "")[:4]:
        authors = authors[0].split(", ")
    return authors


def _paper_reference(paper, announced_id):
    candidates = [_arxiv_id(paper.get(field)) for field in ("id", "pdf_url", "doi")]
    candidates.append(_arxiv_id(announced_id))
    candidates = [candidate for candidate in candidates if candidate]
    if not candidates:
        return ""
    base = candidates[0][1].lower()
    for candidate in candidates:
        if candidate[1].lower() == base and candidate[2]:
            return candidate[0].lower()
    return candidates[0][0].lower()


def _arxiv_id(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.casefold().startswith("arxiv:"):
        value = value[6:].strip()
    try:
        url = urlsplit(value)
        path = unquote(url.path).strip("/")
        if url.scheme and not url.netloc:
            return None
        if url.netloc:
            if url.scheme not in {"http", "https"} or url.username is not None or url.password is not None:
                return None
            host = url.hostname
            if host in ARXIV_HOSTS:
                endpoint, _, path = path.partition("/")
                if endpoint not in ARXIV_PATHS:
                    return None
            elif host not in {"doi.org", "dx.doi.org"} or not path.casefold().startswith(DOI_PREFIX):
                return None
        if path.casefold().startswith(DOI_PREFIX):
            path = path[len(DOI_PREFIX):]
        return ARXIV_ID.fullmatch(re.sub(r"\.pdf$", "", path, flags=re.IGNORECASE))
    except ValueError:
        return None


def _summary_sections(summary):
    labels = list(SUMMARY_LABEL.finditer(summary))
    if not labels or summary[:labels[0].start()].strip():
        return {}
    fields = {}
    for index, label in enumerate(labels):
        end = labels[index + 1].start() if index + 1 < len(labels) else len(summary)
        body = summary[label.end():end].strip()
        if body:
            fields.setdefault(SUMMARY_FIELDS[label[1]], []).append(body)
    return {
        key: "\n".join(parts) if key in {"question", "overview"} else parts
        for key, parts in fields.items()
    }
