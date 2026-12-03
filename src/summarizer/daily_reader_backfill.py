"""Fill missing archived reading guides using saved abstracts."""

import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile


GUIDES_PATH = Path("data/daily_reader_guides.json")
BATCH_LIMIT = 40
logger = logging.getLogger(__name__)


def missing_papers(papers_dir, summaries_dir, cached_ids):
    """Return the newest usable record for each ID without a saved guide."""
    summarized_ids = set(cached_ids)
    for path in sorted(summaries_dir.glob("summaries_*.json")):
        for summary in json.loads(path.read_text(encoding="utf-8")):
            text = summary.get("summary")
            if isinstance(text, str) and text.strip():
                summarized_ids.add(summary.get("paper_id"))

    pending = {}
    for path in sorted(papers_dir.glob("papers_*.json"), reverse=True):
        for paper in json.loads(path.read_text(encoding="utf-8")):
            paper_id = paper.get("id")
            if not paper_id or paper_id in summarized_ids or paper_id in pending:
                continue
            abstract = re.sub(
                r"^arXiv:\S+\s+Announce Type:\s+\S+\s+Abstract:\s*",
                "", (paper.get("abstract") or "").strip(), count=1,
            )
            if len(abstract) >= 60 and (paper.get("title") or "").strip():
                pending[paper_id] = {"title": paper["title"], "abstract": abstract}
    return pending


def _analyze_archive_record(target, analyzer):
    paper_id, paper = target
    try:
        analysis = analyzer.analyze(
            {"title": paper["title"], "document_type": "arXiv 预印本"},
            {"abstract": paper["abstract"], "basis": "abstract"},
        )
    except Exception as error:
        logger.warning("往期导读生成暂不可用（%s）", type(error).__name__)
        return paper_id, None
    return paper_id, analysis


def _write_cache(path, guides):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with NamedTemporaryFile(mode="w", dir=path.parent, delete=False,
                                encoding="utf-8", newline="\n", prefix=path.name + ".") as file:
            pending = Path(file.name)
            json.dump(guides, file, ensure_ascii=False, indent=2, sort_keys=True)
            file.write("\n")
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def backfill(papers_dir, summaries_dir, path, create_analyzer):
    """Write validated guides and return how many were added to the cache."""
    cached = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    missing = missing_papers(papers_dir, summaries_dir, cached)
    targets = list(missing.items())[:BATCH_LIMIT]
    updates = {}
    if targets:
        analyzer = create_analyzer()
        with ThreadPoolExecutor(max_workers=4) as executor:
            generate = partial(_analyze_archive_record, analyzer=analyzer)
            for paper_id, analysis in executor.map(generate, targets):
                if analysis:
                    updates[paper_id] = {"analysis": analysis, "basis": "abstract"}
    if updates:
        _write_cache(path, {**cached, **updates})
    logger.info("往期导读缺 %d 篇，本次尝试 %d 篇，补齐 %d 篇", len(missing), len(targets), len(updates))
    return len(updates)


def main():
    from src.summarizer.catalog_analysis import CatalogAnalyzer
    from src.utils import load_config, setup_logging

    config = load_config()
    setup_logging(config.get("logging", {}))
    added = backfill(
        Path("data/papers"), Path("data/summaries"), GUIDES_PATH,
        lambda: CatalogAnalyzer(config.get("llm", {})),
    )
    if output := os.getenv("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as status:
            status.write(f"changed={str(bool(added)).lower()}\n")


if __name__ == "__main__":
    main()
