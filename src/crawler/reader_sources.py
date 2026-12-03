"""Load bounded primary-source material for the catalog reader."""

import json
import logging
import re
from threading import Lock
from time import monotonic, sleep
from unicodedata import normalize
from urllib.parse import urlencode, urljoin, urlsplit
from xml.etree import ElementTree

import fitz
import requests
from bs4 import BeautifulSoup

from .arxiv_fetcher import REQUEST_INTERVAL, arxiv_key

logger = logging.getLogger(__name__)
READER_ORIGIN = "https://tyutcxj.github.io"
MAX_HTML = 4 * 1024 * 1024
MAX_PDF = 32 * 1024 * 1024
MAX_TEXT = 28_000
DIRECT_HOSTS = {
    "aclanthology.org", "api.crossref.org", "api.semanticscholar.org",
    "arxiv.org", "assets.claude.com", "export.arxiv.org",
    "cdn.openai.com", "deepmind.google", "deploymentsafety.openai.com",
    "dl.acm.org", "openaccess.thecvf.com", "papers.neurips.cc",
    "proceedings.mlr.press", "proceedings.neurips.cc", "www.anthropic.com",
    "www-cdn.anthropic.com",
}
RESTRICTED_HOSTS = {
    "raw.githubusercontent.com": "/mlresearch/",
    "storage.googleapis.com": "/deepmind-media/Model-Cards/",
}
PAPER_ABSTRACT = {
    "aclanthology.org": ".acl-abstract",
    "arxiv.org": "blockquote.abstract",
    "openaccess.thecvf.com": "#abstract",
    "proceedings.mlr.press": "#abstract",
}
SOURCE_ERRORS = (requests.RequestException, ValueError, OSError, RuntimeError)
ARXIV_QUERY_LOCK = Lock()


def load_reader_source(entry):
    """Return temporary guide text plus verified public links and metadata."""
    source_url = entry.get("url") or ""
    abstract = _clean(entry.get("abstract") or "")
    source = {"abstract": abstract} if abstract else {}
    pdf_candidates = [entry.get("pdf_url")]
    official_text = ""
    try:
        target = urlsplit(source_url)
        if target.hostname == "deploymentsafety.openai.com" and re.fullmatch(r"/[\w-]+/?", target.path):
            slug = target.path.strip("/")
            pdf_candidates.append(f"https://deploymentsafety.openai.com/{slug}/{slug}.pdf")
        if target.hostname == "doi.org":
            source.update(_crossref(source_url, entry.get("title") or ""))
            pdf_candidates.extend(_acm_pdf(source_url))
        else:
            page, data = _document(source_url)
            source.update(page)
            pdf_candidates.extend(data["pdf_candidates"])
            official_text = data["text"]
    except SOURCE_ERRORS as error:
        logger.info("阅读来源元数据暂不可读（%s）", type(error).__name__)

    pdf = _first_pdf(pdf_candidates)
    if pdf:
        source.update(pdf)
        if not pdf.get("pdf_mode") and urlsplit(source_url).hostname in {"papers.neurips.cc", "proceedings.neurips.cc"}:
            try:
                preprint = _arxiv_preprint(entry["title"], source.get("authors", []))
                if preprint and (alternative := _first_pdf([preprint])) and alternative.get("pdf_mode"):
                    source["published_pdf_url"] = pdf["pdf_url"]
                    source["pdf_url"] = alternative["pdf_url"]
                    source["pdf_mode"] = alternative["pdf_mode"]
            except (*SOURCE_ERRORS, ElementTree.ParseError) as error:
                logger.info("阅读来源未验证预印本（%s）", type(error).__name__)

    if not source.get("source_text"):
        if official_text:
            source.update(source_text=official_text, basis="official_page")
        elif source.get("abstract"):
            source.update(source_text=source["abstract"], basis="abstract")
    return source


def reusable_abstract(url):
    """Recognize official abstract metadata with established reuse terms."""
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.username is not None or parsed.password is not None:
            return False
    except ValueError:
        return False
    if parsed.hostname == "arxiv.org":
        return parsed.path.startswith("/abs/") and bool(arxiv_key(url))
    if parsed.hostname == "proceedings.mlr.press":
        return bool(re.fullmatch(r"/v\d+/[^/]+\.html", parsed.path))
    if parsed.hostname == "aclanthology.org":
        match = re.fullmatch(r"/(20\d{2})\.[\w.-]+/?", parsed.path)
        return bool(match and int(match[1]) >= 2016)
    return False


