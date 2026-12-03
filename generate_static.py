#!/usr/bin/env python3
"""Generate the public daily digest and its date archive."""

from collections import Counter
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from html import escape
import json
from math import isfinite
from pathlib import Path
import re
import shutil
from urllib.parse import quote, urlsplit


RSS_HEADER = re.compile(r"\AarXiv:\S+\s+Announce Type:[^\r\n]*\s+Abstract:\s*")


def load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"Error loading {path}: {error}")
        return None


def publish_wordcloud(source, date_key, output_dir):
    """Copy a new wordcloud or reuse the published image for the same day."""
    if source:
        source_path = Path(source.replace("\\", "/"))
        published_path = output_dir / source_path.name
        if source_path.is_file() and source_path.resolve() != published_path.resolve():
            shutil.copyfile(source_path, published_path)
        if published_path.is_file():
            return published_path.name

    published_images = output_dir.glob(f"wordcloud_{date_key}_*.png")
    latest_image = max((path for path in published_images if path.is_file()), default=None)
    return latest_image.name if latest_image else None


def icon(name):
    return f'<i class="bi bi-{name}" aria-hidden="true"></i>'


def external_url(value):
    try:
        url = urlsplit(value or "")
    except ValueError:
        return ""
    return escape(value) if url.scheme in {"https", "http"} and url.netloc else ""


def publication_date(value):
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except ValueError:
        try:
            return parsedate_to_datetime(value).date().isoformat()
        except (TypeError, ValueError):
            return ""


def relevance(paper):
    score = paper.get("relevance_score")
    return score if isinstance(score, (int, float)) and isfinite(score) else None


def paper_markup(paper, summary, index):
    title = escape(paper.get("title") or "未命名论文")
    source_authors = paper.get("authors") or []
    authors = source_authors
    if len(authors) == 1 and "," in paper.get("published", "")[:4]:
        authors = authors[0].split(", ")
    short_authors = ", ".join(authors[:3])
    if len(authors) > 3:
        short_authors += f" 等 {len(authors)} 位作者"
    authors_markup = f'<p class="paper-authors">{escape(short_authors)}</p>' if short_authors else ""
    published = publication_date(paper.get("published"))
    abstract = RSS_HEADER.sub("", paper.get("abstract") or "").strip()
    excerpt = summary.strip() if summary else " ".join(abstract.split())
    summary_label = "AI 摘要" if summary else "原文摘要"
    summary_panel = ""
    if excerpt:
        summary_panel = f'''
          <div class="paper-summary">
            <p class="summary-label">{icon("stars" if summary else "file-text")} {summary_label}</p>
            <p class="summary-text">{escape(excerpt)}</p>
          </div>'''

    identifier = f"paper-{index}"
    tags = "".join(f'<span class="paper-tag">{escape(category)}</span>'
                   for category in (paper.get("categories") or [])[:3])
    score = relevance(paper)
    score_markup = (f'<span class="paper-score" title="相关度" aria-label="相关度 {score:.2f}">'
                    f'{icon("graph-up")} {score:.2f}</span>') if score is not None else ""
    pdf = external_url(paper.get("pdf_url"))
    arxiv = external_url(paper.get("id"))
    pdf_link = (f'<a class="pdf-link" href="{pdf}" target="_blank" rel="noopener">'
                f'{icon("file-earmark-pdf")} PDF</a>') if pdf else ""
    arxiv_link = (f'<a class="detail-button" href="{arxiv}" target="_blank" rel="noopener">'
                  f'arXiv {icon("box-arrow-up-right")}</a>') if arxiv else ""
    card = f'''
        <article class="paper-card">
          <div class="paper-top"><div class="paper-tags">{tags}</div>{score_markup}</div>
          <h3 class="paper-title"><button class="text-button" type="button" data-dialog="{identifier}">{title}</button></h3>
          {authors_markup}
          {summary_panel}
          <div class="paper-actions">
            <button class="detail-button" type="button" data-dialog="{identifier}">查看详情 {icon("arrow-right")}</button>
            {pdf_link}
          </div>
        </article>'''

    metadata = escape(", ".join(source_authors))
    if published:
        metadata += f' <span><time datetime="{published}">{published}</time></span>'
    abstract_markup = (f'<section class="dialog-content"><h3>原文摘要</h3><p>{escape(abstract)}</p></section>'
                       if abstract else "")
    summary_markup = (f'<section class="dialog-summary"><h3>{icon("stars")} AI 摘要</h3>'
                      f'<p>{escape(summary)}</p></section>') if summary else ""
    dialog = f'''
      <dialog class="paper-dialog" id="{identifier}" aria-labelledby="{identifier}-title">
        <div class="dialog-header">
          <h2 id="{identifier}-title">{title}</h2>
          <form method="dialog"><button class="dialog-close" aria-label="关闭详情">{icon("x-lg")}</button></form>
        </div>
        <div class="dialog-body">
          <p class="dialog-meta">{metadata}</p>
          {summary_markup}
          {abstract_markup}
        </div>
        <div class="dialog-footer">{arxiv_link}{pdf_link}</div>
      </dialog>'''
    return card, dialog


