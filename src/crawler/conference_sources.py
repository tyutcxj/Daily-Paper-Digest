"""Discover recent publications from public main-conference proceedings."""

import calendar
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from functools import partial
from urllib.parse import urljoin
from xml.etree import ElementTree

import requests
import yaml
from lxml import etree, html

logger = logging.getLogger(__name__)

ACL_DATA = "https://raw.githubusercontent.com/acl-org/acl-anthology/master/data/xml/"
ACL_ANTHOLOGY = "https://aclanthology.org/"
PMLR = "https://proceedings.mlr.press/"
CVF = "https://openaccess.thecvf.com/"
NEURIPS = "https://proceedings.neurips.cc/"
CROSSREF = "https://api.crossref.org/works"
SIGIR_SERIES = "International ACM SIGIR Conference on Research and Development in Information Retrieval"
USER_AGENT = "Daily-Paper-Digest/1.0 (+https://github.com/tyutcxj/Daily-Paper-Digest)"


def _request(url, *, allow_missing=False, params=None):
    for attempt in range(2):
        try:
            response = requests.get(
                url, params=params, headers={"User-Agent": USER_AGENT}, timeout=(6, 25),
            )
            if allow_missing and response.status_code == 404:
                return None
            response.raise_for_status()
            return response
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as error:
            status = error.response.status_code if error.response is not None else 0
            if attempt or (status and status != 429 and status < 500):
                raise
            time.sleep(1)


