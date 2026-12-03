from unittest import TestCase

from src.daily_reader import daily_reader, daily_reader_id


class DailyReaderTest(TestCase):
    def test_complete_archived_summary_and_announcement_version(self):
        paper = {
            "id": "https://arxiv.org/abs/2612.01182",
            "pdf_url": "https://arxiv.org/pdf/2612.01182",
            "title": "A daily paper",
            "authors": ["A. Lee, B. Park"],
            "published": "Wed, 02 Dec 2026 00:00:00 -0500",
            "abstract": "arXiv:2612.01182v3 Announce Type: replace\nAbstract: An existing abstract.",
        }
        summary = "研究问题：原有问题。\n主要方法：主要方法一。\n补充步骤。\n关键贡献：提出评测基准。"
        self.assertEqual(daily_reader_id("2026-12-03", 0), "daily-2026-12-03-0")
        result = daily_reader(paper, {"summary": summary}, "2026-12-03", 0)
        entry, material = result["entry"], result["material"]
        self.assertEqual(entry["issue_date"], "2026-12-03")
        self.assertEqual(entry["paper_anchor"], "entry-0")
        self.assertEqual(entry["authors"], ["A. Lee", "B. Park"])
        self.assertEqual(material["pdf_url"], "https://arxiv.org/pdf/2612.01182v3")
        self.assertEqual(material["abstract"], "An existing abstract.")
        self.assertTrue(material["abstract_full"])
        self.assertEqual(material["basis"], "abstract")
        self.assertEqual(material["analysis"]["methods"], ["主要方法一。\n补充步骤。"])
        self.assertEqual(material["analysis"]["contributions"], ["提出评测基准。"])
        self.assertNotIn("results", material["analysis"])

    def test_reader_preserves_the_end_of_the_original_abstract(self):
        full_abstract = " ".join(["source evidence"] * 30) + ". The final sentence reports limitations."
        reader = daily_reader({"abstract": full_abstract}, None, "2026-12-03", 1)
        self.assertEqual(reader["material"]["abstract"], full_abstract)
        self.assertTrue(reader["material"]["abstract_full"])

    def test_alternative_summary_shapes_and_unknown_material(self):
        paper = {"id": "http://arxiv.org/abs/2605.22823v1", "title": "Earlier paper"}
        result = daily_reader(paper, "逐段保留原来的 AI 摘要。\n本段完整保存。", "2026-05-22", 8)
        self.assertEqual(result["entry"]["url"], "https://arxiv.org/abs/2605.22823v1")
        self.assertEqual(result["material"]["legacy_summary"], "逐段保留原来的 AI 摘要。\n本段完整保存。")
        no_summary = daily_reader(paper, None, "2026-05-22", 8)
        self.assertNotIn("basis", no_summary["material"])
        self.assertNotIn("analysis", no_summary["material"])
        self.assertNotIn("legacy_summary", no_summary["material"])

    def test_hint_cannot_change_paper_identity(self):
        paper = {
            "id": "https://arxiv.org/abs/2612.01182",
            "pdf_url": "https://arxiv.org/pdf/2612.02233v4",
            "abstract": "arXiv:2612.01182v2 Announce Type: new\nAbstract: Existing content.",
        }
        result = daily_reader(paper, None, "2026-12-03", 0)
        self.assertEqual(result["material"]["pdf_url"], "https://arxiv.org/pdf/2612.01182v2")
        result = daily_reader({"id": "https://example.com/abs/2612.01182"}, None, "2026-12-03", 0)
        self.assertNotIn("pdf_url", result["material"])
        with self.assertRaises(ValueError):
            daily_reader_id("../2026-12-03", 0)