def insights_html(papers, analysis, site_prefix):
    counts = Counter(category for paper in papers
                     for category in dict.fromkeys(paper.get("categories") or []))
    sections = []
    if analysis.get("wordcloud_path"):
        filename = analysis["wordcloud_path"].replace("\\", "/").rsplit("/", 1)[-1]
        url = f"{site_prefix}data/analysis/{quote(filename)}"
        sections.append(f'''
          <section class="insight-card wordcloud-card">
            <div class="insight-title">{icon("cloud")}<h3>词云</h3></div>
            <a class="cloud-link" href="{url}" target="_blank" rel="noopener" aria-label="查看本期词云大图">
              <img src="{url}" alt="本期论文关键词词云" loading="lazy">
            </a>
          </section>''')

    if counts:
        bars = "".join(
            f'<li><div class="category-label"><span>{escape(category)}</span><strong>{count}</strong></div>'
            f'<div class="category-track" aria-hidden="true">'
            f'<div class="category-fill" style="--bar-width:{count / len(papers):.1%}"></div></div></li>'
            for category, count in counts.most_common(10)
        )
        sections.append(f'''
          <section class="insight-card">
            <div class="insight-title">{icon("bar-chart")}<h3>研究方向</h3></div>
            <ul class="category-bars">{bars}</ul>
          </section>''')

    keywords = "".join(f'<span>{escape(term["keyword"])}</span>'
                       for term in (analysis.get("keywords") or [])[:15] if term.get("keyword"))
    if keywords:
        sections.append(f'''
          <section class="insight-card">
            <div class="insight-title">{icon("tags")}<h3>热门关键词</h3></div>
            <div class="keyword-list">{keywords}</div>
          </section>''')
    if not sections:
        return "", len(counts)

    markup = "".join(sections)
    return f'''
      <aside class="insight-rail" aria-labelledby="insight-heading">
        <div class="section-heading"><h2 id="insight-heading">本期速览</h2></div>
        {markup}
      </aside>''', len(counts)


def date_selector(all_dates, today, daily_prefix):
    if not all_dates:
        return ""
    options = []
    for item in all_dates:
        day = escape(item["date"])
        selected = " selected" if day == today else ""
        options.append(f'<option value="{daily_prefix}{day}.html"{selected}>{day}</option>')
    option_markup = "".join(options)
    return f'''
      <div class="date-control">
        {icon("calendar3")}
        <select class="date-selector" id="digest-date" aria-label="切换日期">{option_markup}</select>
      </div>'''


def page_html(title, site_prefix, main, date_control="", dialogs=""):
    page = f'''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#f7f5ef">
  <title>{title} · Daily arXiv</title>
  <link rel="stylesheet" href="{site_prefix}assets/digest.css">
  <script src="{site_prefix}assets/digest.js" defer></script>
</head>
<body>
  <a class="skip-link" href="#content">跳到内容</a>
  <header class="site-header" id="top">
    <div class="page-shell header-inner">
      <a class="site-brand" href="{site_prefix}index.html">
        <span class="brand-mark">{icon("journal-text")}</span>
        <span>Daily <strong>arXiv</strong></span>
      </a>
      <nav class="header-nav" aria-label="日报导航">
        <a class="archive-link" href="{site_prefix}history.html">{icon("clock-history")} <span>历史归档</span></a>
        {date_control}
      </nav>
    </div>
  </header>
  <main class="page-shell" id="content">
    {main}
  </main>
  {dialogs}
  <footer class="site-footer">
    <div class="page-shell footer-inner">
      <span>Daily arXiv <span aria-hidden="true">·</span> 论文来源 <a href="https://arxiv.org/">arXiv</a></span>
      <a href="https://github.com/tyutcxj/Daily-Paper-Digest">{icon("github")} GitHub</a>
    </div>
  </footer>
</body>
</html>'''
    return "\n".join(line.rstrip(" \t\r") for line in page.split("\n")) + "\n"


