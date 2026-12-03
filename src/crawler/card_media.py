"""Build attributed paper-card previews from source PDFs with reusable artwork."""

import hashlib
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from itertools import zip_longest
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic, sleep
from urllib.parse import urljoin, urlsplit

from src.catalog_entries import CONFIGURED_REPORTS, READINGS_PATH, RECOMMENDATIONS_PATH, reader_targets
from src.daily_reader import ARXIV_ID, daily_reader

CARD_MEDIA_PATH = Path("data/card_media.json")
ASSET_DIRECTORY = "assets/paper-covers"
MAX_TARGETS = 48
VERSION = 1
CC_BY = "https://creativecommons.org/licenses/by/4.0/"
ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}
ACL_ARTICLE = re.compile(
    r"/(20\d{2})\.(?:(?:acl|emnlp|naacl|eacl|aacl)-(?:main|long|short)|findings-(?:acl|emnlp|naacl|eacl|aacl))\.\d+/?"
)
PMLR_ARTICLE = re.compile(r"/(v\d+)/([a-z0-9-]+)\.html")
ARXIV_REQUEST_LOCK = Lock()
logger = logging.getLogger(__name__)


def card_media_key(url):
    """Use an exact arXiv revision or the canonical publication landing URL."""
    if not isinstance(url, str) or any(character.isspace() for character in url):
        return ""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme != "https" or not host or parts.username is not None or parts.password is not None:
            return ""
        if parts.port not in {443, None}:
            return ""
        if host in ARXIV_HOSTS:
            match = re.fullmatch(r"/(?:abs|pdf|html)/(.+?)(?:\.pdf)?/?", parts.path, re.IGNORECASE)
            if match and ARXIV_ID.fullmatch(match[1]):
                return f"https://arxiv.org/abs/{match[1].lower()}"
            return ""
        return f"https://{host}{parts.path.rstrip('/')}" if parts.path.rstrip("/") else ""
    except ValueError:
        return ""


def _load(path, default):
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _paper_entries(path):
    day = path.stem.removeprefix("papers_")
    papers = _load(path, [])
    return [
        daily_reader(paper, "", day, index)["entry"]
        for index, paper in enumerate(papers)
        if paper.get("title")
    ]


def _target_entries(papers_dir, recommendations, reports, readings):
    paths = sorted(papers_dir.glob("papers_????-??-??.json"), reverse=True)
    latest = _paper_entries(paths[0]) if paths else ()
    conferences = []
    technical_reports = []
    for key, target in reader_targets(recommendations, reports).items():
        entry = target["entry"].copy()
        material = readings.get(key, {}).get("material", {})
        if not entry.get("authors") and material.get("authors"):
            entry["authors"] = material["authors"]
        group = conferences if target["kind"] == "conferences" else technical_reports
        group.append(entry)
    for row in zip_longest(latest, conferences, technical_reports):
        yield from filter(None, row)
    for path in paths[1:]:
        yield from _paper_entries(path)


def _license_url(value):
    """A crop needs permission to adapt and redistribute the original figure."""
    if not isinstance(value, str):
        return ""
    try:
        url = urlsplit(value.strip())
        if url.hostname not in {"creativecommons.org", "www.creativecommons.org"}:
            return ""
        if url.username is not None or url.password is not None or url.port not in {80, 443, None}:
            return ""
        match = re.fullmatch(
            r"(/(?:licenses/(?:by|by-sa)/(?:[1-4]\.0|2\.5)|publicdomain/zero/1\.0)/?)(?:deed(?:\.[a-z-]+)?|legalcode)?",
            url.path,
            re.IGNORECASE,
        )
        return f"https://creativecommons.org{match[1].lower().rstrip('/')}/" if match else ""
    except ValueError:
        return ""


def _fetch_primary(url, *, html_only=False):
    # Keep bulk processing away from the PDF viewer and serialize arXiv requests.
    from .reader_sources import _fetch

    if urlsplit(url).hostname in ARXIV_HOSTS:
        with ARXIV_REQUEST_LOCK:
            started = monotonic()
            try:
                return _fetch(url, html_only=html_only)
            finally:
                sleep(max(0, 3 - (monotonic() - started)))
    return _fetch(url, html_only=html_only)


