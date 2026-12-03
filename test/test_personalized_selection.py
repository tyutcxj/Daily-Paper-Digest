from unittest import TestCase
from unittest.mock import Mock, patch

from src.crawler.arxiv_fetcher import ArxivFetcher, arxiv_key
from src.crawler.personalized_recommender import PersonalizedRecommender
from src.crawler.zotero_client import ZoteroClient


class PersonalizedSelectionTest(TestCase):
    def test_profile_can_rank_papers_outside_generic_keyword_cap(self):
        sources = {
            "cs.AI": [
                ("2612.00001v1", "Large language model benchmark"),
                ("2612.00002", "Question answering with sparse evidence"),
            ],
            "cs.IR": [
                ("2612.00003", "Retrieval augmented generation with passage search"),
                ("2612.00001v2", "Large language model benchmark"),
            ],
        }

        def feed(url, **kwargs):
            entries = "".join(
                f"<item><title>{title}</title><link>https://arxiv.org/abs/{identifier}</link>"
                f"<description>{title}</description></item>"
                for identifier, title in sources[url.rsplit("/", 1)[-1]]
            )
            return Mock(content=f'<rss version="2.0"><channel>{entries}</channel></rss>'.encode())

        fetcher = ArxivFetcher({
            "categories": list(sources),
            "keywords": ["large language model"],
            "max_results": 1,
            "recommendation_candidates_per_category": 10,
        })
        with patch("src.crawler.arxiv_fetcher.requests.get", side_effect=feed), patch(
            "src.crawler.arxiv_fetcher.time.sleep"
        ):
            legacy = fetcher.fetch_papers()
            candidates = fetcher.fetch_papers(for_recommendations=True)
        self.assertEqual([arxiv_key(paper["id"]) for paper in legacy], ["2612.00001"])
        self.assertEqual([arxiv_key(paper["id"]) for paper in candidates],
                         ["2612.00001", "2612.00002", "2612.00003"])
        self.assertEqual(candidates[0]["categories"], ["cs.AI", "cs.IR"])

        client = Mock()
        client.get_all_items.return_value = [{
            "title": "Retrieval augmented generation via passage evidence",
            "abstract": "Passage search for evidence selection in retrieval augmented generation.",
        }]
        recommender = PersonalizedRecommender(client)
        self.assertTrue(recommender.load_user_profile())
        picks = recommender.rank_papers(candidates, top_n=1)
        self.assertEqual(arxiv_key(picks[0]["id"]), "2612.00003")
        self.assertEqual(picks[0]["relevance_source"], "zotero")

    def test_excludes_saved_and_weak_papers(self):
        client = Mock()
        client.get_all_items.return_value = [{
            "title": "Passage retrieval for retrieval augmented generation",
            "abstract": "Sparse evidence matching and passage ranking.",
            "doi": "10.48550/arXiv.2612.00001",
        }]
        recommender = PersonalizedRecommender(client)
        self.assertTrue(recommender.load_user_profile())
        candidates = [
            {"id": "https://arxiv.org/pdf/2612.00001v3.pdf", "title": "Updated evidence study"},
            {"id": "https://arxiv.org/abs/2612.00002", "title": client.get_all_items.return_value[0]["title"]},
            {"id": "https://arxiv.org/abs/2612.00003", "title": "Dark matter halos", "abstract": "Galaxy formation"},
        ]
        self.assertEqual(recommender.rank_papers(candidates), [])
        self.assertEqual([paper["id"] for paper in recommender.rank_papers(candidates, min_score=0)],
                         ["https://arxiv.org/abs/2612.00003"])
        self.assertTrue(all("relevance_score" not in paper for paper in candidates))

    def test_scoped_profile_still_excludes_papers_saved_elsewhere(self):
        focused = {"title": "Passage retrieval for retrieval augmented generation"}
        outside = {
            "title": "A saved paper in another collection",
            "url": "https://arxiv.org/abs/2612.00003",
        }
        client = Mock()
        client.get_all_items.return_value = [focused, outside]
        client.get_scoped_items.return_value = ([focused], 1)
        recommender = PersonalizedRecommender(client)
        self.assertTrue(recommender.load_user_profile(collection_keys=["fixture"]))
        self.assertEqual(recommender.user_papers, [focused])
        self.assertEqual(recommender.rank_papers([{
            "title": "Updated passage retrieval",
            "id": "https://arxiv.org/abs/2612.00003v2",
        }], min_score=0), [])

    def test_zotero_uses_scholarly_top_level_items_and_exact_limit(self):
        def item(key, item_type, title):
            return {"data": {"key": key, "itemType": item_type, "title": title,
                             "tags": [{"tag": "curated"}, {"tag": "automatic", "type": 1}]}}

        responses = [
            Mock(json=Mock(return_value=[
                item("ATTACH", "attachment", "Attachment"), item("ARTICLE", "journalArticle", "Paper"),
            ])),
            Mock(json=Mock(return_value=[item("PREPRINT", "preprint", "Preprint")])),
        ]
        with patch("src.crawler.zotero_client.requests.get", side_effect=responses) as request:
            library = ZoteroClient("fixture", "fixture").get_all_items(limit=2)
        self.assertEqual([item["id"] for item in library], ["ARTICLE", "PREPRINT"])
        self.assertEqual(library[0]["manual_tags"], ["curated"])
        self.assertEqual([call.kwargs["params"]["start"] for call in request.call_args_list], [0, 2])
        self.assertEqual([call.kwargs["params"]["limit"] for call in request.call_args_list], [2, 1])
        self.assertTrue(all(call.args[0].endswith("/items/top") for call in request.call_args_list))