def load_full_reader_abstract(url):
    if not reusable_abstract(url):
        return {}
    metadata, _ = _document(url)
    if metadata.get("abstract") and reusable_abstract(metadata.get("abstract_url")):
        return {
            "abstract": metadata["abstract"],
            "abstract_full": True,
            "abstract_url": metadata["abstract_url"],
        }
    return {}


def _allowed(url):
    if not isinstance(url, str):
        return False
    target = urlsplit(url)
    if target.scheme != "https" or target.username is not None or target.password is not None:
        return False
    if target.port not in {443, None}:
        return False
    if target.hostname in DIRECT_HOSTS:
        return True
    prefix = RESTRICTED_HOSTS.get(target.hostname)
    return bool(prefix and target.path.startswith(prefix))


def _fetch(url, *, html_only=False):
    """Check every redirect and bound transferred bytes and time."""
    if not _allowed(url):
        raise ValueError("Unsupported source")
    cut_off = monotonic() + 35
    target = url
    with requests.Session() as client:
        client.trust_env = False
        for _ in range(5):
            if monotonic() > cut_off:
                raise requests.Timeout("Source deadline exceeded")
            with client.get(
                target, headers={"Origin": READER_ORIGIN, "User-Agent": "Daily-Paper-Digest reader"},
                stream=True, allow_redirects=False, timeout=(5, 12),
                proxies=requests.utils.get_environ_proxies(target),
            ) as response:
                if response.is_redirect:
                    target = urljoin(target, response.headers["Location"])
                    if not _allowed(target):
                        raise ValueError("Unsupported source redirect")
                    continue
                response.raise_for_status()
                mime = response.headers.get("Content-Type", "").split(";", 1)[0]
                if html_only and mime == "application/pdf":
                    return target, response.headers.copy(), b""
                limit = MAX_PDF if mime in {"application/pdf", "application/octet-stream"} else MAX_HTML
                first = bytearray()
                length = response.headers.get("Content-Length", "")
                if length.isdecimal() and int(length) > limit:
                    first.extend(next(response.iter_content(chunk_size=1024), b""))
                else:
                    for chunk in response.iter_content(chunk_size=65536):
                        first.extend(chunk)
                        if len(first) > limit or monotonic() > cut_off:
                            first = first[:1024]
                            break
                return target, response.headers.copy(), bytes(first)
    raise ValueError("Too many source redirects")


