#!/usr/bin/env python3
"""Generate the public daily digest and its date archive."""

from argparse import ArgumentParser
from collections import Counter
from datetime import date
from html import escape, unescape
import json
from math import isfinite
from pathlib import Path
import re
import shutil
from urllib.parse import quote, urlsplit

from src.catalog_entries import (
    READINGS_PATH, RECOMMENDATION_LIMIT, RECOMMENDATIONS_PATH, reader_id, reader_targets, recommended_entries,
)
from src.crawler.card_media import CARD_MEDIA_PATH, card_media_key
from src.daily_reader import daily_reader, daily_reader_id
from src.web.catalog_reader import reader_assets, reader_markup
from src.web.paper_card_visual import card_teaser, card_visual


ARXIV_LABELS = {
    "cs.AI": "人工智能",
    "cs.CL": "自然语言处理",
    "cs.CV": "计算机视觉",
    "cs.IR": "信息检索",
    "cs.LG": "机器学习",
    "cs.MM": "多媒体",
    "cs.RO": "机器人",
    "stat.ML": "统计机器学习",
}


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


def relevance(paper):
    score = paper.get("relevance_score")
    return score if isinstance(score, (int, float)) and isfinite(score) else None


def rank_key(paper):
    score = relevance(paper)
    return score if score is not None else -float("inf")


def paper_markup(paper, summary, index, reader_href, *, cover, material, site_prefix):
    title = escape(paper.get("title") or "未命名论文")
    source_authors = paper.get("authors") or []
    authors = source_authors
    if len(authors) == 1 and "," in paper.get("published", "")[:4]:
        authors = authors[0].split(", ")
    short_authors = ", ".join(authors[:3])
    if len(authors) > 3:
        short_authors += f" 等 {len(authors)} 位作者"
    authors_markup = f'<p class="paper-authors">{escape(short_authors)}</p>' if short_authors else ""
    groups = escape("|".join(dict.fromkeys(paper.get("categories") or [])))
    tags = "".join(f'<span class="paper-tag">{escape(category)}</span>'
                   for category in (paper.get("categories") or [])[:3])
    score = relevance(paper)
    score_markup = (f'<span class="paper-score" title="相关度" aria-label="相关度 {score:.2f}">'
                    f'{icon("graph-up")} {score:.2f}</span>') if score is not None else ""
    return f'''
        <article class="paper-card" id="entry-{index}" data-filter-item data-groups="{groups}">
          <div class="paper-top"><div class="paper-tags">{tags}</div>{score_markup}</div>
          {card_visual(cover, site_prefix=site_prefix)}
          <h3 class="paper-title"><a class="text-button" href="{reader_href}">{title}</a></h3>
          {authors_markup}
          {card_teaser(summary, material)}
          <div class="paper-actions">
            <a class="detail-button" href="{reader_href}">原文与导读 {icon("arrow-right")}</a>
          </div>
        </article>'''


def insights_html(papers, analysis, site_prefix, counts):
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
        return ""

    markup = "".join(sections)
    return f'''
      <aside class="insight-rail" aria-labelledby="insight-heading">
        <div class="section-heading"><h2 id="insight-heading">本期速览</h2></div>
        {markup}
      </aside>'''



def date_selector(all_dates, today, daily_prefix):
    if not all_dates:
        return ""
    options = []
    for item in all_dates:
        day = escape(item["date"])
        selected = " selected" if day == today else ""
        options.append(f'<option value="{daily_prefix}{day}.html"{selected}>{day}</option>')
    return f'''
      <div class="date-control">
        {icon("calendar3")}
        <select class="date-selector" id="digest-date" aria-label="切换日期">{"".join(options)}</select>
      </div>'''


def date_navigation(all_dates, today, daily_prefix):
    dates = [item["date"] for item in all_dates]
    if today not in dates:
        return ""
    index = dates.index(today)
    older = ""
    newer = ""
    if index + 1 < len(dates):
        older = (f'<a class="secondary-action" href="{daily_prefix}{dates[index + 1]}.html">'
                 f'{icon("arrow-left")} 上一期</a>')
    if index > 0:
        newer = (f'<a class="secondary-action" href="{daily_prefix}{dates[index - 1]}.html">'
                 f'下一期 {icon("arrow-right")}</a>')
    return f'<nav class="issue-nav" aria-label="切换日报">{older}{date_selector(all_dates, today, daily_prefix)}{newer}</nav>'


