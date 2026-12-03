from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from src.crawler.arxiv_fetcher import ArxivFetcher, arxiv_key


WEDNESDAY = "Wed, 02 Dec 2026 00:00:00 -0500"
THURSDAY = "Thu, 03 Dec 2026 00:00:00 -0500"
FRIDAY = "Fri, 04 Dec 2026 00:00:00 -0500"


def rss(*papers):
    items = "".join(
        f"<item><title>{title}</title><link>https://arxiv.org/abs/{identifier}</link>"
        f"{f'<pubDate>{announced}</pubDate>' if announced else ''}</item>"
        for identifier, title, announced in papers
    )
    return Mock(content=(
        '<rss version="2.0"><channel><title>arXiv updates</title>'
        f"<lastBuildDate>{FRIDAY}</lastBuildDate>{items}</channel></rss>"
    ).encode())


class ArxivIncrementalTest(TestCase):
    def test_only_unseen_announcement_batches_are_returned(self):
        checkpoint = {"cs.AI": "2026-12-02T05:00:00Z", "cs.IR": "2026-12-02T05:00:00Z"}
        feeds = [
            rss(("2612.00111", "Previously announced", WEDNESDAY),
                ("2612.00112v1", "Fresh announcement", THURSDAY)),
            rss(("2612.00112v2", "Fresh announcement", THURSDAY)),
        ]
        fetcher = ArxivFetcher({"categories": ["cs.AI", "cs.IR"]})
        with patch("src.crawler.arxiv_fetcher.requests.get", side_effect=feeds), patch(
            "src.crawler.arxiv_fetcher.time.sleep"
        ):
            papers, updated, checked = fetcher.fetch_incremental(checkpoint, for_recommendations=True)
        self.assertEqual([arxiv_key(paper["id"]) for paper in papers], ["2612.00112"])
        self.assertEqual(papers[0]["categories"], ["cs.AI", "cs.IR"])
        self.assertEqual(checked, set(checkpoint))
        self.assertEqual(set(updated.values()), {"2026-12-03T05:00:00Z"})
        self.assertEqual(set(checkpoint.values()), {"2026-12-02T05:00:00Z"})

    def test_incomplete_categories_keep_old_checkpoint(self):
        categories = ["cs.AI", "cs.LG", "cs.CL", "cs.CV", "cs.IR"]
        checkpoint = {category: "2026-12-02T05:00:00Z" for category in categories}
        feeds = [
            requests.ConnectionError("offline"),
            Mock(content=b'<rss version="2.0"><channel><title>Incomplete'),
            rss(("2612.00200", "Missing timestamp", "")),
            rss(("2612.00201", "Valid item in malformed batch", THURSDAY),
                ("2612.00202", "", THURSDAY)),
            rss(),
        ]
        fetcher = ArxivFetcher({"categories": categories})
        with patch("src.crawler.arxiv_fetcher.requests.get", side_effect=feeds), patch(
            "src.crawler.arxiv_fetcher.time.sleep"
        ), self.assertLogs("src.crawler.arxiv_fetcher", level="WARNING"):
            papers, updated, checked = fetcher.fetch_incremental(checkpoint, for_recommendations=True)
        self.assertEqual(papers, [])
        self.assertEqual(updated, checkpoint)
        self.assertEqual(checked, {"cs.IR"})

    def test_filtered_batch_advances_and_warns_about_weekday_gap(self):
        checkpoint = {"cs.AI": "2026-12-02T05:00:00Z"}
        feed = rss(("2612.00300", "Unrelated paper", FRIDAY))
        fetcher = ArxivFetcher({"categories": ["cs.AI"], "keywords": ["retrieval"]})
        with patch("src.crawler.arxiv_fetcher.requests.get", return_value=feed), self.assertLogs(
            "src.crawler.arxiv_fetcher", level="WARNING"
        ) as logs:
            papers, updated, checked = fetcher.fetch_incremental(checkpoint)
        self.assertEqual(papers, [])
        self.assertEqual(updated, {"cs.AI": "2026-12-04T05:00:00Z"})
        self.assertEqual(checked, {"cs.AI"})
        self.assertTrue(any("2026-12-02" in message and "2026-12-04" in message for message in logs.output))
