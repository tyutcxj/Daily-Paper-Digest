import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from src.crawler.personalized_recommender import PersonalizedRecommender
from src.crawler.research_catalogs import refresh_catalogs


def article(title, identifier, **fields):
    return {
        "id": identifier,
        "title": title,
        "url": f"https://example.org/{identifier}",
        "label": "Proceedings",
        **fields,
    }


class ResearchCatalogTest(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name, "research_recommendations.json")
        self.saved = {"title": "Passage retrieval for retrieval augmented generation via evidence",
                      "abstract": "Passage retrieval and evidence ranking for question answering.",
                      "manual_tags": ["personal Zotero tag"]}
        profile = PersonalizedRecommender(Mock(get_all_items=Mock(return_value=[self.saved])))
        self.assertTrue(profile.load_user_profile())
        self.profile = profile

    def refresh(self, *, conferences, reports):
        feeds = {"conferences": Mock(return_value=conferences), "reports": Mock(return_value=reports)}
        with patch("src.crawler.research_catalogs.FEEDS", feeds):
            return refresh_catalogs(self.profile, date(2026, 12, 3), min_score=0.14,
                                    max_results=12, path=self.path)

    def test_ranking_and_public_projection(self):
        overlapping = article("Evidence ranking and passage retrieval", "matches", date="2026-11",
                              abstract="Retrieval augmented generation for question answering.",
                              private_field="never publish")
        saved = article(self.saved["title"], "saved")
        unrelated = article("Particle scattering within cosmic nebulae", "unrelated")
        insecure = {**overlapping, "url": "http://example.org/insecure"}
        feeds = {"acl": [saved, unrelated, insecure, overlapping],
                 "another": [overlapping.copy()]}
        self.assertTrue(self.refresh(conferences=feeds, reports={}))
        contents = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(contents["conferences"]["another"], [])
        match, = contents["conferences"]["acl"]
        self.assertEqual(match["url"], overlapping["url"])
        self.assertEqual(match["date"], "2026-11")
        self.assertNotIn("abstract", match)
        self.assertNotIn("private_field", match)
        self.assertNotIn(self.saved["title"], self.path.read_text(encoding="utf-8"))
        self.assertFalse(self.refresh(conferences=feeds, reports={}))

    def test_failed_source_keeps_results_and_successful_empty_source_clears(self):
        paper = article("Evidence ranking and passage retrieval", "published")
        self.assertTrue(self.refresh(conferences={"acl": [paper], "emnlp": [paper]},
                                     reports={"publisher": [paper]}))
        before = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertTrue(self.refresh(conferences={"emnlp": []}, reports={"publisher": []}))
        after = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(after["conferences"]["acl"], before["conferences"]["acl"])
        self.assertEqual(after["reports"]["publisher"], [])
