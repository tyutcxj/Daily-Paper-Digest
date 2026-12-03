"""Render the catalog's in-site article reading view."""

import re
from collections.abc import Mapping
from datetime import date
from html import escape
from urllib.parse import urlsplit


ANALYSIS_FIELDS = (
    ("overview", "速览"),
    ("question", "研究问题"),
    ("methods", "主要方法"),
    ("results", "关键结果"),
    ("contributions", "关键贡献"),
    ("limitations", "适用范围与局限"),
)
BASIS_LABELS = {
    "full_text": "依据原文节选",
    "abstract": "依据公开摘要",
    "official_page": "依据官方页面",
}


def reader_assets(site_prefix):
    prefix = escape(site_prefix)
    return (
        f'  <link rel="stylesheet" href="{prefix}assets/reader.css?v=2">\n'
        f'  <script src="{prefix}assets/reader.js?v=1" defer></script>\n'
    )


def reader_markup(entry, material, *, kind):
    material = material or {}
    daily = kind == "daily"
    backlink, catalog_name = _reader_backlink(entry, kind)
    title = _text(entry.get("title")) or "阅读文章"
    label = _text(entry.get("label"))
    document_type = _text(entry.get("document_type")) or catalog_name
    date = _text(entry.get("date"))
    date_label = _text(entry.get("date_label"))
    date_text = " ".join(part for part in (date_label, date) if part) if date else ""
    metadata = "".join(
        f"<li>{value}</li>" for value in dict.fromkeys((document_type, label, date_text)) if value
    )
    authors = material.get("authors") or entry.get("authors")
    author_names = "、".join(filter(None, map(_text, authors))) if isinstance(authors, (tuple, list)) else ""
    authors_markup = f'<p class="reader-authors">{author_names}</p>' if author_names else ""
    abstract = _text(material.get("abstract"))
    abstract_label = "原文摘要" if material.get("abstract_full") else "摘要摘录"
    source = _external_url(entry.get("url"))
    abstract_source = _external_url(material.get("abstract_url")) or source
    pdf = _external_url(material.get("pdf_url"))
    published_pdf = _external_url(material.get("published_pdf_url"))
    pdf_mode = material.get("pdf_mode")
    source_link = _link(source, "发布页", "box-arrow-up-right") if source else ""
    has_guide = material.get("analysis") or material.get("reading_note") or material.get("legacy_summary")
    guide_label = "摘要" if daily and abstract and not has_guide else "中文导读"
    default_view = "guide" if has_guide or (daily and abstract) else "source"

    return f"""
      <article class="reader-workspace" data-reader data-reader-default="{default_view}">
        <nav class="reader-breadcrumb" aria-label="文章位置">
          <a href="{backlink}"><i class="bi bi-arrow-left" aria-hidden="true"></i> 返回{catalog_name}</a>
        </nav>
        <header class="reader-header">
          <div>
            <ul class="reader-meta" aria-label="文章信息">{metadata}</ul>
            <h1 lang="en">{title}</h1>
            {authors_markup}
          </div>
          {source_link}
        </header>
        <div class="reader-switcher" role="group" aria-label="阅读视图" hidden>
          <button type="button" data-reader-show="source" aria-controls="reader-source" aria-pressed="false">原文</button>
          <button type="button" data-reader-show="guide" aria-controls="reader-guide" aria-pressed="true">{guide_label}</button>
        </div>
        <div class="reader-layout">
          {_source_panel(pdf, source, abstract, pdf_mode=pdf_mode, published_pdf=published_pdf,
                        abstract_label=abstract_label, abstract_source=abstract_source)}
          {_guide_panel(material, daily=daily, guide_label=guide_label)}
        </div>
      </article>"""


