import json
import os
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import main
from src.crawler.arxiv_scan_state import ScanState, read_history


class IncrementalDigestTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        previous = Path.cwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, previous)
        self.archive = Path("data/papers")
        self.archive.mkdir(parents=True)
        self.state_path = Path("data/arxiv_scan_state.json")
        self.old_batch = "2026-12-02T05:00:00Z"
        self.new_batch = "2026-12-03T05:00:00Z"
        self.old_paper = {
            "id": "http://arxiv.org/abs/2612.00001v1",
            "published": "Wed, 02 Dec 2026 00:00:00 -0500",
        }
        self.add_archive(date.today() - timedelta(days=1), [self.old_paper])
        self.output = Path(temp.name, "github-output.txt")
        env = patch.dict(os.environ, {"GITHUB_OUTPUT": str(self.output)})
        env.start()
        self.addCleanup(env.stop)

    def add_archive(self, day, papers):
        (self.archive / f"papers_{day}.json").write_text(json.dumps(papers), encoding="utf-8")

    def run_with(self, papers, summaries=None):
        with patch("main.load_config", return_value={}), patch("main.setup_logging"), patch(
            "main.load_recommender", return_value=None
        ), patch("main.ArxivFetcher") as fetcher, patch("main.PaperSummarizer") as summarize, patch(
            "main.TrendAnalyzer"
        ) as analyzer:
            fetcher.return_value.categories = ["cs.AI"]
            fetcher.return_value.fetch_incremental.return_value = (
                papers, {"cs.AI": self.new_batch}, {"cs.AI"}
            )
            summarize.return_value.summarize_papers.return_value = summaries or []
            main.main()
            return fetcher, summarize, analyzer

    def test_seed_from_archive_and_skip_previous_version(self):
        self.assertEqual(read_history(self.archive), ({"2612.00001"}, self.old_batch))
        repeat = {"pdf_url": "https://arxiv.org/pdf/2612.00001v4.pdf"}
        fetcher, summarize, analyzer = self.run_with([repeat])
        fetcher.return_value.fetch_incremental.assert_called_once_with(
            {"cs.AI": self.old_batch}, for_recommendations=False
        )
        summarize.assert_not_called()
        analyzer.assert_not_called()
        state = ScanState.load(self.state_path, [])
        self.assertEqual(state.checkpoints, {"cs.AI": self.new_batch})
        self.assertEqual(self.output.read_text(), "state_saved=true\nissue_created=false\n")

    def test_today_already_has_an_issue(self):
        self.add_archive(date.today(), [self.old_paper])
        _, summarize, analyzer = self.run_with([{"id": "https://arxiv.org/abs/2612.00002"}])
        summarize.assert_not_called()
        analyzer.assert_not_called()
        self.assertFalse(self.state_path.exists())
        self.assertFalse(self.output.exists())

    def test_total_summary_failure_leaves_the_previous_checkpoint(self):
        ScanState({"cs.AI": self.old_batch}, self.old_batch).save(self.state_path)
        previous = self.state_path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "摘要全部失败"):
            self.run_with([{"id": "https://arxiv.org/abs/2612.00002"}])
        self.assertEqual(self.state_path.read_bytes(), previous)
        self.assertFalse(self.output.exists())

    def test_fresh_issue_saves_checkpoint_and_declares_publication(self):
        paper = {"id": "https://arxiv.org/abs/2612.00002"}
        summary = {"paper_id": paper["id"], "summary": "Example"}
        _, summarize, analyzer = self.run_with([paper], [summary])
        summarize.return_value.summarize_papers.assert_called_once_with([paper])
        analyzer.return_value.analyze_trends.assert_called_once_with(
            [paper], [summary], issue_date=date.today()
        )
        self.assertEqual(ScanState.load(self.state_path, []).checkpoints, {"cs.AI": self.new_batch})
        self.assertEqual(self.output.read_text(), "state_saved=true\nissue_created=true\n")

    def test_catalog_changes_are_available_when_arxiv_fails(self):
        config = {"research_catalogs": {"enabled": True}}
        with patch("main.load_config", return_value=config), patch("main.setup_logging"), patch(
            "main.load_recommender", return_value=object()
        ), patch("main.ArxivFetcher") as fetcher, patch(
            "src.crawler.research_catalogs.refresh_catalogs", return_value=True
        ) as refresh:
            fetcher.return_value.categories = ["cs.AI"]
            fetcher.return_value.fetch_incremental.return_value = [], {}, set()
            with self.assertRaisesRegex(RuntimeError, "无可用分类"):
                main.main()
        refresh.assert_called_once()
        self.assertEqual(self.output.read_text(), "catalog_changed=true\n")
        self.assertFalse(self.state_path.exists())