def page_heading(title, description="", trail=""):
    breadcrumb = f'<p class="breadcrumb">{trail}</p>' if trail else ""
    subtitle = f'<p class="page-description">{escape(description)}</p>' if description else ""
    return f'<div class="page-heading">{breadcrumb}<h1>{escape(title)}</h1>{subtitle}</div>'


def page_html(title, site_prefix, main, *, active, latest_day, dialogs="", extra_head=""):
    latest_href = f"daily/{latest_day}.html" if latest_day else "history.html"
    css_version = "guide-5"
    entries = (
        ("guide", "index.html", "论文导览", "journal-text"),
        ("daily", latest_href, "每日论文", "file-text"),
        ("conferences", "conferences.html", "会议指南", "bar-chart"),
        ("reports", "reports.html", "技术报告", "tags"),
        ("history", "history.html", "历史归档", "clock-history"),
    )
    links = []
    for key, href, label, glyph in entries:
        current = ' aria-current="page"' if key == active else ""
        links.append(f'<a class="site-nav-link" href="{site_prefix}{href}"{current}>'
                     f'{icon(glyph)}<span>{label}</span></a>')
    page = f'''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#f1f6f8">
  <title>{escape(title)} · Daily arXiv</title>
  <link rel="stylesheet" href="{site_prefix}assets/digest.css?v={css_version}">
  <script src="{site_prefix}assets/digest.js?v=guide-1" defer></script>
{extra_head}</head>
<body>
  <a class="skip-link" href="#content">跳到内容</a>
  <header class="site-header">
    <div class="page-shell header-inner">
      <a class="site-brand" href="{site_prefix}index.html">
        <span class="brand-mark">{icon("journal-text")}</span>
        <span>Daily <strong>arXiv</strong></span>
      </a>
      <form class="header-search" action="{site_prefix}search.html" role="search">
        {icon("search")}
        <input type="search" name="q" aria-label="搜索往期论文标题" placeholder="搜索往期论文标题" maxlength="160" required>
        <button type="submit">搜索</button>
      </form>
      <a class="header-source" href="https://github.com/tyutcxj/Daily-Paper-Digest">{icon("github")}<span>GitHub</span></a>
    </div>
  </header>
  <div class="page-shell workspace">
    <aside class="site-rail">
      <nav class="site-nav" aria-label="日报导航">{"".join(links)}</nav>
    </aside>
    <main class="workspace-content" id="content">{main}</main>
  </div>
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


def filters_html(counts, total):
    if not counts:
        return ""
    buttons = [f'<button class="filter-chip" type="button" data-filter="" aria-pressed="true">'
               f'全部 <span>{total}</span></button>']
    buttons.extend(
        f'<button class="filter-chip" type="button" data-filter="{escape(group)}" aria-pressed="false">'
        f'{escape(ARXIV_LABELS.get(group, group))} <span>{count}</span></button>'
        for group, count in counts.items()
    )
    return f'<div class="filter-controls" role="group" aria-label="按类别筛选">{"".join(buttons)}</div>'


def daily_reader_href(day, index, *, site_prefix=""):
    return f"{site_prefix}read/{daily_reader_id(day, index)}.html"


def summaries_by_paper(items):
    return {item["paper_id"]: item["summary"] for item in items
            if item.get("paper_id") and isinstance(item.get("summary"), str) and item["summary"].strip()}


def generate_html(papers, summaries, analysis, today=None, all_dates=None, is_daily_page=False, *,
                  covers=None, archived_summaries=None, generated_guides=None):
    day = date.fromisoformat(today) if today else date.today()
    today = day.isoformat()
    all_dates = all_dates or []
    site_prefix = "../" if is_daily_page else ""
    daily_prefix = "" if is_daily_page else "daily/"
    summaries_by_id = summaries_by_paper(summaries or [])
    covers = covers or {}
    archived_summaries = archived_summaries or {}
    generated_guides = generated_guides or {}
    cards = []
    for index, paper in enumerate(sorted(papers, key=rank_key, reverse=True)):
        reader_href = daily_reader_href(today, index, site_prefix=site_prefix)
        paper_id = paper.get("id")
        summary = summaries_by_id.get(paper_id) or archived_summaries.get(paper_id, "")
        reader = daily_reader(paper, summary, today, index)
        source = reader["entry"]["url"]
        material = reader["material"] if summary else generated_guides.get(paper_id, {})
        cards.append(paper_markup(
            paper, summary, index, reader_href, cover=covers.get(card_media_key(source)),
            material=material, site_prefix=site_prefix,
        ))
    paper_cards = "".join(cards) or '<p class="empty-note">本期暂无论文</p>'
    counts = Counter(category for paper in papers
                     for category in dict.fromkeys(paper.get("categories") or []))
    insights = insights_html(papers, analysis or {}, site_prefix, counts)
    ranking_label = ""
    if any(paper.get("relevance_source") == "zotero" for paper in papers):
        ranking_label = "<span>按 Zotero 相关度排序</span>"
    elif any(relevance(paper) is not None for paper in papers):
        ranking_label = "<span>按相关度排序</span>"
    weekday = "一二三四五六日"[day.weekday()]
    trail = f'<a href="{site_prefix}index.html">论文导览</a> <span aria-hidden="true">/</span> 每日论文'
    main = f'''
    {page_heading("每日论文", trail=trail)}
    <div class="issue-toolbar">
      <p class="issue-meta"><time datetime="{today}">{day:%Y-%m-%d}</time><span>星期{weekday}</span>
        <span>{len(papers)} 篇论文</span>{ranking_label}</p>
      {date_navigation(all_dates, today, daily_prefix)}
    </div>
    <div class="digest-layout">
      <section class="paper-section" aria-labelledby="paper-heading" data-filter-panel>
        <div class="section-heading"><h2 id="paper-heading">本期论文</h2></div>
        {filters_html(counts, len(papers))}
        <div class="paper-grid">{paper_cards}</div>
      </section>
      {insights}
    </div>'''
    return page_html(f"{today} 每日论文", site_prefix, main, active="daily",
                     latest_day=all_dates[0]["date"] if all_dates else today)


def conference_card(entry, tone, *, filterable=False):
    field = escape(entry["field"])
    attributes = f' data-filter-item data-groups="{field}"' if filterable else ""
    venue = external_url(entry["url"])
    proceedings = external_url(entry.get("proceedings_url"))
    proceedings_link = (f'<a href="{proceedings}" target="_blank" rel="noopener">'
                        f'论文集 {icon("arrow-up-right")}</a>') if proceedings else ""
    return f'''
      <article class="catalog-card conference-card" data-tone="{tone}"{attributes}>
        <div class="catalog-card-meta"><span class="catalog-badge">{field}</span></div>
        <h3>{escape(entry["name"])}</h3>
        <p class="catalog-name">{escape(entry["full_name"])}</p>
        <p class="catalog-description">{escape(entry["description"])}</p>
        <div class="catalog-links"><a href="{venue}" target="_blank" rel="noopener">官网 {icon("arrow-up-right")}</a>
          {proceedings_link}</div>
      </article>'''


def report_card(entry, *, filterable=False, covers=None, readings=None):
    family = escape(entry["family"])
    attributes = f' data-filter-item data-groups="{family}"' if filterable else ""
    url = f'read/{reader_id(entry)}.html'
    material = (readings or {}).get(reader_id(entry), {}).get("material")
    cover = (covers or {}).get(card_media_key(entry["url"]))
    return f'''
      <article class="catalog-card report-card"{attributes}>
        <div class="catalog-card-meta"><span class="catalog-badge">{family}</span>
          <time datetime="{entry["year"]}">{entry["year"]}</time></div>
        {card_visual(cover, site_prefix="")}
        <h3><a class="text-button" href="{url}">{escape(entry["title"])}</a></h3>
        <p class="catalog-name">{escape(entry["organization"])}</p>
        {card_teaser("", material, fallback=entry["description"])}
        <div class="catalog-links"><a href="{url}">
          站内阅读 {icon("arrow-right")}</a></div>
      </article>'''


def conference_cards(entries, *, filterable=False):
    fields = list(dict.fromkeys(entry["field"] for entry in entries))
    return "".join(conference_card(entry, fields.index(entry["field"]), filterable=filterable)
                   for entry in entries)


def recommendation_date(entry):
    value = entry.get("date") or ""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", value):
        return ""
    try:
        date.fromisoformat((value + "-01-01")[:10])
    except ValueError:
        return ""
    label = escape(entry.get("date_label") or "日期")
    return f'{label} <time datetime="{value}">{value}</time>'


def recommendations_html(feeds, *, conferences, covers=None, readings=None):
    heading = "会议论文推荐" if conferences else "技术报告推荐"
    cards = []
    limit = RECOMMENDATION_LIMIT if conferences else None
    for entry in recommended_entries(feeds, limit=limit):
        url = f'read/{reader_id(entry)}.html'
        material = (readings or {}).get(reader_id(entry), {}).get("material")
        cover = (covers or {}).get(card_media_key(entry["url"]))
        title = escape(entry["title"])
        label = escape(entry.get("label") or "")
        kind = "" if conferences else escape(entry.get("document_type") or "")
        when = recommendation_date(entry)
        metadata = "".join(f"<span>{part}</span>" for part in (label, kind, when) if part)
        cards.append(f'''
        <li class="recommendation-card">
          <div class="recommendation-meta">{metadata}</div>
          {card_visual(cover, site_prefix="")}
          <h3><a href="{url}">{title}</a></h3>
          {card_teaser("", material)}
          <a class="recommendation-link" href="{url}">原文与导读 {icon("arrow-right")}</a>
        </li>''')

    results = (f'<ul class="recommendation-grid">{"".join(cards)}</ul>' if cards else
               '<p class="recommendation-empty">暂无符合研究方向的推荐。</p>')
    return f'''
      <section class="recommendations" aria-labelledby="recommendations-heading">
        <div class="section-heading"><h2 id="recommendations-heading">{heading}</h2></div>
        <p class="recommendation-status">按 Zotero 研究方向筛选，每天检查已接入的来源。</p>
        {results}
      </section>'''


def catalog_html(entries, latest_day, *, conferences, recommendations=None, covers=None, readings=None):
    title = "会议指南" if conferences else "技术报告"
    directory = "会议目录" if conferences else "报告与模型卡目录"
    description = ("按研究方向查阅会议官网和论文集。" if conferences else
                   "按模型系列阅读技术报告与官方模型卡，查看训练方法、评测与能力边界。")
    groups = Counter(entry["field" if conferences else "family"] for entry in entries)
    cards = conference_cards(entries, filterable=True) if conferences else "".join(
        report_card(entry, filterable=True, covers=covers, readings=readings) for entry in entries
    )
    trail = f'<a href="index.html">论文导览</a> <span aria-hidden="true">/</span> {title}'
    main = f'''
      {page_heading(title, description, trail)}
      {recommendations_html(recommendations or {}, conferences=conferences, covers=covers, readings=readings)}
      <section class="guide-section" data-filter-panel aria-labelledby="directory-heading">
        <div class="section-heading"><h2 id="directory-heading">{directory}</h2></div>
        {filters_html(groups, len(entries))}
        <div class="catalog-grid {"conference-grid" if conferences else "report-grid"}">{cards}</div>
      </section>'''
    return page_html(title, "", main, active="conferences" if conferences else "reports", latest_day=latest_day)


def by_first_group(entries, field, limit):
    selected = {}
    for entry in entries:
        selected.setdefault(entry[field], entry)
    return list(selected.values())[:limit]


def site_guide(papers, issue, conferences, reports, *, covers=None, readings=None):
    latest_day = issue["date"]
    picks = []
    for index, paper in enumerate(sorted(papers, key=rank_key, reverse=True)[:3]):
        picks.append(f'<li><a href="{daily_reader_href(latest_day, index)}">{escape(paper["title"])}</a></li>')
    conference_preview = by_first_group(conferences, "field", 4)
    report_preview = by_first_group(sorted(reports, key=lambda item: item["year"], reverse=True), "family", 3)
    conference_markup = conference_cards(conference_preview)
    report_markup = "".join(report_card(entry, covers=covers, readings=readings) for entry in report_preview)
    main = f'''
      {page_heading("论文导览", "浏览 arXiv 研究日报、会议论文集与模型技术报告。")}
      <section class="guide-feature" aria-labelledby="latest-heading">
        <div class="feature-copy">
          <p class="feature-date">{icon("calendar3")} <time datetime="{latest_day}">{latest_day}</time></p>
          <h2 id="latest-heading">最新一期日报</h2>
          <p class="feature-meta">{issue["count"]} 篇论文 · AI 摘要与 PDF</p>
          <div class="feature-actions">
            <a class="primary-action" href="daily/{latest_day}.html">阅读本期 {icon("arrow-right")}</a>
            <a class="secondary-action" href="history.html">往期归档</a>
          </div>
        </div>
        <div class="feature-papers">
          <h3>本期精选</h3><ol>{"".join(picks)}</ol>
        </div>
      </section>
      <section class="guide-section" aria-labelledby="guide-conferences">
        <div class="section-heading"><h2 id="guide-conferences">会议指南</h2>
          <a class="section-link" href="conferences.html">查看全部 {icon("arrow-right")}</a></div>
        <div class="catalog-grid conference-grid">{conference_markup}</div>
      </section>
      <section class="guide-section" aria-labelledby="guide-reports">
        <div class="section-heading"><h2 id="guide-reports">技术报告</h2>
          <a class="section-link" href="reports.html">查看全部 {icon("arrow-right")}</a></div>
        <div class="catalog-grid report-grid">{report_markup}</div>
      </section>'''
    return page_html("论文导览", "", main, active="guide", latest_day=latest_day)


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
    main = page_heading("历史归档", f"共 {len(all_dates)} 期日报，按月份浏览。") + "".join(month_sections)
    return page_html("历史归档", "", main, active="history", latest_day=all_dates[0]["date"] if all_dates else None)


def search_entries(issues):
    entries = {}
    for day, papers in issues:
        for index, paper in enumerate(sorted(papers, key=rank_key, reverse=True)):
            title = " ".join((paper.get("title") or "").split())
            if title:
                entries.setdefault(title.casefold(), {
                    "title": title, "date": day, "categories": paper.get("categories") or [],
                    "href": daily_reader_href(day, index),
                })
    return list(entries.values())


def generate_search_html(latest_day):
    main = f'''
      {page_heading("搜索论文", "按标题关键词搜索已收录的 arXiv 论文。")}
      <p class="search-summary" id="search-summary" role="status"></p>
      <ul class="search-results" id="search-results" data-source="data/paper-search.json"></ul>'''
    return page_html("搜索论文", "", main, active="search", latest_day=latest_day)


def publish_catalogs(docs_dir, conferences, reports, latest_day, *, covers, readings):
    recommendations = (load_json(RECOMMENDATIONS_PATH) or {}) if RECOMMENDATIONS_PATH.is_file() else {}
    docs_dir.mkdir(parents=True, exist_ok=True)
    for name, entries, is_conference in (("conferences", conferences, True), ("reports", reports, False)):
        html = catalog_html(entries, latest_day, conferences=is_conference,
                            recommendations=recommendations.get(name), covers=covers, readings=readings)
        (docs_dir / f"{name}.html").write_text(html, encoding="utf-8", newline="\n")
    publish_readers(docs_dir, latest_day, reader_targets(recommendations, reports), readings)


def publish_readers(docs_dir, latest_day, targets, readings):
    read_dir = docs_dir / "read"
    read_dir.mkdir(parents=True, exist_ok=True)
    for identifier, target in {**readings, **targets}.items():
        if not re.fullmatch(r"article-[0-9a-f]{16}", identifier):
            continue
        filename = read_dir / f"{identifier}.html"
        if identifier not in targets and filename.is_file():
            continue
        entry = target["entry"]
        kind = target["kind"]
        material = {"reading_note": entry.get("reading_note"), **readings.get(identifier, {}).get("material", {})}
        page = page_html(
            entry["title"], "../", reader_markup(entry, material, kind=kind),
            active=kind, latest_day=latest_day, extra_head=reader_assets("../"),
        )
        filename.write_text(page, encoding="utf-8", newline="\n")


def publish_daily_readers(read_dir, day, papers, issue_summaries, archived_summaries, generated_guides):
    for index, paper in enumerate(sorted(papers, key=rank_key, reverse=True)):
        paper_id = paper.get("id")
        summary = issue_summaries.get(paper_id) or archived_summaries.get(paper_id, "")
        reader = daily_reader(paper, summary, day, index)
        entry = reader["entry"]
        material = reader["material"]
        if not summary:
            material.update(generated_guides.get(paper_id, {}))
        page = page_html(
            entry["title"], "../", reader_markup(entry, material, kind="daily"),
            active="daily", latest_day=day, extra_head=reader_assets("../"),
        )
        (read_dir / f"{daily_reader_id(day, index)}.html").write_text(page, encoding="utf-8", newline="\n")


def published_keywords(path):
    if not path.is_file():
        return []
    published = path.read_text(encoding="utf-8")
    group = re.search(r'<div class="keyword-list">(.*?)</div>', published, re.DOTALL)
    if not group:
        return []
    return [{"keyword": unescape(term)} for term in re.findall(r"<span>([^<]*)</span>", group[1])]


def main(*, catalog_only=False):
    papers_dir = Path("data/papers")
    summaries_dir = Path("data/summaries")
    analysis_dir = Path("data/analysis")
    config_dir = Path(__file__).resolve().parent / "config"
    docs_dir = Path("docs")
    daily_dir = docs_dir / "daily"
    read_dir = docs_dir / "read"
    images_dir = docs_dir / "data/analysis"
    conferences = load_json(config_dir / "conference_guide.json") or []
    reports = load_json(config_dir / "model_reports.json") or []
    covers = (load_json(CARD_MEDIA_PATH) or {}) if CARD_MEDIA_PATH.is_file() else {}
    readings = (load_json(READINGS_PATH) or {}) if READINGS_PATH.is_file() else {}
    paper_files = sorted(papers_dir.glob("papers_*.json"), reverse=True)
    if catalog_only:
        docs_dir.mkdir(parents=True, exist_ok=True)
        latest_day = None
        for file in paper_files:
            if papers := load_json(file):
                latest_day = file.stem.removeprefix("papers_")
                latest = {"date": latest_day, "count": len(papers)}
                (docs_dir / "index.html").write_text(
                    site_guide(papers, latest, conferences, reports, covers=covers, readings=readings),
                    encoding="utf-8", newline="\n",
                )
                break
        publish_catalogs(docs_dir, conferences, reports, latest_day, covers=covers, readings=readings)
        print("已更新会议与技术报告页面")
        return

    daily_dir.mkdir(parents=True, exist_ok=True)
    read_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(parents=True, exist_ok=True)

    issues = []
    for file in paper_files:
        papers = load_json(file)
        if papers:
            issues.append((file.stem.removeprefix("papers_"), papers))
    if not issues:
        print("未找到论文数据")
        return

    all_dates = [{"date": day, "count": len(papers)} for day, papers in issues]
    issue_summaries = {}
    archived_summaries = {}
    for day, _ in issues:
        summaries = load_json(summaries_dir / f"summaries_{day}.json") or []
        issue_summaries[day] = summaries
        for paper_id, text in summaries_by_paper(summaries).items():
            archived_summaries.setdefault(paper_id, text)

    guide_path = Path("data/daily_reader_guides.json")
    generated_guides = (load_json(guide_path) or {}) if guide_path.is_file() else {}
    for day, papers in issues:
        date_key = day.replace("-", "")
        summaries = issue_summaries[day]
        daily_path = daily_dir / f"{day}.html"
        analysis = {}
        for candidate in sorted(analysis_dir.glob(f"analysis_{date_key}*.json"), reverse=True):
            analysis = load_json(candidate) or {}
            if analysis:
                break
        analysis["wordcloud_path"] = publish_wordcloud(analysis.get("wordcloud_path"), date_key, images_dir)
        if not analysis.get("keywords"):
            analysis["keywords"] = published_keywords(daily_path)
        daily = generate_html(
            papers, summaries, analysis, today=day, all_dates=all_dates, is_daily_page=True,
            covers=covers, archived_summaries=archived_summaries, generated_guides=generated_guides,
        )
        daily_path.write_text(daily, encoding="utf-8", newline="\n")
        publish_daily_readers(read_dir, day, papers, summaries_by_paper(summaries), archived_summaries, generated_guides)

    latest_day, latest_papers = issues[0]
    pages = {
        "index.html": site_guide(latest_papers, all_dates[0], conferences, reports, covers=covers, readings=readings),
        "history.html": generate_history_html(all_dates),
        "search.html": generate_search_html(latest_day),
    }
    for name, html in pages.items():
        (docs_dir / name).write_text(html, encoding="utf-8", newline="\n")
    index = json.dumps(search_entries(issues), ensure_ascii=False, separators=(",", ":"))
    (docs_dir / "data/paper-search.json").write_text(index + "\n", encoding="utf-8", newline="\n")
    publish_catalogs(docs_dir, conferences, reports, latest_day, covers=covers, readings=readings)
    print(f"生成完成，共 {len(all_dates)} 期日报、{len(conferences)} 个会议和 {len(reports)} 篇技术报告")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-only", action="store_true", help="只更新会议与技术报告页面")
    main(catalog_only=parser.parse_args().catalog_only)
