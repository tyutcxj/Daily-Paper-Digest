"""Render locally published paper figures and short evidence-backed card notes."""

import re
from collections.abc import Mapping
from html import escape
from urllib.parse import urlsplit

from src.catalog_entries import public_https
from src.daily_reader import _summary_sections


IMAGE_PATH = re.compile(r"assets/paper-covers/[a-zA-Z0-9_-]+\.webp")
FIGURE_NUMBER = re.compile(r"(Figure|Fig\.?|Table|图|表)\s*(\d+[A-Za-z]?)\.?", re.I)
CJK = re.compile(r"[\u3400-\u9fff]")
SENTENCE = re.compile(r"[^。！？!?]+[。！？!?]*")
GUIDE_FIELDS = ("overview", "contributions", "results", "methods", "question")
IDEAL_TEASER_LENGTH = 110
MAX_TEASER_LENGTH = 180


def card_visual(cover, *, site_prefix):
    """Show a cache-backed original figure only when its provenance is present."""
    if not isinstance(cover, Mapping):
        return ""
    image = cover.get("image")
    source = cover.get("source_url")
    license_url = cover.get("license_url")
    if not isinstance(image, str) or not IMAGE_PATH.fullmatch(image):
        return ""
    if not public_https(source) or not public_https(license_url):
        return ""
    license_label = _license_label(license_url)
    if not license_label:
        return ""

    figure = _figure_label(cover.get("figure"))
    page = cover.get("page")
    position = f"{figure} · 第 {page} 页" if type(page) is int and page > 0 else figure
    caption = cover.get("caption")
    alt = " ".join(caption.split())[:180] if isinstance(caption, str) and caption.strip() else position
    attribution = cover.get("attribution")
    byline = ""
    if isinstance(attribution, str) and attribution.strip():
        byline = f'<span class="card-figure-author">{escape(attribution.strip())}</span>'
    return (
        '<figure class="card-figure">'
        f'<img src="{escape(site_prefix + image)}" alt="{escape(alt)}" loading="lazy" decoding="async">'
        '<figcaption>'
        f'<span class="card-figure-position">{escape(position)}（裁剪）</span>{byline}'
        '<span class="card-figure-credits">'
        f'<a href="{escape(source)}" target="_blank" rel="noopener noreferrer">原图来源</a>'
        f'<a href="{escape(license_url)}" target="_blank" rel="license noopener noreferrer">{escape(license_label)}</a>'
        '</span></figcaption></figure>'
    )


def _license_label(url):
    parsed = urlsplit(url)
    if parsed.hostname not in {"creativecommons.org", "www.creativecommons.org"}:
        return ""
    path = parsed.path.strip("/").split("/")
    if len(path) < 3:
        return ""
    family, license_id, version = path[:3]
    if not re.fullmatch(r"\d+\.\d+", version):
        return ""
    if (family, license_id) == ("publicdomain", "zero"):
        return f"CC0 {version}"
    if family == "licenses" and license_id in {"by", "by-sa", "by-nc", "by-nc-sa"}:
        return f"CC {license_id.upper()} {version}"
    return ""


def _figure_label(value):
    match = FIGURE_NUMBER.fullmatch(value.strip()) if isinstance(value, str) else None
    if not match:
        return "论文原图"
    label = "表" if match[1].casefold() in {"table", "表"} else "图"
    return f"{label} {match[2]}"


def card_teaser(summary, material=None, *, fallback=""):
    """Choose a single complete Chinese sentence from saved article commentary."""
    material = material if isinstance(material, Mapping) else {}
    top = material.get("analysis")
    archived = _summary_sections(summary) if isinstance(summary, str) else summary
    notes = []
    for fields in (top, archived):
        if not isinstance(fields, Mapping):
            continue
        for key in GUIDE_FIELDS:
            value = fields.get(key)
            notes.extend(value if isinstance(value, (list, tuple)) else [value])
    if not archived:
        notes.append(summary)
    notes.extend([material.get("legacy_summary"), material.get("reading_note"), fallback])
    candidates = list(_sentences(notes))
    teaser = next((text for text in candidates if len(text) <= IDEAL_TEASER_LENGTH), "")
    if not teaser:
        teaser = next((text for text in candidates if len(text) <= MAX_TEASER_LENGTH), "")
    if not teaser:
        return ""
    return (
        '<p class="card-reading-note"><strong>中文导读</strong> '
        f'<span>{escape(teaser)}</span></p>'
    )


def _sentences(notes):
    for note in notes:
        if not isinstance(note, str):
            continue
        text = " ".join(note.split()).strip(" -*#")
        for match in SENTENCE.finditer(text):
            sentence = match[0].strip()
            if len(sentence) < 12 or not CJK.search(sentence) or sentence.endswith(("…", "...")):
                continue
            if sentence[-1] not in "。！？!?":
                question = sentence.startswith(("如何", "是否", "为什么", "能否")) or sentence.endswith("吗")
                sentence += "？" if question else "。"
            yield sentence
