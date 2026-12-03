"""Discover dated model reports and cards from public publisher sources."""

import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import partial
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)
ANTHROPIC = "https://www.anthropic.com/system-cards"
DEEPMIND = "https://deepmind.google/models/model-cards/"
OPENAI = "https://openai.com/news/rss.xml"
HF = "https://huggingface.co"
TIMEOUT = (5, 12)
LOOKBACK_DAYS = 120
HF_OWNERS = {
    "Qwen": "Qwen",
    "deepseek-ai": "DeepSeek",
    "moonshotai": "Kimi",
    "zai-org": "GLM",
    "jinaai": "Jina",
    "BAAI": "智源",
    "google": "Google",
    "microsoft": "Microsoft",
    "nvidia": "NVIDIA",
}
ARXIV_TAG = re.compile(r"arxiv:(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
REPORT_TITLE = re.compile(r"\btechnical report\b", re.I)
INTRODUCES_MODEL = re.compile(
    r"\b(?:we (?:present|introduce|release|describe|propose)|in this (?:technical )?report)\b",
    re.I,
)
OPENAI_MODEL_ANNOUNCEMENT = re.compile(
    r"^(?:Introducing |Safety overview:\s*)(GPT[-‐‑– ]\d+(?:\.\d+)?)\b", re.I,
)


def fetch_technical_reports(today: date) -> dict[str, list[dict]]:
    """Each returned feed represents a completed scan; omit failed sources."""
    since = today - timedelta(days=LOOKBACK_DAYS)
    fetchers = {
        "anthropic-system-cards": _anthropic_cards,
        "deepmind-model-cards": _deepmind_cards,
        "openai-report-rss": _openai_reports,
    }
    fetchers.update({
        f"hf-{owner.lower()}-reports": partial(_hf_reports, owner, label)
        for owner, label in HF_OWNERS.items()
    })

    def fetch_source(source):
        name, fetcher = source
        try:
            return name, fetcher(since, today)
        except (requests.RequestException, ValueError, ET.ParseError) as error:
            logger.warning("报告来源 %s 本次不可用 (%s)，保留此前结果", name, type(error).__name__)
            return name, None

    with ThreadPoolExecutor(max_workers=4) as pool:
        return {
            key: items
            for key, items in pool.map(fetch_source, fetchers.items())
            if items is not None
        }


def _get(url, **kwargs):
    response = requests.get(url, timeout=TIMEOUT, **kwargs)
    response.raise_for_status()
    return response


def _allowed_url(url, hosts):
    parsed = urlsplit(url)
    return parsed.scheme == "https" and parsed.netloc in hosts


def _record(url, title, label, when, date_label, document_type, source_url, **extra):
    return {
        "id": url,
        "url": url,
        "title": title,
        "label": label,
        "date": when,
        "date_label": date_label,
        "document_type": document_type,
        "source_url": source_url,
        **extra,
    }


def _anthropic_cards(since, today):
    soup = BeautifulSoup(_get(ANTHROPIC).content, "lxml")
    items = []
    rows_found = 0
    for link in soup.find_all("a", href=True):
        if link.get_text(" ", strip=True) != "Read system card":
            continue
        url = link["href"].replace("http://", "https://", 1)
        if not _allowed_url(url, {"www.anthropic.com", "anthropic.com", "assets.claude.com"}):
            continue
        # The index groups model, publication month and link into three cells.
        for row in link.find_parents("div", limit=5):
            cells = row.find_all("div", recursive=False)
            if len(cells) != 3:
                continue
            model, publication, _ = (cell.get_text(" ", strip=True) for cell in cells)
            try:
                month = datetime.strptime(publication, "%B %Y").date().isoformat()[:7]
            except ValueError:
                continue
            rows_found += 1
            if since.isoformat()[:7] <= month <= today.isoformat()[:7]:
                items.append(_record(
                    url, f"{model} System Card", "Claude", month, "发布月份",
                    "官方系统卡", ANTHROPIC,
                ))
            break
    if not rows_found:
        raise ValueError("system-card dates missing")
    return items


def _deepmind_cards(since, today):
    soup = BeautifulSoup(_get(DEEPMIND).content, "lxml")
    items = {}
    rows_found = 0
    for link in soup.select('a[aria-label^="View model card for"][href]'):
        url = link["href"]
        if not _allowed_url(url, {"deepmind.google", "storage.googleapis.com"}):
            continue
        row = link.find_parent(["tr", "tbody"])
        cells = row.find_all(["th", "td"], recursive=False) if row else []
        if len(cells) != 3:
            continue
        title, raw_date, _ = (cell.get_text(" ", strip=True) for cell in cells)
        match = re.fullmatch(r"(Published|Updated) (\d{1,2} [A-Za-z]+ \d{4})", raw_date)
        if not match:
            continue
        published = datetime.strptime(match[2], "%d %B %Y").date()
        rows_found += 1
        if since <= published <= today:
            label = "Gemini" if title.startswith("Gemini") else "Google DeepMind"
            items[url] = _record(
                url, f"{title} Model Card", label, published.isoformat(),
                "官方更新日期" if match[1] == "Updated" else "发布日期", "官方模型卡", DEEPMIND,
            )
    if not rows_found:
        raise ValueError("model-card dates missing")

    def add_description(item):
        if urlsplit(item["url"]).netloc != "deepmind.google":
            return item
        try:
            detail = BeautifulSoup(_get(item["url"]).content, "lxml")
        except requests.RequestException:
            return item
        heading = detail.find("h2", string=re.compile(r"^\s*Model Information\s*$"))
        paragraph = heading.find_next(["p", "h2"]) if heading else None
        if paragraph and paragraph.name == "p":
            words = paragraph.get_text(" ", strip=True).split()
            item["abstract"] = " ".join(words[:24]) + ("…" if len(words) > 24 else "")
        return item

    cards = sorted(items.values(), key=lambda item: item["date"], reverse=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        return [*pool.map(add_description, cards[:12]), *cards[12:]]


def _openai_reports(since, today):
    root = ET.fromstring(_get(OPENAI).content)
    channel = root.find("channel")
    if channel is None or not channel.findtext("title"):
        raise ValueError("OpenAI RSS channel missing")
    items = {}
    announcements = []
    for entry in channel.findall("item"):
        title = " ".join(entry.findtext("title", "").split())
        method = re.search(r"\b(system card|model card|technical report)\b", title, re.I)
        version = OPENAI_MODEL_ANNOUNCEMENT.match(title)
        url = entry.findtext("link", "").strip()
        if not (method or version) or not _allowed_url(url, {"openai.com", "www.openai.com", "deploymentsafety.openai.com"}):
            continue
        try:
            published = parsedate_to_datetime(entry.findtext("pubDate", "")).date()
        except (ValueError, TypeError, AttributeError):
            continue
        if since <= published <= today:
            if not method:
                if _allowed_url(url, {"openai.com", "www.openai.com"}):
                    announcements.append((published, url, version[1]))
                continue
            kind = {
                "system card": "官方系统卡",
                "model card": "官方模型卡",
                "technical report": "技术报告",
            }[method[1].lower()]
            description = BeautifulSoup(entry.findtext("description", ""), "lxml").get_text(" ", strip=True)
            items[url] = _record(
                url, title, "GPT", published.isoformat(), "发布日期", kind, OPENAI,
                abstract=" ".join(description.split()[:24]),
            )
    newest = sorted(announcements, reverse=True)[:5]
    for published, article, model in sorted(newest):
        for card in _openai_announced_cards(article, model, published):
            items.setdefault(card["url"], card)
    return list(items.values())


def _openai_announced_cards(article, model, published):
    # Newer cards can be linked from a dated release, rather than listed in RSS.
    soup = BeautifulSoup(_get(article).content, "lxml")
    model_slug = re.sub(r"[^a-z0-9]+", "-", model.lower())
    canonical_model = re.sub(r"[-‐‑– ]", "-", model.upper())
    by_url = {}
    for link in soup.select('main a[href^="https://deploymentsafety.openai.com/"]'):
        url = link["href"].rstrip("/")
        if not _allowed_url(url, {"deploymentsafety.openai.com"}):
            continue
        path = urlsplit(url).path.strip("/")
        if not re.fullmatch(rf"{re.escape(model_slug)}(?:-[a-z][a-z0-9-]*)?", path):
            continue
        anchor = link.get_text(" ", strip=True).split("(opens in a new window)", 1)[0].strip(" \u2060")
        if not re.search(r"\bsystem card\b", anchor, re.I):
            continue
        named = re.match(r"GPT[-‐‑– ]\d", anchor, re.I)
        if named or url not in by_url:
            variant = path[len(model_slug) + 1:].replace("-", " ").title()
            title = anchor if named else " ".join(filter(None, (canonical_model, variant, "System Card")))
            by_url[url] = _record(
                url, title, "GPT", published.isoformat(), "官方公告日期", "官方系统卡", article,
            )
    return by_url.values()


def _hf_reports(owner, label, since, today):
    models = _get(f"{HF}/api/models", params={
        "author": owner, "limit": 70, "sort": "lastModified", "direction": -1,
        "expand[]": ["tags"],
    }).json()
    if not isinstance(models, list):
        raise ValueError("Hugging Face model list missing")

    # arXiv's ID month is used only to bound the metadata lookups. The date
    # ultimately comes from the paper record and can differ from the ID month.
    lower_month = since.strftime("%y%m")
    upper_month = (today + timedelta(days=7)).strftime("%y%m")
    references = {}
    for model in models:
        org, _, name = model.get("id", "").partition("/")
        if org.lower() != owner.lower() or not name:
            continue
        for tag in model.get("tags", []):
            match = ARXIV_TAG.fullmatch(tag)
            if match and lower_month <= match[1][:4] <= upper_month:
                references.setdefault(match[1], set()).add(name)

    items = []
    for identifier in sorted(references, reverse=True)[:8]:
        try:
            paper = _get(f"{HF}/api/papers/{identifier}").json()
        except requests.HTTPError as error:
            if error.response is not None and error.response.status_code == 404:
                continue
            raise
        if not isinstance(paper, dict) or paper.get("id") != identifier:
            raise ValueError("Hugging Face paper metadata missing")
        title = " ".join((paper.get("title") or "").split())
        abstract = " ".join((paper.get("summary") or "").split())
        if not _is_linked_report(title, abstract, references[identifier]):
            continue
        published = date.fromisoformat(paper.get("publishedAt", "")[:10])
        if since <= published <= today:
            items.append(_record(
                f"https://arxiv.org/abs/{identifier}", title, label, published.isoformat(),
                "预印本日期", "技术报告", f"{HF}/{owner}",
                id=identifier, abstract=abstract, pdf_url=f"https://arxiv.org/pdf/{identifier}",
            ))
    return items


def _is_linked_report(title, abstract, model_names):
    # A first-party model card may cite another team's paper or a base model.
    # The paper should both introduce a model and share its name with the repo.
    explicit_report = REPORT_TITLE.search(title)
    if not title or not (explicit_report or INTRODUCES_MODEL.search(abstract[:1200])):
        return False
    title_model_name = re.sub(r"[^a-z0-9]", "", REPORT_TITLE.sub("", title.split(":", 1)[0]).lower())
    return len(title_model_name) >= 5 and any(
        re.sub(r"[^a-z0-9]", "", model.lower()).startswith(title_model_name)
        for model in model_names
    )