def _clean(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def _paper(title, url, venue, year, published, date_label, *, abstract="", pdf_url=""):
    return {
        "id": url,
        "title": _clean(title),
        "url": url,
        "label": f"{venue} {year}",
        "date": published,
        "date_label": date_label,
        "abstract": _clean(abstract),
        "pdf_url": pdf_url,
    }


def _nonempty(papers):
    if not papers:
        raise ValueError("proceedings announced but no papers parsed")
    return papers


def _recent_years(today):
    # Most conferences publish one edition per year, some biennially.
    return (today.year, today.year - 1)


def _acl_proceedings(venue, today):
    for year in _recent_years(today):
        collection = f"{year}.{venue}"
        response = _request(f"{ACL_DATA}{collection}.xml", allow_missing=True)
        if response is None:
            continue
        root = ElementTree.fromstring(response.content)
        if root.tag != "collection" or root.get("id") != collection:
            raise ValueError("unexpected ACL Anthology collection")

        papers = []
        for volume in root.findall("volume"):
            track = volume.get("id")
            if track not in {"main", "long", "short"}:
                continue
            month_name = _clean(volume.findtext("meta/month")).lower()
            month = next((index for index, name in enumerate(calendar.month_name)
                          if name and name.lower() in month_name), 0)
            published = f"{year}-{month:02d}" if month else str(year)
            date_label = "论文集月份" if month else "论文集年份"

            for element in volume.findall("paper"):
                number = element.get("id", "")
                title = element.find("title")
                if not number.isdigit() or int(number) == 0 or title is None:
                    continue
                title_text = _clean("".join(title.itertext()))
                if not title_text:
                    continue
                url = f"{ACL_ANTHOLOGY}{collection}-{track}.{number}"
                abstract = element.find("abstract")
                papers.append(_paper(
                    title_text, f"{url}/", venue.upper(), year, published, date_label,
                    abstract="".join(abstract.itertext()) if abstract is not None else "",
                    pdf_url=f"{url}.pdf",
                ))
        return _nonempty(papers)
    return []


def _parts_date(parts):
    """Accept both flat CSL date-parts and Crossref's nested array."""
    if not isinstance(parts, list) or not parts:
        return ""
    if isinstance(parts[0], list):
        parts = parts[0]
    if not 1 <= len(parts) <= 3 or any(type(part) is not int for part in parts):
        return ""
    try:
        value = date(*(parts + [1] * (3 - len(parts))))
    except ValueError:
        return ""
    return value.isoformat()[:(4, 7, 10)[len(parts) - 1]]


def _publication_label(published):
    return {4: "论文集年份", 7: "论文集月份", 10: "论文集出版日"}.get(len(published), "")


def _pmlr_proceedings(venue, today):
    index = html.fromstring(_request(PMLR).content)
    editions = {}
    for link in index.xpath(".//li/a[@href]"):
        volume = re.fullmatch(r"/?(v\d+)/?", link.get("href"))
        listing = _clean(link.getparent().text_content())
        match = re.fullmatch(rf"Volume \d+ Proceedings of {venue} (\d{{4}})", listing)
        if volume and match:
            editions[int(match[1])] = volume[1]

    if not editions:
        raise ValueError("PMLR volume index was not recognized")
    for year in _recent_years(today):
        if year not in editions:
            continue
        volume_url = f"{PMLR}{editions[year]}/"
        response = _request(f"{volume_url}assets/bib/citeproc.yaml")
        loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
        records = yaml.load(response.content, Loader=loader)
        if not isinstance(records, list):
            raise ValueError("PMLR citeproc data was not recognized")
        papers = []
        for record in records:
            if not isinstance(record, dict):
                continue
            url = _clean(record.get("URL"))
            if not url.startswith(volume_url) or not url.endswith(".html") or not _clean(record.get("title")):
                continue
            published = _parts_date((record.get("issued") or {}).get("date-parts")) or str(year)
            pdf_url = _clean(record.get("PDF"))
            papers.append(_paper(
                record["title"], url, venue, year, published, _publication_label(published),
                abstract=record.get("abstract"), pdf_url=pdf_url if pdf_url.startswith("https://") else "",
            ))
        return _nonempty(papers)
    return []


def _cvf_proceedings(venue, today):
    index = html.fromstring(_request(f"{CVF}menu").content)
    editions = {}
    for link in index.xpath(".//a[@href]"):
        match = re.fullmatch(rf"/?{venue}(\d{{4}})/?", link.get("href"))
        if match and _clean(link.text_content()) == "Main Conference":
            editions[int(match[1])] = link.get("href")

    if not editions:
        raise ValueError("CVF proceedings index was not recognized")
    for year in _recent_years(today):
        if year not in editions:
            continue
        edition = f"{venue}{year}"
        response = _request(urljoin(CVF, editions[year]), params={"day": "all"})
        listing = html.fromstring(response.content)
        papers = []
        for title in listing.xpath(".//dt[@class='ptitle']/a[@href]"):
            href = title.get("href")
            if not href.startswith(f"/content/{edition}/html/") or not href.endswith(".html"):
                continue
            if not _clean(title.text_content()):
                continue
            pdf_links = title.xpath("../following-sibling::dd[2]/a[normalize-space(.) = 'pdf']/@href")
            pdf_url = pdf_links[0] if pdf_links and pdf_links[0].startswith(f"/content/{edition}/papers/") else ""
            papers.append(_paper(
                title.text_content(), urljoin(CVF, href), venue, year, str(year), "会议年份",
                pdf_url=urljoin(CVF, pdf_url) if pdf_url else "",
            ))
        return _nonempty(papers)
    return []


def _neurips_proceedings(today):
    index = html.fromstring(_request(NEURIPS).content)
    editions = {}
    for link in index.xpath(".//a[@href]"):
        title = _clean(link.text_content())
        href = link.get("href")
        match = re.fullmatch(r"/paper_files/paper/(\d{4})(/vol\d+-main-conference)?/?", href)
        if match and title.startswith("Advances in Neural Information Processing Systems") and "Creative AI" not in title:
            year = int(match[1])
            if year not in editions or match[2]:
                editions[year] = href

    if not editions:
        raise ValueError("NeurIPS proceedings index was not recognized")
    for year in _recent_years(today):
        if year not in editions:
            continue
        listing = html.fromstring(_request(urljoin(NEURIPS, editions[year])).content)
        papers = []
        for link in listing.xpath(".//a[contains(@href, '/hash/')]"):
            href = link.get("href")
            if re.fullmatch(rf"/paper_files/paper/{year}/hash/[0-9a-f]+-Abstract(?:-[\w-]+)?\.html", href):
                title = _clean(link.text_content())
                if title:
                    papers.append(_paper(title, urljoin(NEURIPS, href), "NeurIPS", year, str(year), "论文集年份"))
        return _nonempty(papers)
    return []


def _crossref_works(params):
    response = _request(CROSSREF, params=params)
    payload = response.json()
    message = payload.get("message", {})
    if not isinstance(message.get("items"), list):
        raise ValueError("Crossref works data was not recognized")
    return message


def _crossref_date(record):
    return _parts_date(record.get("published", {}).get("date-parts"))


def _sigir_proceedings(today):
    # Find the publisher's annual proceedings first, then request its exact container.
    # A keyword search alone also returns papers from related venues and workshops.
    start = date(today.year - 1, 1, 1)
    volumes = _crossref_works({
        "query.bibliographic": SIGIR_SERIES,
        "filter": f"prefix:10.1145,type:proceedings,from-pub-date:{start},until-pub-date:{today}",
        "rows": 20,
    })["items"]
    editions = []
    for volume in volumes:
        title = _clean(next(iter(volume.get("title", [])), ""))
        published = _crossref_date(volume)
        doi = volume.get("DOI", "")
        if (re.fullmatch(rf"Proceedings of the \d+(?:st|nd|rd|th) {SIGIR_SERIES}", title, re.I)
                and published and re.fullmatch(r"10\.1145/\d+", doi)):
            editions.append((published, title, doi))
    if not editions:
        return []

    published, container, volume_doi = max(editions)
    metadata = _crossref_works({
        "filter": f"container-title:{container},type:proceedings-article",
        "select": "DOI,title,published",
        "rows": 1000,
    })
    if metadata.get("total-results", 0) > len(metadata["items"]):
        raise ValueError("SIGIR proceedings exceeded one metadata page")

    papers = []
    for record in metadata["items"]:
        doi = record.get("DOI", "")
        title = _clean(next(iter(record.get("title", [])), ""))
        if doi.startswith(f"{volume_doi}.") and title:
            paper_date = _crossref_date(record) or published
            papers.append(_paper(
                title, f"https://doi.org/{doi}", "SIGIR", int(published[:4]), paper_date,
                _publication_label(paper_date),
            ))
    return _nonempty(papers)


def _run_feed(feed, fetch):
    try:
        papers = fetch()
    except (requests.RequestException, ElementTree.ParseError, etree.LxmlError, yaml.YAMLError, ValueError) as error:
        logger.warning("会议论文来源 %s 本次更新失败（%s），保留已有推荐", feed, type(error).__name__)
        return feed, None
    logger.info("会议论文来源 %s 返回 %d 篇", feed, len(papers))
    return feed, papers


def fetch_conference_papers(today: date) -> dict[str, list[dict]]:
    """Return latest proceedings in the current or previous year by venue ID."""
    feeds = {
        "acl": partial(_acl_proceedings, "acl", today),
        "emnlp": partial(_acl_proceedings, "emnlp", today),
        "naacl": partial(_acl_proceedings, "naacl", today),
        "icml": partial(_pmlr_proceedings, "ICML", today),
        "aistats": partial(_pmlr_proceedings, "AISTATS", today),
        "cvpr": partial(_cvf_proceedings, "CVPR", today),
        "iccv": partial(_cvf_proceedings, "ICCV", today),
        "neurips": partial(_neurips_proceedings, today),
        "sigir": partial(_sigir_proceedings, today),
    }
    with ThreadPoolExecutor(max_workers=6) as executor:
        results = [executor.submit(_run_feed, feed, fetch) for feed, fetch in feeds.items()]
        return {feed: papers for feed, papers in (result.result() for result in results) if papers is not None}