def generate_html(papers, summaries, analysis, today=None, all_dates=None, is_daily_page=False):
    day = date.fromisoformat(today) if today else date.today()
    today = day.isoformat()
    site_prefix = "../" if is_daily_page else ""
    daily_prefix = "" if is_daily_page else "daily/"
    summaries_by_id = {item["paper_id"]: item.get("summary") or ""
                       for item in (summaries or []) if item.get("paper_id")}
    ranked = sorted(papers, key=lambda paper: relevance(paper) if relevance(paper) is not None else -float("inf"),
                    reverse=True)
    cards = []
    dialogs = []
    for index, paper in enumerate(ranked):
        card, dialog = paper_markup(paper, summaries_by_id.get(paper.get("id"), ""), index)
        cards.append(card)
        dialogs.append(dialog)
    paper_cards = "".join(cards) or '<p class="empty-note">本期暂无论文</p>'
    insights, category_count = insights_html(papers, analysis or {}, site_prefix)
    ranking_label = ""
    if any(paper.get("relevance_source") == "zotero" for paper in papers):
        ranking_label = "<span>按 Zotero 相关度</span>"
    elif any(relevance(paper) is not None for paper in papers):
        ranking_label = "<span>按相关度降序</span>"
    directions = f'<span><strong>{category_count}</strong> 个研究方向</span>' if category_count else ""
    weekday = "一二三四五六日"[day.weekday()]
    main = f'''
    <section class="hero" aria-labelledby="issue-heading">
      <div class="hero-copy">
        <p class="hero-date"><time datetime="{today}">{day:%Y.%m.%d}</time> <span>星期{weekday}</span></p>
        <h1 id="issue-heading">每日论文<span>精选</span></h1>
        <p class="hero-description">从 arXiv 追踪与你研究方向相关的论文。</p>
        <div class="hero-stats"><span><strong>{len(papers)}</strong> 篇论文</span>{directions}</div>
      </div>
      <div class="hero-media"><img src="{site_prefix}assets/digest-cover.webp" alt="" fetchpriority="high"></div>
    </section>
    <div class="digest-layout">
      <section class="paper-section" aria-labelledby="paper-heading">
        <div class="section-heading"><h2 id="paper-heading">本期论文</h2>{ranking_label}</div>
        <div class="paper-grid">{paper_cards}</div>
      </section>
      {insights}
    </div>'''
    return page_html(f"{today} 每日论文", site_prefix, main,
                     date_selector(all_dates, today, daily_prefix), "".join(dialogs))


def generate_history_html(all_dates):
    months = {}
    for item in all_dates:
        day = date.fromisoformat(item["date"])
        months.setdefault(day.strftime("%Y 年 %m 月"), []).append(item)

    month_sections = []
    for month, items in months.items():
        cards = "".join(
            f'<a class="archive-card" href="daily/{item["date"]}.html">'
            f'<time datetime="{item["date"]}">{item["date"]}</time>'
            f'<span>{item["count"]} 篇论文</span>{icon("arrow-up-right")}</a>'
            for item in items
        )
        month_sections.append(f'<section class="archive-month"><h2>{month}</h2>'
                              f'<div class="archive-grid">{cards}</div></section>')
    archive = "".join(month_sections)
    main = f'''
      <section class="archive-head">
        <h1>历史归档</h1>
        <p>共 {len(all_dates)} 期论文日报</p>
      </section>
      {archive}'''
    return page_html("历史归档", "", main)


def main():
    papers_dir = Path("data/papers")
    summaries_dir = Path("data/summaries")
    analysis_dir = Path("data/analysis")
    docs_dir = Path("docs")
    daily_dir = docs_dir / "daily"
    images_dir = docs_dir / "data/analysis"
    daily_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(parents=True, exist_ok=True)

    issues = []
    for file in sorted(papers_dir.glob("papers_*.json"), reverse=True):
        papers = load_json(file)
        if papers:
            issues.append((file.stem.removeprefix("papers_"), papers))
    if not issues:
        print("未找到论文数据")
        return

    all_dates = [{"date": day, "count": len(papers)} for day, papers in issues]
    for index, (day, papers) in enumerate(issues):
        date_key = day.replace("-", "")
        summaries = load_json(summaries_dir / f"summaries_{day}.json") or []
        analysis = {}
        for candidate in sorted(analysis_dir.glob(f"analysis_{date_key}*.json"), reverse=True):
            analysis = load_json(candidate) or {}
            if analysis:
                break
        analysis["wordcloud_path"] = publish_wordcloud(analysis.get("wordcloud_path"), date_key, images_dir)
        daily = generate_html(papers, summaries, analysis, today=day, all_dates=all_dates, is_daily_page=True)
        (daily_dir / f"{day}.html").write_text(daily, encoding="utf-8", newline="\n")
        if index == 0:
            latest = generate_html(papers, summaries, analysis, today=day, all_dates=all_dates)
            (docs_dir / "index.html").write_text(latest, encoding="utf-8", newline="\n")

    (docs_dir / "history.html").write_text(generate_history_html(all_dates), encoding="utf-8", newline="\n")
    print(f"生成完成，共 {len(all_dates)} 期日报")


if __name__ == "__main__":
    main()