def _reader_backlink(entry, kind):
    if kind == "conferences":
        return "../conferences.html#recommendations-heading", "会议论文"
    if kind != "daily":
        return "../reports.html#recommendations-heading", "技术报告"

    issue = entry.get("issue_date")
    if not isinstance(issue, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", issue):
        return "../history.html", "每日论文"
    try:
        issue = date.fromisoformat(issue).isoformat()
    except ValueError:
        return "../history.html", "每日论文"
    anchor = entry.get("paper_anchor")
    fragment = f"#{anchor}" if isinstance(anchor, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", anchor) else ""
    return f"../daily/{issue}.html{fragment}", "每日论文"


def _source_panel(pdf, source, abstract, *, pdf_mode, published_pdf, abstract_label, abstract_source):
    embed_pdf = pdf and pdf_mode in {"frame", "fetch"}
    abstract_markup = ""
    abstract_link = _link(abstract_source, "摘要来源", "box-arrow-up-right") if abstract_source else ""
    if abstract and pdf and embed_pdf:
        abstract_markup = f"""
              <details class="reader-abstract">
                <summary>{abstract_label}</summary><p lang="en">{abstract}</p>{abstract_link}
              </details>"""
    elif abstract:
        abstract_markup = (
            f'<div class="reader-abstract"><h3>{abstract_label}</h3><p lang="en">{abstract}</p>{abstract_link}</div>'
        )
    pdf_label = "预印本 PDF" if published_pdf else "打开 PDF"
    pdf_link = _link(pdf, pdf_label, "box-arrow-up-right") if pdf else ""
    published_link = _link(published_pdf, "会议版 PDF", "box-arrow-up-right") if published_pdf else ""
    if embed_pdf:
        if pdf_mode == "frame":
            frame_url = pdf.split("#", 1)[0] + "#navpanes=0&amp;view=FitH"
            preview = f"""
              <iframe class="reader-pdf" src="{frame_url}" loading="lazy" title="原文 PDF"
                      referrerpolicy="no-referrer"></iframe>"""
        else:
            preview = f"""
              <div class="reader-fetch" data-reader-fetch="{pdf}">
                <p class="reader-fetch-status" role="status" hidden>正在准备 PDF 预览…</p>
                <iframe class="reader-pdf" title="原文 PDF" referrerpolicy="no-referrer" hidden></iframe>
                <noscript><p>开启 JavaScript 可在这里预览，或使用上方的 PDF 链接。</p></noscript>
              </div>"""
        original = f"""
              {abstract_markup}
              {preview}
              """
    else:
        message = "可通过上方的 PDF 链接打开全文。" if pdf else "这篇文章暂未提供可在站内预览的 PDF。"
        source_link = _link(source, "在发布页查看全文", "box-arrow-up-right") if source and not pdf else ""
        original = f"""
              <div class="reader-original-status">
                <p>{message}</p>
                {source_link}
              </div>
              {abstract_markup}"""

    return f"""
          <section class="reader-source" id="reader-source" aria-labelledby="reader-source-title">
            <div class="reader-panel-head">
              <h2 id="reader-source-title"><i class="bi bi-file-text" aria-hidden="true"></i> 原文</h2>
              <div class="reader-source-links">{pdf_link}{published_link}</div>
            </div>
            {original}
          </section>"""


def _guide_panel(material, *, daily, guide_label):
    cards = []
    analysis = material.get("analysis")
    basis_key = material.get("basis") or ("abstract" if daily else None)
    if isinstance(analysis, Mapping):
        basis_key = analysis.get("basis") or basis_key
        for field, label in ANALYSIS_FIELDS:
            content = _section_content(analysis.get(field))
            if content:
                cards.append(f'<section class="reader-guide-card"><h3>{label}</h3>{content}</section>')
    legacy_summary = _text(material.get("legacy_summary")) if daily else ""
    if legacy_summary:
        summary = "<br>".join(legacy_summary.splitlines())
        cards.append(f'<section class="reader-guide-card"><h3>AI 摘要（存档）</h3><p>{summary}</p></section>')
    basis = BASIS_LABELS.get(basis_key, "")
    basis_markup = f'<p class="reader-basis">AI 导读 · {basis}</p>' if cards and basis else ""
    note = _text(material.get("reading_note"))
    if not cards and note:
        cards.append(f'<section class="reader-guide-card"><h3>报告简介</h3><p>{note}</p></section>')
    abstract = _text(material.get("abstract")) if daily else ""
    if not cards and abstract:
        cards.append(f'<section class="reader-guide-card"><h3>原文摘要</h3><p lang="en">{abstract}</p></section>')
    content = "".join(cards) or '<p class="reader-guide-status">中文导读暂不可用。</p>'

    return f"""
          <section class="reader-guide" id="reader-guide" aria-labelledby="reader-guide-title">
            <div class="reader-panel-head">
              <h2 id="reader-guide-title"><i class="bi bi-stars" aria-hidden="true"></i> {guide_label}</h2>
              {basis_markup}
            </div>
            <div class="reader-guide-cards">{content}</div>
          </section>"""


def _section_content(value):
    if isinstance(value, str):
        content = _text(value)
        return f"<p>{content}</p>" if content else ""
    if isinstance(value, (tuple, list)):
        items = "".join(f"<li>{item}</li>" for item in map(_text, value) if item)
        return f"<ul>{items}</ul>" if items else ""
    return ""


def _link(url, label, icon):
    return (
        f'<a class="reader-link" href="{url}" target="_blank" rel="noopener noreferrer">'
        f'{label} <i class="bi bi-{icon}" aria-hidden="true"></i></a>'
    )


def _external_url(value):
    if not isinstance(value, str):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname and url.username is None and url.password is None:
            return escape(value)
    except ValueError:
        pass
    return ""


def _text(value):
    return escape(value.strip()) if isinstance(value, str) else ""
