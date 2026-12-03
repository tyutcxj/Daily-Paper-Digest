#!/usr/bin/env python3
"""
Daily arXiv - Main Entry Point
自动追踪 arXiv 最新论文，使用 LLM 进行智能总结
"""

import os
import re
import sys
import logging
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# 添加项目根目录到 Python 路径
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from src.utils import load_config, setup_logging
from src.crawler.arxiv_fetcher import ArxivFetcher
from src.crawler.arxiv_scan_state import ScanState, paper_keys, read_history, utc_timestamp
from src.crawler.zotero_client import ZoteroClient
from src.crawler.personalized_recommender import PersonalizedRecommender
from src.summarizer.paper_summarizer import PaperSummarizer
from src.analyzer.trend_analyzer import TrendAnalyzer


def main():
    """主函数：执行完整的论文追踪和分析流程"""
    # 加载配置
    config = load_config()

    # 设置日志
    setup_logging(config.get('logging', {}))
    logger = logging.getLogger(__name__)

    logger.info("=" * 60)
    logger.info("Daily arXiv - 开始执行")
    logger.info(f"执行时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info("=" * 60)

    try:
        issue_date = datetime.now().date()
        scan_started_at = utc_timestamp(datetime.now(timezone.utc))
        archive_dir = Path(config.get('storage', {}).get('json_path', 'data/papers'))
        checkpoint_path = Path('data/arxiv_scan_state.json')

        # 1. 建立推荐索引并读取上次处理的批次
        recommender = load_recommender(config, logger)
        catalog_config = config.get('research_catalogs', {})
        if catalog_config.get('enabled') and recommender is not None:
            update_catalogs(recommender, catalog_config, logger)
        arxiv_config = config.get('arxiv', {})
        fetcher = ArxivFetcher(arxiv_config)
        published_ids, seed_batch = read_history(archive_dir)
        state = ScanState.load(checkpoint_path, fetcher.categories, seed_batch)
        papers, checkpoints, checked_categories = fetcher.fetch_incremental(
            state.checkpoints, for_recommendations=recommender is not None,
        )
        if not checked_categories:
            raise RuntimeError("本次 arXiv RSS 无可用分类，保留原有进度")

        # 2. 对照已发布日报去重，然后从新候选里选论文
        new_papers = [paper for paper in papers if published_ids.isdisjoint(paper_keys(paper))]
        logger.info("本次增量候选：%d 篇，跨期去重：%d 篇", len(papers), len(papers) - len(new_papers))
        top_n = arxiv_config.get('max_results', 20)
        if recommender is not None and new_papers:
            papers = recommender.rank_papers(
                new_papers, top_n=top_n,
                min_score=config.get('recommendation', {}).get('min_score', 0.14),
            )
            logger.info(f"Zotero 推荐入选 {len(papers)} 篇论文")
        else:
            papers = new_papers[:top_n]

        if papers and (archive_dir / f'papers_{issue_date.isoformat()}.json').is_file():
            logger.info("今天已有一期日报，新批次留到下次更新")
            return

        if papers:
            summarizer = PaperSummarizer(config.get('llm', {}))
            summaries = summarizer.summarize_papers(papers)
            if not summaries:
                raise RuntimeError("本批次摘要全部失败，保留原有进度")
            logger.info("成功总结 %d 篇论文", len(summaries))
            TrendAnalyzer(config).analyze_trends(papers, summaries, issue_date=issue_date)
        else:
            logger.info("本次没有新入选的论文，保留现有日报")

        complete_scan = checked_categories == set(fetcher.categories)
        ScanState(checkpoints, scan_started_at if complete_scan else state.last_successful_scan_at).save(checkpoint_path)
        logger.info("已保存 arXiv 批次进度（%d/%d 类成功检查）",
                    len(checked_categories), len(set(fetcher.categories)))
        set_workflow_outputs(state_saved=True, issue_created=bool(papers))

    except Exception as e:
        logger.error(f"执行过程中出现错误: {e}", exc_info=True)
        raise


def update_catalogs(recommender, config, logger):
    try:
        from src.crawler.research_catalogs import refresh_catalogs

        changed = refresh_catalogs(
            recommender, datetime.now(ZoneInfo("Asia/Shanghai")).date(),
            min_score=config.get("min_score", 0.14),
            max_results=config.get("max_results_per_source", 12),
        )
    except Exception as error:
        logger.warning("研究推荐更新失败（%s），保留已有页面", type(error).__name__)
        return
    if changed:
        set_workflow_outputs(catalog_changed=True)


def set_workflow_outputs(**values):
    if output := os.getenv("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as status:
            for name, value in values.items():
                status.write(f"{name}={str(value).lower()}\n")


def load_recommender(config, logger):
    """Return the Zotero recommender when a usable library is available."""
    scope = os.getenv('ZOTERO_COLLECTION_KEYS', '').strip()
    collection_keys = [key for key in re.split(r'[\s,]+', scope) if key]
    zotero_user_id = os.getenv('ZOTERO_USER_ID')
    zotero_api_key = os.getenv('ZOTERO_API_KEY')

    if not zotero_user_id or not zotero_api_key:
        if collection_keys:
            raise RuntimeError("已指定 Zotero 收藏夹，缺少 Zotero 连接凭据")
        logger.warning("未配置 Zotero API，跳过个性化推荐")
        return None

    try:
        zotero = ZoteroClient(zotero_user_id, zotero_api_key)
        recommender = PersonalizedRecommender(zotero)
        limit = config.get('recommendation', {}).get('max_library_items', 300)
        if recommender.load_user_profile(max_papers=limit, collection_keys=collection_keys):
            return recommender
        if collection_keys:
            raise RuntimeError("指定的 Zotero 收藏夹没有可匹配的文献")
        logger.warning("加载 Zotero 文献失败，使用常规 arXiv 筛选")
    except Exception as error:
        if collection_keys:
            raise RuntimeError("无法建立指定 Zotero 收藏夹的文献索引，保留原有进度") from None
        logger.warning("加载 Zotero 文献失败 (%s)，使用常规 arXiv 筛选", type(error).__name__)
    return None


if __name__ == "__main__":
    main()
