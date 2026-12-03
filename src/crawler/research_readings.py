"""Backfill and cache article reading guides for the public research catalog."""

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from src.catalog_entries import (
    CONFIGURED_REPORTS,
    READINGS_PATH,
    RECOMMENDATIONS_PATH,
    abstract_excerpt,
    public_https,
    reader_targets,
)
from src.summarizer.catalog_analysis import ANALYSIS_VERSION, CatalogAnalyzer
from src.utils import load_config, setup_logging

from .reader_sources import load_full_reader_abstract, load_reader_source, reusable_abstract

logger = logging.getLogger(__name__)
BASIS_PRIORITY = {"abstract": 1, "official_page": 2, "full_text": 3}
ENTRY_FIELDS = ("title", "url", "label", "date", "date_label", "document_type", "reading_note")


def _load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _needs_refresh(record, today, retry_incomplete):
    if not record:
        return True
    material = record.get("material", {})
    elapsed = (today - date.fromisoformat(record["attempted_on"])).days
    if not material.get("analysis") or record.get("analysis_version") != ANALYSIS_VERSION:
        return retry_incomplete or elapsed >= 1
    if material.get("basis") == "abstract" and material.get("pdf_mode") not in {"frame", "fetch"}:
        return elapsed >= 7
    return False


def _read_target(target, previous, analyzer, today):
    entry = target["entry"]
    record = {**previous, "attempted_on": today.isoformat()}
    material = previous.get("material", {}).copy()
    try:
        source = load_reader_source(entry)
    except Exception as error:
        logger.warning("原文提取暂不可用（%s）", type(error).__name__)
        source = {}

    if source.get("abstract") and reusable_abstract(source.get("abstract_url")):
        material.update(abstract=source["abstract"], abstract_full=True, abstract_url=source["abstract_url"])
    elif source.get("abstract") and not material.get("abstract_full"):
        material["abstract"] = abstract_excerpt(source["abstract"])
    if source.get("authors"):
        material["authors"] = source["authors"]
    if public_https(source.get("pdf_url")):
        material["pdf_url"] = source["pdf_url"]
        published = source.get("published_pdf_url")
        if public_https(published) and published != material["pdf_url"]:
            material["published_pdf_url"] = published
        else:
            material.pop("published_pdf_url", None)
        pdf_mode = source.get("pdf_mode")
        if pdf_mode in {"frame", "fetch"}:
            material["pdf_mode"] = pdf_mode
        else:
            material.pop("pdf_mode", None)

    basis = source.get("basis")
    previous_basis = material.get("basis")
    if analyzer is not None and basis in BASIS_PRIORITY and (
        not material.get("analysis")
        or BASIS_PRIORITY[basis] > BASIS_PRIORITY.get(previous_basis, 0)
        or previous.get("analysis_version") != ANALYSIS_VERSION
    ):
        analysis = analyzer.analyze(entry, source)
        if analysis:
            material.update(basis=basis, analysis=analysis)
            record["analysis_version"] = ANALYSIS_VERSION
    if not material.get("analysis") and basis in BASIS_PRIORITY:
        material["basis"] = basis
    return {**record, "material": material}


def _update_full_abstracts(records, targets, today):
    tasks = {}
    with ThreadPoolExecutor(max_workers=3) as executor:
        for key, target in targets.items():
            if key not in records:
                continue
            record = records[key]
            material = record.get("material", {})
            last_check = record.get("abstract_checked_on")
            if material.get("abstract_full") or (last_check and (today - date.fromisoformat(last_check)).days < 7):
                continue
            url = target["entry"]["url"]
            if not reusable_abstract(url) and material.get("published_pdf_url") and material.get("pdf_url"):
                preprint = urlsplit(material["pdf_url"])
                if preprint.hostname == "arxiv.org" and preprint.path.startswith("/pdf/"):
                    url = f"https://arxiv.org/abs/{preprint.path.removeprefix('/pdf/').removesuffix('.pdf')}"
            if reusable_abstract(url):
                tasks[key] = executor.submit(load_full_reader_abstract, url)

        for key, task in tasks.items():
            record = records[key]
            try:
                full = task.result()
            except Exception as error:
                logger.warning("原文摘要暂不可补全（%s）", type(error).__name__)
                full = {}
            records[key] = {
                **record,
                "abstract_checked_on": today.isoformat(),
                "material": {**record.get("material", {}), **full},
            }


def refresh_readings(targets, analyzer, today, *, path=READINGS_PATH, batch_limit=24,
                     retry_incomplete=False, abstracts_only=False):
    """Keep existing links valid and cap how many new guides are analyzed per run."""
    current = _load(path)
    updated = current.copy()
    due = [] if abstracts_only else [
        key for key in targets if _needs_refresh(current.get(key), today, retry_incomplete)
    ]
    due.sort(key=lambda key: key in current)
    with ThreadPoolExecutor(max_workers=3) as executor:
        tasks = {
            key: executor.submit(_read_target, targets[key], current.get(key, {}), analyzer, today)
            for key in due[:batch_limit]
        }
        for key, task in tasks.items():
            try:
                updated[key] = task.result()
            except Exception as error:
                logger.warning("导读生成暂不可用（%s）", type(error).__name__)

    for key, target in targets.items():
        if key in updated:
            updated[key] = {
                **updated[key],
                "kind": target["kind"],
                "entry": {field: target["entry"][field] for field in ENTRY_FIELDS if target["entry"].get(field)},
            }

    _update_full_abstracts(updated, targets, today)
    summarized = sum(bool(updated.get(key, {}).get("material", {}).get("analysis")) for key in targets)
    full_abstracts = sum(bool(updated.get(key, {}).get("material", {}).get("abstract_full")) for key in targets)
    logger.info("当前站内阅读：%d 篇，已生成中文导读 %d 篇，完整原文摘要 %d 篇",
                len(targets), summarized, full_abstracts)
    if updated == current:
        return False

    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(updated, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    pending.replace(path)
    return True


def main():
    config = load_config()
    setup_logging(config.get("logging", {}))
    targets = reader_targets(_load(RECOMMENDATIONS_PATH), _load(CONFIGURED_REPORTS))
    if not targets:
        return
    abstracts_only = os.getenv("READERS_ABSTRACTS_ONLY") == "true"
    analyzer = None
    if not abstracts_only:
        try:
            analyzer = CatalogAnalyzer(config.get("llm", {}))
        except Exception as error:
            logger.warning("导读模型暂不可用（%s），继续获取公开原文信息", type(error).__name__)
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    if refresh_readings(targets, analyzer, today, retry_incomplete=os.getenv("READERS_RETRY") == "true",
                        abstracts_only=abstracts_only):
        if output := os.getenv("GITHUB_OUTPUT"):
            with open(output, "a", encoding="utf-8") as status:
                status.write("changed=true\n")


if __name__ == "__main__":
    main()
