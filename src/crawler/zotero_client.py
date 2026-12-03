"""
Zotero API 客户端 - 用于获取用户论文库
"""

import logging
from collections import Counter
from typing import Any, Dict, List
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)


class ZoteroClient:
    """Zotero API 客户端"""

    BASE_URL = "https://api.zotero.org"
    ITEM_TYPES = (
        "journalArticle", "conferencePaper", "preprint", "thesis", "report", "book", "bookSection"
    )
    TIMEOUT = 20

    def __init__(self, user_id: str, api_key: str):
        self.user_id = user_id
        self.api_key = api_key
        self.library_url = f"{self.BASE_URL}/users/{quote(str(user_id), safe='')}"
        self.headers = {
            "Zotero-API-Key": api_key,
            "Zotero-API-Version": "3",
            "Accept": "application/json",
        }

    def get_recent_items(self, limit: int = 100) -> List[Dict[str, Any]]:
        """获取最近添加的论文。"""
        return self.get_all_items(limit)

    def get_all_items(self, limit: int = 500) -> List[Dict[str, Any]]:
        """按添加时间分页获取库中的学术文献。"""
        return self._get_papers(f"{self.library_url}/items/top", limit)

    def get_collection_items(self, collection_key: str, limit: int = 100) -> List[Dict[str, Any]]:
        """获取特定收藏夹中的论文。"""
        collection = quote(collection_key, safe="")
        return self._get_papers(f"{self.library_url}/collections/{collection}/items/top", limit)

    def _get_papers(self, url: str, limit: int) -> List[Dict[str, Any]]:
        papers = []
        seen_keys = set()
        start = 0

        while len(papers) < limit:
            batch_size = min(100, limit - len(papers))
            params = {
                "limit": batch_size,
                "start": start,
                "sort": "dateAdded",
                "direction": "desc",
                "itemType": " || ".join(self.ITEM_TYPES),
            }
            try:
                response = requests.get(url, headers=self.headers, params=params, timeout=self.TIMEOUT)
                response.raise_for_status()
                items = response.json()
                if not isinstance(items, list):
                    raise ValueError("Unexpected Zotero items response")
            except (requests.exceptions.RequestException, ValueError) as error:
                logger.warning("获取 Zotero 论文失败（%s）", type(error).__name__)
                break

            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("data"), dict):
                    continue
                data = item["data"]
                item_type = data.get("itemType")
                title = (data.get("title") or "").strip()
                key = data.get("key") or item.get("key")
                if not title or item_type not in self.ITEM_TYPES or (key and key in seen_keys):
                    continue

                tags = [tag for tag in (data.get("tags") or []) if tag.get("tag")]
                papers.append({
                    "id": key,
                    "title": title,
                    "authors": self._extract_authors(data.get("creators") or []),
                    "abstract": data.get("abstractNote") or "",
                    "year": (data.get("date") or "")[:4],
                    "doi": data.get("DOI") or "",
                    "url": data.get("url") or "",
                    "tags": [tag["tag"] for tag in tags],
                    "manual_tags": [tag["tag"] for tag in tags if tag.get("type", 0) == 0],
                    "publication": data.get("publicationTitle") or data.get("proceedingsTitle") or "",
                    "type": item_type,
                    "date_added": data.get("dateAdded") or "",
                })
                if key:
                    seen_keys.add(key)
                if len(papers) == limit:
                    break

            if len(items) < batch_size:
                break
            start += len(items)

        logger.info("从 Zotero 获取了 %d 篇论文", len(papers))
        return papers

    def get_collections(self) -> List[Dict[str, Any]]:
        """获取收藏夹。"""
        url = f"{self.library_url}/collections"

        try:
            response = requests.get(url, headers=self.headers, timeout=self.TIMEOUT)
            response.raise_for_status()
            collections = response.json()

            return [
                {
                    "key": c.get("data", {}).get("key"),
                    "name": c.get("data", {}).get("name"),
                    "parent": c.get("data", {}).get("parentCollection")
                }
                for c in collections
            ]

        except (requests.exceptions.RequestException, ValueError) as error:
            logger.warning("获取 Zotero 收藏夹失败（%s）", type(error).__name__)
            return []

    def _extract_authors(self, creators: List[Dict]) -> List[str]:
        """提取作者列表"""
        authors = []
        for creator in creators:
            if creator.get("creatorType") == "author":
                name = ""
                if creator.get("name"):
                    name = creator["name"]
                elif creator.get("lastName"):
                    name = creator["lastName"]
                    if creator.get("firstName"):
                        name = f"{creator['firstName']} {name}"
                if name:
                    authors.append(name)
        return authors

    def extract_research_interests(self, papers: List[Dict[str, Any]]) -> Dict[str, Any]:
        """从用户论文库提取研究兴趣"""
        # 提取关键词
        all_keywords = []
        for paper in papers:
            # 从标题提取
            title_words = paper["title"].lower().split()
            all_keywords.extend([w for w in title_words if len(w) > 3])

            # 从标签提取
            all_keywords.extend([t.lower() for t in paper.get("tags", [])])

            # 从摘要提取关键短语
            abstract = paper.get("abstract", "").lower()
            if abstract:
                # 简单的关键词提取
                keywords = self._extract_keywords_from_text(abstract)
                all_keywords.extend(keywords)

        # 统计词频
        keyword_counts = Counter(all_keywords)
        top_keywords = [kw for kw, count in keyword_counts.most_common(50) if count >= 2]

        # 提取研究领域
        publications = Counter()
        for paper in papers:
            pub = paper.get("publication", "")
            if pub:
                publications[pub.lower()] += 1

        return {
            "top_keywords": top_keywords,
            "keyword_counts": dict(keyword_counts.most_common(100)),
            "publications": dict(publications.most_common(20)),
            "total_papers": len(papers),
            "recent_papers": [
                {
                    "title": p["title"],
                    "abstract": p["abstract"][:200],
                    "tags": p["tags"]
                }
                for p in papers[:20]
            ]
        }

    def _extract_keywords_from_text(self, text: str) -> List[str]:
        """从文本中提取关键词"""
        # 常见的 AI/ML 关键词
        ai_keywords = [
            "transformer", "attention", "neural", "network", "learning",
            "deep", "machine", "reinforcement", "generative", "adversarial",
            "diffusion", "language", "model", "vision", "multimodal",
            "llm", "vlm", "bert", "gpt", "clip", "sam", "segmentation",
            "detection", "classification", "generation", "translation",
            "reasoning", "agent", "rag", "retrieval", "augmented",
            "fine-tuning", "prompt", "embedding", "encoder", "decoder"
        ]

        found_keywords = []
        for kw in ai_keywords:
            if kw in text:
                found_keywords.append(kw)

        return found_keywords
