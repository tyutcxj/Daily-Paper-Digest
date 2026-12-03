"""
arXiv 论文爬取模块 - 使用 RSS feed 避免 API 限流
"""

import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping
from urllib.parse import unquote, urlsplit

import feedparser
import requests

logger = logging.getLogger(__name__)

ARXIV_ID = re.compile(r"(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?", re.I)
RSS_HEADER = re.compile(r"\AarXiv:\S+\s+Announce Type:[^\r\n]*\s+Abstract:\s*", re.I)
REQUEST_INTERVAL = 3
MAX_EXPORT_RESULTS = 160


def arxiv_key(url: str) -> str:
    """Return the versionless identifier from an arXiv link, ID or DOI."""
    if not isinstance(url, str):
        return ""
    reference = url.strip()
    if reference.lower().startswith("arxiv:"):
        reference = reference[6:].lstrip()
    try:
        parts = urlsplit(reference)
    except ValueError:
        return ""

    path = unquote(parts.path).strip("/")
    host = parts.hostname or ""
    document_paths = {"abs", "pdf", "html", "e-print"}
    doi_prefix = "10.48550/arxiv."
    if host == "arxiv.org" or host.endswith(".arxiv.org"):
        kind, _, path = path.partition("/")
        if kind not in document_paths:
            return ""
    elif host and (host not in {"doi.org", "dx.doi.org"} or not path.lower().startswith(doi_prefix)):
        return ""
    elif not host and path.partition("/")[0] in document_paths:
        path = path.partition("/")[2]

    if path.lower().startswith(doi_prefix):
        path = path[len(doi_prefix):]

    match = ARXIV_ID.fullmatch(re.sub(r"\.pdf$", "", path, flags=re.I))
    return match.group(1).lower() if match else ""


