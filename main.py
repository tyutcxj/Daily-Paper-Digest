#!/usr/bin/env python3
"""
Daily arXiv - Main Entry Point
自动追踪 arXiv 最新论文，使用 LLM 进行智能总结
"""

import os
import sys
import logging
from pathlib import Path
from datetime import datetime

# 添加项目根目录到 Python 路径
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from src.utils import load_config, setup_logging
from src.crawler.arxiv_fetcher import ArxivFetcher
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
        # 1. 建立推荐索引后再决定抓取范围
        recommender = load_recommender(config, logger)
        logger.info("步骤 1/4: 获取 arXiv 论文...")
        arxiv_config = config.get('arxiv', {})
        fetcher = ArxivFetcher(arxiv_config)
        papers = fetcher.fetch_papers(for_recommendations=recommender is not None)
        logger.info(f"成功获取 {len(papers)} 篇候选论文")

        if not papers:
            logger.warning("未获取到任何论文，流程结束")
            return

        # 2. 个性化推荐（基于 Zotero 库）
        logger.info("步骤 2/4: 个性化推荐...")
        if recommender is not None:
            papers = recommender.rank_papers(
                papers, top_n=arxiv_config.get('max_results', 20),
                min_score=config.get('recommendation', {}).get('min_score', 0.14),
            )
            logger.info(f"Zotero 推荐入选 {len(papers)} 篇论文")
            if not papers:
                logger.info("本次没有候选达到 Zotero 相关度阈值，保留最近一期")
                return

        # 3. 使用 LLM 总结论文
        logger.info("步骤 3/4: 使用 LLM 总结论文...")
        summarizer = PaperSummarizer(config.get('llm', {}))
        summaries = summarizer.summarize_papers(papers)
        logger.info(f"成功总结 {len(summaries)} 篇论文")

        # 4. 趋势分析
        logger.info("步骤 4/4: 生成趋势分析报告...")
        analyzer = TrendAnalyzer(config)
        analysis = analyzer.analyze_trends(papers, summaries)
        logger.info("趋势分析完成")

        logger.info("=" * 60)
        logger.info("Daily arXiv - 执行完成")
        logger.info(f"论文数量: {len(papers)}")
        logger.info(f"总结数量: {len(summaries)}")
        logger.info("=" * 60)

    except Exception as e:
        logger.error(f"执行过程中出现错误: {e}", exc_info=True)
        raise


def load_recommender(config, logger):
    """Return the Zotero recommender when a usable library is available."""
    zotero_user_id = os.getenv('ZOTERO_USER_ID')
    zotero_api_key = os.getenv('ZOTERO_API_KEY')

    if not zotero_user_id or not zotero_api_key:
        logger.warning("未配置 Zotero API，跳过个性化推荐")
        return None

    try:
        zotero = ZoteroClient(zotero_user_id, zotero_api_key)
        recommender = PersonalizedRecommender(zotero)
        limit = config.get('recommendation', {}).get('max_library_items', 300)
        if recommender.load_user_profile(max_papers=limit):
            return recommender
        logger.warning("加载 Zotero 文献失败，使用常规 arXiv 筛选")
    except Exception as error:
        logger.warning("加载 Zotero 文献失败 (%s)，使用常规 arXiv 筛选", type(error).__name__)
    return None


if __name__ == "__main__":
    main()
