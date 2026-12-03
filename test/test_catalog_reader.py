import json
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from generate_static import publish_readers, recommendations_html
from src.catalog_entries import reader_id, reader_targets
from src.crawler.research_readings import refresh_readings
from src.summarizer.catalog_analysis import _parse_analysis


class CatalogReaderTest(TestCase):
    def test_model_formatting_can_be_parsed_without_publishing_it(self):
        response = '导读如下\n```json\n{"overview":"文章速览","methods":["明确的实验设计"]}\n```'
        self.assertEqual(_parse_analysis(response)["methods"], ["明确的实验设计"])
        self.assertIsNone(_parse_analysis('{"overview":"未完成","methods":'))

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.cache = self.directory / "readings.json"
        self.entry = {"title": "A <Paper>", "url": "https://arxiv.org/abs/2612.00001"}
        self.feeds = {"feed": [self.entry]}
        self.targets = reader_targets({"conferences": self.feeds}, [])
        self.key = reader_id(self.entry)
        self.today = date(2026, 12, 3)
        abstract_lookup = patch("src.crawler.research_readings.load_full_reader_abstract", return_value={})
        abstract_lookup.start()
        self.addCleanup(abstract_lookup.stop)

    def test_reader_backfill_keeps_guide_and_omits_source_text(self):
        analyzer = Mock()
        analyzer.analyze.return_value = {"overview": "公开论文导读", "results": ["作者报告的结果"]}
        source = {
            "source_text": "unpublished payload for test",
            "abstract": " ".join(["public"] * 50),
            "basis": "full_text",
            "pdf_url": "https://arxiv.org/pdf/2612.00001",
            "pdf_mode": "frame",
        }
        with patch("src.crawler.research_readings.load_reader_source", return_value=source) as load:
            self.assertTrue(refresh_readings(self.targets, analyzer, self.today, path=self.cache))
            self.assertFalse(refresh_readings(self.targets, analyzer, self.today + timedelta(days=1),
                                              path=self.cache))
        self.assertEqual(load.call_count, 1)
        self.assertEqual(analyzer.analyze.call_count, 1)
        saved = self.cache.read_text(encoding="utf-8")
        self.assertNotIn(source["source_text"], saved)
        self.assertEqual(saved.count("public"), 24)
        publish_readers(self.directory, "2026-12-03", self.targets, json.loads(saved))
        page = (self.directory / "read" / f"{self.key}.html").read_text(encoding="utf-8")
        self.assertIn("A &lt;Paper&gt;", page)
        self.assertIn("公开论文导读", page)
        self.assertIn('src="https://arxiv.org/pdf/2612.00001#', page)
        catalog = recommendations_html(self.feeds, conferences=True)
        self.assertIn(f'href="read/{self.key}.html"', catalog)
        self.assertNotIn('target="_blank"', catalog)

    def test_guide_can_retry_if_the_material_is_temporarily_unavailable(self):
        analyzer = Mock()
        source = {"source_text": "public report excerpt", "basis": "official_page"}
        with patch("src.crawler.research_readings.load_reader_source", side_effect=[{}, source]) as load:
            self.assertTrue(refresh_readings(self.targets, analyzer, self.today, path=self.cache))
            self.assertFalse(refresh_readings(self.targets, analyzer, self.today, path=self.cache))
            analyzer.analyze.return_value = {"overview": "摘要"}
            self.assertTrue(refresh_readings(self.targets, analyzer, self.today, path=self.cache,
                                             retry_incomplete=True))
        self.assertEqual(load.call_count, 2)
        self.assertEqual(analyzer.analyze.call_count, 1)
        self.assertIn("摘要", self.cache.read_text(encoding="utf-8"))

    def test_abstract_refresh_does_not_repeat_the_analysis_or_load_the_pdf(self):
        reader = {
            **self.targets[self.key],
            "attempted_on": self.today.isoformat(),
            "material": {"abstract": "An excerpt", "analysis": {"overview": "已有导读"}},
        }
        self.cache.write_text(json.dumps({self.key: reader}), encoding="utf-8")
        full = {"abstract": "A full abstract. It keeps the last sentence.", "abstract_full": True,
                "abstract_url": self.entry["url"]}
        with patch("src.crawler.research_readings.load_full_reader_abstract", return_value=full), patch(
            "src.crawler.research_readings.load_reader_source"
        ) as source:
            self.assertTrue(refresh_readings(self.targets, None, self.today, path=self.cache, abstracts_only=True))
        source.assert_not_called()
        saved = json.loads(self.cache.read_text(encoding="utf-8"))
        self.assertEqual(saved[self.key]["material"]["analysis"], reader["material"]["analysis"])
        publish_readers(self.directory, "2026-12-03", self.targets, saved)
        page = (self.directory / "read" / f"{self.key}.html").read_text(encoding="utf-8")
        self.assertIn("原文摘要", page)
        self.assertIn(full["abstract"], page)