def _clean(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def _abstract_text(element):
    if element is None:
        return ""
    return re.sub(r"^Abstract\s*:?\s*", "", _clean(element.get_text(" ", strip=True)), flags=re.I)


def _meta(page, name):
    return [text for item in page.select(f'meta[name="{name}"][content]')
            if (text := _clean(item["content"]))]


def _following_text(container, title):
    for heading in container.find_all(["h2", "h3", "h4"]):
        if _clean(heading.get_text(" ", strip=True)).casefold() != title.casefold():
            continue
        return _abstract_text(heading.find_next_sibling(["p", "div"]))
    return ""


def _document(url):
    target, headers, body = _fetch(url, html_only=True)
    result = {}
    if headers.get("Content-Type", "").startswith("application/pdf") or body.startswith(b"%PDF-"):
        return result, {"pdf_candidates": [target], "text": ""}

    hostname = urlsplit(target).hostname
    page = BeautifulSoup(body, "lxml")
    authors = _meta(page, "citation_author") or _meta(page, "DC.creator")
    if authors:
        result["authors"] = list(dict.fromkeys(authors))

    abstract = next(iter(_meta(page, "citation_abstract")), "")
    abstract = abstract or _abstract_text(page.select_one(PAPER_ABSTRACT.get(hostname, "div#abstract")))
    if not abstract:
        abstract = _following_text(page, "Abstract")
    if abstract:
        result.update(abstract=abstract, abstract_url=target)

    pdf_candidates = [urljoin(target, item) for item in _meta(page, "citation_pdf_url")]
    if not pdf_candidates and hostname == "arxiv.org" and (identifier := arxiv_key(target)):
        pdf_candidates.append(f"https://arxiv.org/pdf/{identifier}")

    text = ""
    if hostname in {"deepmind.google", "deploymentsafety.openai.com", "www.anthropic.com"}:
        main = page.select_one("main") or page.select_one("article")
        if main:
            pdf_candidates.extend(
                urljoin(target, item["href"]) for item in main.select("a[href]")
                if re.search(r"\b(?:view|download|read) (?:the )?(?:pdf|system card)", item.get_text(" ", strip=True), re.I)
            )
            text = "\n".join(
                line for block in main.select("h1, h2, h3, h4, p, li, tr")
                if (line := _clean(block.get_text(" ", strip=True)))
            )[:MAX_TEXT]
            if len(text) < 450:
                text = ""

    return result, {"pdf_candidates": pdf_candidates, "text": text}


def _crossref(url, title):
    doi = urlsplit(url).path.lstrip("/")
    if not re.fullmatch(r"10\.1145/[\d.]+", doi):
        return {}
    _, _, body = _fetch(f"https://api.crossref.org/works/{doi}")
    metadata = json.loads(body)["message"]
    if metadata.get("DOI", "").casefold() != doi.casefold():
        raise ValueError("Invalid DOI metadata")
    authors = [_clean(f'{person.get("given", "")} {person.get("family", "")}')
               for person in metadata.get("author", [])]
    result = {"authors": [author for author in authors if author]}
    if abstract := metadata.get("abstract") or _doi_abstract(doi, title):
        result["abstract"] = _clean(BeautifulSoup(abstract, "lxml").get_text(" ", strip=True))[:6000]
    return result


def _acm_pdf(url):
    path = urlsplit(url).path
    return [f"https://dl.acm.org/doi/pdf{path}"] if re.fullmatch(r"/10\.1145/[\d.]+", path) else []


def _doi_abstract(doi, title):
    """Use the indexed author abstract when the DOI publisher does not deposit it."""
    query = urlencode({"fields": "title,externalIds,abstract"})
    try:
        url = f"https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}?{query}"
        _, _, body = _fetch(url)
        record = json.loads(body)
        if ((record.get("externalIds") or {}).get("DOI", "").casefold() == doi.casefold()
                and _words(record.get("title") or "") == _words(title)):
            return record.get("abstract") or ""
    except SOURCE_ERRORS:
        pass
    return ""


def _words(text):
    return re.findall(r"\w+", normalize("NFKC", text).casefold())


def _arxiv_preprint(title, authors):
    if not title or not authors:
        return ""
    author_keys = {tuple(sorted(_words(name))) for name in authors}
    phrase = title.replace('"', " ")
    query = urlencode({"search_query": f'ti:"{phrase}"', "max_results": 8})
    with ARXIV_QUERY_LOCK:
        sleep(REQUEST_INTERVAL)
        _, _, body = _fetch(f"https://export.arxiv.org/api/query?{query}")
    namespace = {"a": "http://www.w3.org/2005/Atom"}
    for entry in ElementTree.fromstring(body).findall("a:entry", namespace):
        if _words(entry.findtext("a:title", "", namespace)) != _words(title):
            continue
        entry_authors = {
            tuple(sorted(_words(name.text or "")))
            for name in entry.findall("a:author/a:name", namespace)
        }
        if not author_keys.intersection(entry_authors):
            continue
        for link in entry.findall("a:link", namespace):
            if link.get("title") == "pdf" and (identifier := arxiv_key(link.get("href"))):
                return f"https://arxiv.org/pdf/{identifier}"
    return ""


def _pdf_mode(headers):
    mime = headers.get("Content-Type", "").split(";", 1)[0]
    frame_policy = headers.get("Content-Security-Policy", "")
    frame_blocked = (headers.get("X-Frame-Options") or
                     re.search(r"(?:^|;)\s*frame-ancestors\b", frame_policy, re.I) or
                     headers.get("Content-Disposition", "").lower().startswith("attachment") or
                     headers.get("Cross-Origin-Resource-Policy", "").lower() in {"same-site", "same-origin"})
    if mime == "application/pdf" and not frame_blocked:
        return "frame"
    if headers.get("Access-Control-Allow-Origin") in {"*", READER_ORIGIN}:
        return "fetch"
    return ""


def _first_pdf(urls):
    for url in dict.fromkeys(urls):
        if not url:
            continue
        try:
            target, headers, body = _fetch(url)
            if not body.startswith(b"%PDF-"):
                continue
            pdf = {"pdf_url": target, "pdf_mode": _pdf_mode(headers)}
            if len(body) > 1024:
                pdf.update(_pdf_text(body))
            return pdf
        except SOURCE_ERRORS as error:
            logger.info("阅读来源 PDF 暂不可读（%s）", type(error).__name__)
    return {}


def _pdf_text(body):
    try:
        with fitz.open(stream=body, filetype="pdf") as document:
            # Capture the introduction and sample later sections, before long appendices.
            first_pages = list(range(min(document.page_count, 5)))
            later_pages = list(range(5, min(document.page_count, 16), 2))
            pieces = [document[i].get_text("text")[:3400] for i in first_pages + later_pages]
            compact_text = "\n\n".join(text.strip() for text in pieces if text.strip())[:MAX_TEXT]
            if len(compact_text) >= 600:
                return {"source_text": compact_text, "basis": "full_text"}
    except (fitz.FileDataError, ValueError, RuntimeError):
        pass
    return {}