def _source(entry, key):
    """Return a verified license and PDF on the exact publisher-linked edition."""
    from bs4 import BeautifulSoup

    host = urlsplit(key).hostname
    if host == "aclanthology.org":
        paper = ACL_ARTICLE.fullmatch(urlsplit(key).path)
        if not paper or int(paper[1]) < 2016:
            return None
    elif host == "proceedings.mlr.press":
        paper = PMLR_ARTICLE.fullmatch(urlsplit(key).path)
        if not paper:
            return None
    elif host != "arxiv.org":
        return None

    final, _, body = _fetch_primary(key, html_only=True)
    if card_media_key(final) != key:
        raise ValueError("Publication landing page changed identity")
    page = BeautifulSoup(body, "lxml")
    authors = [meta["content"] for meta in page.select('meta[name="citation_author"][content]')]
    authors = authors or entry.get("authors") or []
    if isinstance(authors, str):
        authors = [authors]

    source_url = key
    if host == "arxiv.org":
        link = page.select_one(".abs-license a[href]")
        if link is None:
            raise ValueError("arXiv license element unavailable")
        license_url = _license_url(link["href"])
        if not license_url:
            return None
        revision = ARXIV_ID.fullmatch(key.removeprefix("https://arxiv.org/abs/"))
        if revision and not revision[2]:
            history = page.select(".submission-history strong")
            latest = re.fullmatch(r"\[(v\d+)\]", history[-1].get_text(strip=True)) if history else None
            if latest is None:
                raise ValueError("arXiv revision could not be verified")
            source_url += latest[1]
        pdf_url = source_url.replace("/abs/", "/pdf/", 1)
    elif host == "aclanthology.org":
        license_url = CC_BY
        pdf_url = f"{key}.pdf"
    else:
        license_url = CC_BY
        metadata = page.select_one('meta[name="citation_pdf_url"][content]')
        if metadata is None:
            raise ValueError("PMLR PDF identifier unavailable")
        pdf_url = urljoin(final, metadata["content"])
        volume, slug = paper.groups()
        expected_paths = (
            f"https://raw.githubusercontent.com/mlresearch/{volume}/main/assets/{slug}/{slug}.pdf",
            f"https://proceedings.mlr.press/{volume}/{slug}/{slug}.pdf",
        )
        if pdf_url not in expected_paths:
            raise ValueError("PMLR PDF does not match the publication")
    return license_url, pdf_url, authors, source_url


def _atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _make_cover(key, entry, docs_dir, today):
    from .card_figures import extract_card_figure
    from .reader_sources import MAX_PDF, SOURCE_ERRORS

    status = {"checked": today.isoformat(), "version": VERSION}
    try:
        source = _source(entry, key)
        if source is None:
            return {**status, "status": "reuse_not_confirmed"}
        license_url, pdf_url, authors, source_url = source
        _, headers, pdf = _fetch_primary(pdf_url)
        length = headers.get("Content-Length", "")
        if length.isdecimal() and int(length) > MAX_PDF:
            return {**status, "status": "no_figure"}
        if not pdf.startswith(b"%PDF-") or len(pdf) <= 1024:
            raise ValueError("Incomplete paper PDF")
        result = extract_card_figure(pdf)
        if result is None:
            return {**status, "status": "no_figure"}
        thumbnail, figure = result
        caption = " ".join((figure.get("caption") or "").split())
        if re.search(r"\b(?:reprinted|reproduced|adapted|taken) from\b|\b(?:courtesy of|used with permission)\b", caption, re.I):
            return {**status, "status": "reuse_not_confirmed"}
        filename = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24] + ".webp"
        image = f"{ASSET_DIRECTORY}/{filename}"
        _atomic_write(docs_dir / image, thumbnail)
    except SOURCE_ERRORS as error:
        logger.info("卡片原图暂时无法读取（%s）: %s", type(error).__name__, key)
        return {**status, "status": "retry"}

    named_authors = ", ".join(authors[:8])
    if len(authors) > 8:
        named_authors += " 等"
    attribution = " · ".join(part for part in (named_authors, entry["title"], entry.get("label")) if part)
    metadata = {field: figure[field] for field in ("page", "figure", "label") if field in figure}
    if caption:
        metadata["caption"] = caption[:180]
    return {
        **status,
        **metadata,
        "status": "ready",
        "image": image,
        "source_url": source_url,
        "pdf_url": pdf_url,
        "license_url": license_url,
        "attribution": attribution,
    }


def _should_check(record, docs_dir, today):
    if not record:
        return True
    if record.get("status") == "ready":
        return not (docs_dir / record["image"]).is_file()
    if record.get("version") != VERSION:
        return True
    elapsed = (today - date.fromisoformat(record["checked"])).days
    return elapsed >= (3 if record["status"] == "retry" else 120)


def update_card_media(*, path=CARD_MEDIA_PATH, docs_dir=Path("docs"), papers_dir=Path("data/papers"),
                      recommendations=None, reports=None, readings=None, today=None, limit=MAX_TARGETS):
    """Check active cards first, then make bounded progress through the archive."""
    today = today or date.today()
    cache = _load(path, {})
    targets = {}
    for entry in _target_entries(papers_dir, recommendations or {}, reports or [], readings or {}):
        key = card_media_key(entry.get("url"))
        if key and key not in targets and _should_check(cache.get(key), docs_dir, today):
            targets[key] = entry
            if len(targets) >= limit:
                break
    if not targets:
        return False

    updated = cache.copy()
    with ThreadPoolExecutor(max_workers=4) as workers:
        futures = {key: workers.submit(_make_cover, key, entry, docs_dir, today) for key, entry in targets.items()}
        for key, future in futures.items():
            updated[key] = future.result()
    payload = json.dumps(updated, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    _atomic_write(path, payload.encode("utf-8"))
    logger.info("本次核对 %d 张论文卡片，新增或补齐 %d 张原图", len(targets),
                sum(updated[key]["status"] == "ready" for key in targets))
    return True


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    changed = update_card_media(
        recommendations=_load(RECOMMENDATIONS_PATH, {}),
        reports=_load(CONFIGURED_REPORTS, []),
        readings=_load(READINGS_PATH, {}),
    )
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as file:
            file.write(f"changed={str(changed).lower()}\n")


if __name__ == "__main__":
    main()