class ArxivFetcher:
    """arXiv 论文爬取器"""

    def __init__(self, config: Dict[str, Any]):
        self.categories = config.get('categories', ['cs.AI'])
        self.keywords = config.get('keywords', [])
        self.max_results = config.get('max_results', 20)
        self.recommendation_candidates_per_category = config.get('recommendation_candidates_per_category', 160)
        self.sort_by = config.get('sort_by', 'submittedDate')
        self.sort_order = config.get('sort_order', 'descending')

    def fetch_papers(self, *, for_recommendations: bool = False) -> List[Dict[str, Any]]:
        """从 RSS 获取普通日报或供个性化排序的候选论文。"""
        limit = self.recommendation_candidates_per_category if for_recommendations else self.max_results
        if limit <= 0:
            return []
        filter_keywords = not for_recommendations
        papers = self._fetch_from_rss(limit, filter_keywords=filter_keywords)
        if not papers:
            logger.info("RSS feed 没有返回符合条件的论文，尝试 arXiv export API")
            if self.categories:
                time.sleep(REQUEST_INTERVAL)
            papers = self._fetch_from_export(limit, filter_keywords=filter_keywords)

        unique_papers = self._deduplicate(papers)
        if not for_recommendations:
            unique_papers = unique_papers[:self.max_results]
        logger.info("成功获取 %d 篇 arXiv 论文", len(unique_papers))
        return unique_papers

    def fetch_incremental(
        self, checkpoints: Mapping[str, str], *, for_recommendations: bool = False,
    ) -> tuple[List[Dict[str, Any]], dict[str, str], set[str]]:
        """Read announcement batches newer than each category's UTC checkpoint.

        The caller commits the returned checkpoints after a successful scan.
        The third result contains categories whose RSS feeds were checked successfully.
        """
        limit = self.recommendation_candidates_per_category if for_recommendations else self.max_results
        next_checkpoints = dict(checkpoints)
        checked_categories = set()
        papers = []
        if limit <= 0:
            return papers, next_checkpoints, checked_categories

        for index, category in enumerate(self.categories):
            if index:
                time.sleep(REQUEST_INTERVAL)
            feed = self._request_rss(category)
            if feed is None:
                continue
            if feed.bozo or not feed.version.startswith("rss") or not feed.feed.get("title"):
                logger.warning("arXiv RSS 分类 %s 返回的订阅源不完整，保留原检查点", category)
                continue

            # The channel build time can change without a new release. Item
            # pubDate is arXiv's official announcement time, including revisions.
            if any(not entry.get("published_parsed") for entry in feed.entries):
                logger.warning("arXiv RSS 分类 %s 有条目缺少公告时间，保留原检查点", category)
                continue

            previous = checkpoints.get(category, "")
            announcements = set()
            category_papers = []
            for entry in feed.entries:
                announced_at = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                if announced_at <= previous:
                    continue
                paper = self._parse_rss_entry(entry, category)
                if paper is None:
                    logger.warning("arXiv RSS 分类 %s 有条目无法解析，保留原检查点", category)
                    break
                announcements.add(announced_at)
                if for_recommendations or self._matches_keywords(paper):
                    category_papers.append(paper)
            else:
                checked_categories.add(category)
                if not announcements:
                    continue
                ordered_announcements = sorted(announcements)
                self._warn_unobserved_batches(category, previous, ordered_announcements)
                next_checkpoints[category] = ordered_announcements[-1]
                papers.extend(category_papers[:limit])

        papers = self._deduplicate(papers)
        if not for_recommendations:
            papers = papers[:self.max_results]
        logger.info("arXiv 增量扫描：%d 个分类检查成功，%d 篇候选", len(checked_categories), len(papers))
        return papers, next_checkpoints, checked_categories

    @staticmethod
    def _warn_unobserved_batches(category: str, previous: str, announcements: list[str]) -> None:
        batches = ([previous] if previous else []) + announcements
        for last, latest in zip(batches, batches[1:]):
            day = date.fromisoformat(last[:10]) + timedelta(days=1)
            next_day = date.fromisoformat(latest[:10])
            while day < next_day:
                if day.weekday() < 5:
                    logger.warning(
                        "arXiv RSS 分类 %s 的可见公告批次 %s 至 %s 之间跨有工作日",
                        category, last[:10], latest[:10],
                    )
                    break
                day += timedelta(days=1)

    @staticmethod
    def _request_rss(category: str):
        try:
            response = requests.get(f"https://rss.arxiv.org/rss/{category}", timeout=20)
            response.raise_for_status()
        except requests.RequestException as error:
            logger.warning("获取 %s 的 RSS feed 失败: %s", category, error)
            return None
        return feedparser.parse(response.content)

    def _fetch_from_rss(self, limit: int, *, filter_keywords: bool) -> List[Dict[str, Any]]:
        papers = []
        for index, category in enumerate(self.categories):
            if index:
                time.sleep(REQUEST_INTERVAL)
            feed = self._request_rss(category)
            if feed is None:
                continue
            if feed.bozo:
                logger.warning("RSS feed 解析警告 (%s): %s", category, feed.bozo_exception)
            for entry in feed.entries[:limit]:
                paper = self._parse_rss_entry(entry, category)
                if paper and (not filter_keywords or self._matches_keywords(paper)):
                    papers.append(paper)
        return papers

    def _fetch_from_export(self, limit: int, *, filter_keywords: bool) -> List[Dict[str, Any]]:
        """在 RSS 无结果时通过 arXiv export API 获取候选。"""
        limit = min(limit, MAX_EXPORT_RESULTS)
        papers = []
        ns = {'atom': 'http://www.w3.org/2005/Atom', 'arxiv': 'http://arxiv.org/schemas/atom'}
        for index, category in enumerate(self.categories):
            if index:
                time.sleep(REQUEST_INTERVAL)
            try:
                response = requests.get(
                    "https://export.arxiv.org/api/query",
                    params={
                        "search_query": f"cat:{category}",
                        "sortBy": "submittedDate",
                        "sortOrder": "descending",
                        "start": 0,
                        "max_results": limit,
                    },
                    timeout=30,
                )
                response.raise_for_status()
                root = ET.fromstring(response.content)
            except (requests.RequestException, ET.ParseError) as error:
                logger.warning("从 export API 获取 %s 失败: %s", category, error)
                continue

            for entry in root.findall('atom:entry', ns)[:limit]:
                paper = self._parse_atom_entry(entry, ns, category)
                if paper and (not filter_keywords or self._matches_keywords(paper)):
                    papers.append(paper)
        return papers

    def _matches_keywords(self, paper: Dict[str, Any]) -> bool:
        text = f"{paper['title']} {paper['abstract']}".lower()
        return not self.keywords or any(keyword.lower() in text for keyword in self.keywords)

    @staticmethod
    def _deduplicate(papers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        unique_papers = {}
        for paper in papers:
            key = arxiv_key(paper['id']) or paper['id']
            if key not in unique_papers:
                unique_papers[key] = paper
                continue
            categories = unique_papers[key]['categories'] + paper['categories']
            unique_papers[key]['categories'] = list(dict.fromkeys(categories))
        return list(unique_papers.values())

    def _parse_atom_entry(self, entry, ns: dict, category: str) -> Dict[str, Any]:
        """解析 Atom 条目"""
        try:
            title = " ".join(entry.findtext('atom:title', '', ns).split())
            abstract = " ".join(entry.findtext('atom:summary', '', ns).split())
            link = entry.findtext('atom:id', '', ns).strip()
            if not title or not link:
                return None

            # 提取作者
            authors = []
            for author in entry.findall('atom:author', ns):
                name = author.find('atom:name', ns)
                if name is not None:
                    authors.append(name.text)

            # 提取 PDF 链接
            pdf_url = ''
            for link_elem in entry.findall('atom:link', ns):
                if link_elem.get('title') == 'pdf':
                    pdf_url = link_elem.get('href', '')
                    break

            if not pdf_url:
                arxiv_id = urlsplit(link).path.partition('/abs/')[2] or arxiv_key(link)
                pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"

            # 提取日期
            published = entry.find('atom:published', ns).text if entry.find('atom:published', ns) is not None else ''
            updated = entry.find('atom:updated', ns).text if entry.find('atom:updated', ns) is not None else published
            primary_element = entry.find('arxiv:primary_category', ns)
            primary = primary_element.get('term') if primary_element is not None else None
            categories = dict.fromkeys([primary or category, category])
            for element in entry.findall('atom:category', ns):
                if term := element.get('term'):
                    categories[term] = None

            paper = {
                'id': link,
                'title': title,
                'authors': authors,
                'abstract': abstract,
                'categories': list(categories),
                'published': published,
                'updated': updated,
                'pdf_url': pdf_url,
                'primary_category': primary or category,
                'comment': '',
                'journal_ref': None,
                'doi': None,
                'links': [link]
            }
            return paper
        except Exception as e:
            logger.warning(f"解析 Atom 条目失败: {e}")
            return None

    def _parse_rss_entry(self, entry, category: str) -> Dict[str, Any]:
        """解析 RSS 条目"""
        try:
            # 提取 arXiv ID
            link = entry.get('link', '')
            paper_id = link.replace('http://', 'https://').rstrip('/')

            # 提取标题（去除多余空白）
            title = entry.get('title', '').replace('\n', ' ').strip()
            if title.startswith('arXiv:'):
                title = title.split(':', 1)[1].strip()
            if not paper_id or not title:
                return None

            # 提取作者
            authors = []
            if hasattr(entry, 'authors'):
                authors = [a.get('name', '') for a in entry.authors]
            elif hasattr(entry, 'author'):
                authors = [entry.author]

            # 提取摘要
            abstract = entry.get('summary', '').strip()
            # 清理 HTML 标签和 RSS 通知前缀
            abstract = RSS_HEADER.sub('', re.sub(r'<[^>]+>', '', abstract))
            categories = dict.fromkeys([category])
            for tag in entry.get('tags', []):
                if term := tag.get('term'):
                    categories[term] = None

            # 提取 PDF 链接
            pdf_url = ''
            if hasattr(entry, 'links'):
                for link in entry.links:
                    if link.get('type') == 'application/pdf':
                        pdf_url = link.get('href', '')
                        break

            if not pdf_url:
                # 构造 PDF URL
                arxiv_id = urlsplit(paper_id).path.partition('/abs/')[2] or arxiv_key(paper_id)
                pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"

            paper = {
                'id': paper_id,
                'title': title,
                'authors': authors,
                'abstract': abstract,
                'categories': list(categories),
                'published': entry.get('published', datetime.now().strftime('%Y-%m-%d %H:%M:%S')),
                'updated': entry.get('updated', entry.get('published', '')),
                'pdf_url': pdf_url,
                'primary_category': category,
                'comment': entry.get('arxiv_comment', ''),
                'journal_ref': None,
                'doi': None,
                'links': [link]
            }
            return paper
        except Exception as e:
            logger.warning(f"解析 RSS 条目时出现错误: {e}")
            return None

    def fetch_recent_papers(self, days=1) -> List[Dict[str, Any]]:
        """获取最近几天的论文"""
        return self.fetch_papers()
