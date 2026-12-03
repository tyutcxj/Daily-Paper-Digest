"""Rank new arXiv papers using the nearby scholarly records in Zotero."""

import logging
import re
from typing import Any, Dict, List
from unicodedata import normalize as normalize_text

import numpy as np
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from sklearn.preprocessing import normalize

from .arxiv_fetcher import RSS_HEADER, arxiv_key

logger = logging.getLogger(__name__)

STOP_WORDS = sorted(ENGLISH_STOP_WORDS | {
    "approach", "approaches", "dataset", "datasets", "demonstrate", "experiment",
    "experiments", "framework", "frameworks", "method", "methods", "paper",
    "papers", "performance", "propose", "proposed", "result", "results", "study",
    "studies", "work",
})


def _title_key(title):
    return " ".join(re.findall(r"\w+", normalize_text("NFKC", title).casefold()))


def _paper_text(paper, *, include_tags=False):
    title = paper.get("title") or ""
    abstract = RSS_HEADER.sub("", paper.get("abstract") or "")
    if include_tags:
        tags = paper.get("manual_tags", paper.get("tags")) or []
        abstract = " ".join([abstract, *(tag for tag in tags if tag)])
    return title, abstract


class PersonalizedRecommender:
    def __init__(self, zotero_client):
        self.zotero = zotero_client
        self.user_papers = []
        self.saved_papers = []
        self.user_vectors = None
        self.vectorizer = None

    def load_user_profile(self, max_papers: int = 300, *, collection_keys=()) -> bool:
        self.vectorizer = None
        self.user_vectors = None
        self.saved_papers = self.zotero.get_all_items(limit=max_papers)
        if collection_keys:
            if not self.saved_papers:
                raise RuntimeError("无法读取 Zotero 库以去除已收藏的论文")
            selected, collection_count = self.zotero.get_scoped_items(collection_keys, limit=max_papers)
            logger.info("已读取指定范围内的 %d 个 Zotero 收藏夹", collection_count)
        else:
            selected = self.saved_papers
        self.user_papers = [
            item for item in selected
            if (item.get("title") or "").strip()
        ]
        if not self.user_papers:
            return False
        try:
            self._fit_vectors([])
        except ValueError:
            logger.warning("Zotero 文献没有可用于匹配的文本")
            return False
        logger.info("已建立 Zotero 文献索引：%d 篇", len(self.user_papers))
        return True

    def _fit_vectors(self, candidates):
        library = [_paper_text(paper, include_tags=True) for paper in self.user_papers]
        corpus = [f"{title} {abstract}" for title, abstract in [*library, *candidates]]
        vectorizer = TfidfVectorizer(
            stop_words=STOP_WORDS,
            ngram_range=(1, 2),
            sublinear_tf=True,
        )
        self.vectorizer = vectorizer.fit(corpus)
        self.user_vectors = self._vectorize(library)

    def _vectorize(self, documents):
        titles, abstracts = zip(*documents)
        title_vectors = self.vectorizer.transform(titles)
        abstract_vectors = self.vectorizer.transform(abstracts)
        # Normalize the fields separately so a long abstract cannot drown out its title.
        return normalize(0.55 * title_vectors + 0.45 * abstract_vectors)

    def rank_papers(
        self, papers: List[Dict[str, Any]], top_n: int = 20, min_score: float = 0.14
    ) -> List[Dict[str, Any]]:
        if not papers or top_n <= 0:
            return []
        if self.user_vectors is None:
            return papers[:top_n]

        saved_titles = {_title_key(item["title"]) for item in self.saved_papers if item.get("title")}
        saved_ids = {
            arxiv_key(item.get(field)) for item in self.saved_papers for field in ("url", "doi")
        } - {""}
        eligible = [
            paper for paper in papers
            if _title_key(paper.get("title") or "") not in saved_titles
            and arxiv_key(paper.get("id")) not in saved_ids
        ]
        if not eligible:
            return []
        candidate_text = [_paper_text(paper) for paper in eligible]
        # Include candidate vocabulary so papers with little library overlap remain low-scoring.
        self._fit_vectors(candidate_text)
        similarities = cosine_similarity(self._vectorize(candidate_text), self.user_vectors)
        neighbor_count = min(3, len(self.user_papers))
        nearby = np.partition(similarities, -neighbor_count, axis=1)[:, -neighbor_count:]
        maximum = np.max(nearby, axis=1)
        scores = np.clip(0.8 * maximum + 0.2 * np.mean(nearby, axis=1), 0.0, 1.0)
        ordered = np.argsort(-scores, kind="stable")
        matches = [
            {
                **eligible[idx], "relevance_score": float(scores[idx]),
                "max_similarity": float(np.clip(maximum[idx], 0.0, 1.0)),
                "relevance_source": "zotero",
            }
            for idx in ordered if scores[idx] >= min_score
        ]
        logger.info(
            "Zotero 筛选：%d 篇候选，%d 篇已收藏，%d 篇达到阈值 %.2f",
            len(papers), len(papers) - len(eligible), len(matches), min_score,
        )
        return matches[:top_n]

    def get_recommendation_summary(self, papers: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not self.user_papers:
            return {}
        scores = [p.get("relevance_score", 0) for p in papers]
        return {
            "user_papers_count": len(self.user_papers),
            "recommended_count": len(papers),
            "avg_relevance_score": float(np.mean(scores)) if scores else 0.0,
            "max_relevance_score": max(scores, default=0.0),
            "min_relevance_score": min(scores, default=0.0),
        }

    def find_similar_to_paper(self, paper: Dict[str, Any], top_n: int = 5) -> List[Dict[str, Any]]:
        if self.user_vectors is None:
            return []
        vector = self._vectorize([_paper_text(paper)])
        similarities = cosine_similarity(vector, self.user_vectors)[0]
        top = np.argsort(-similarities, kind="stable")[:top_n]
        return [
            {**self.user_papers[idx], "similarity": float(similarities[idx])}
            for idx in top if similarities[idx] > 0.1
        ]
