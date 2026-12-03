"""Select one figure or results table using its printed PDF caption."""

from dataclasses import dataclass
from io import BytesIO
import re

import fitz
from PIL import Image


MAX_PAGES = 12
MAX_EDGE = 900
CAPTION = re.compile(r"^(Fig(?:ure)?\.?|Table)\s+(\d{1,3}(?:\.\d{1,3})?[a-z]?)\s*(?:[:.|–—]|$)", re.I)
METHOD = re.compile(
    r"\b(architecture|diagram|framework|method overview|pipeline|schematic|workflow|learning approach"
    r"|overview of (?:our|the proposed)|our [\w-]+(?: \w+){0,3} approach)\b", re.I,
)
RESULT = re.compile(r"\b(ablation|accuracy|calibration|comparison|effect|evaluation|performance|quality|results?)\b", re.I)
NUMBER = re.compile(r"[+−–-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[%*↑↓])?")


@dataclass
class Caption:
    box: fitz.Rect
    figure: str
    number: int
    table: bool
    text: str

    @property
    def label(self):
        if self.table:
            return "结果表"
        if METHOD.search(self.text):
            return "方法图"
        return "结果图" if RESULT.search(self.text) else "论文原图"


def extract_card_figure(pdf_bytes):
    """Return a bounded original-figure WebP plus source-page metadata, if found."""
    try:
        with fitz.open(stream=pdf_bytes, filetype="pdf") as document:
            if document.needs_pass:
                return None
            best = None
            for index in range(min(len(document), MAX_PAGES)):
                page = document[index]
                if page.rotation:
                    continue
                for caption, crop, strength in _page_candidates(page):
                    interest = {"方法图": 3, "结果图": 2, "论文原图": 1, "结果表": 0}[caption.label]
                    score = (interest, strength, -min(10, caption.number), -index)
                    if best is None or score > best[0]:
                        best = score, index, caption, crop
            if best is None:
                return None
            _, index, caption, crop = best
            scale = min(2, MAX_EDGE / max(crop.width, crop.height))
            pixmap = document[index].get_pixmap(matrix=fitz.Matrix(scale, scale), clip=crop, annots=False)
            image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
            image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
            if not _visible_ink(image):
                return None
            output = BytesIO()
            image.save(output, format="WEBP", quality=83, method=4)
            return output.getvalue(), {
                "page": index + 1, "figure": caption.figure, "label": caption.label, "caption": caption.text,
            }
    except (ValueError, RuntimeError, OverflowError):
        return None


def _visible_ink(image):
    histogram = image.convert("L").histogram()
    return sum(histogram[:242]) >= image.width * image.height * 0.008


def _page_candidates(page):
    blocks = []
    captions = []
    snippets = []
    layout = page.get_text("dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)
    for block in layout["blocks"]:
        lines = [(fitz.Rect(line["bbox"]), "".join(span["text"] for span in line["spans"]).strip())
                 for line in block.get("lines", [])]
        lines = [(box, text) for box, text in lines if text]
        match = next(((index, result) for index, (_, text) in enumerate(lines)
                      if (result := CAPTION.match(text))), None)
        if match:
            index, label = match
            caption_lines = lines[index:index + 5]
            caption_box = _union(box for box, _ in caption_lines)
            display = "Table" if label[1].casefold() == "table" else "Figure"
            captions.append(Caption(caption_box, f"{display} {label[2]}", int(re.match(r"\d+", label[2])[0]),
                                    display == "Table", " ".join(text for _, text in caption_lines)))
            lines = lines[:index]
        if lines:
            snippets.extend(lines)
            prose_lengths = [len(re.findall(r"\b[A-Za-z]{2,}\b", text)) for box, text in lines if box.width >= 110]
            if sum(count >= 7 for count in prose_lengths) >= 2 or max(prose_lengths, default=0) >= 15:
                blocks.append(_union(box for box, _ in lines))
    if not captions:
        return

    objects = _graphic_objects(page)
    words = page.get_text("words") if any(item.table for item in captions) else []
    for caption in captions:
        fences = blocks + [item.box for item in captions if item is not caption]
        for above in (not caption.table, caption.table):
            lane = _figure_lane(page.rect, caption.box, objects)
            window = _candidate_window(lane, caption.box, fences, above)
            if window.height < 35:
                continue
            if caption.table:
                crop = _table_crop(words, window, above)
            else:
                crop = _graphics_crop(objects, snippets, window, above)
            if crop is not None:
                clip, strength = crop
                yield caption, clip, strength + int(above != caption.table)


def _graphic_objects(page):
    objects = []
    for image in page.get_image_info():
        box = fitz.Rect(image["bbox"])
        if box.width >= 20 and box.height >= 18 and box.get_area() < page.rect.get_area() * 0.68:
            objects.append((box, 5))
    for path in page.get_cdrawings():
        box = fitz.Rect(path["rect"])
        if max(box.width, box.height) < 4 or box.get_area() > page.rect.get_area() * 0.68:
            continue
        if not path.get("color") and path.get("fill") == (1.0, 1.0, 1.0):
            continue
        # A vector path can be a single horizontal or vertical line.
        box += (-0.6, -0.6, 0.6, 0.6)
        objects.append((box, min(4, len(path["items"]))))
    return objects


def _figure_lane(page_rect, caption, objects):
    middle = (page_rect.x0 + page_rect.x1) / 2
    left, right = page_rect.x0 + 20, page_rect.x1 - 20
    if caption.x0 >= middle - 16:
        left = middle - 16
    elif caption.x1 <= middle + 8:
        crosses = any(box.x0 < middle - 65 and box.x1 > middle + 55 and
                      min(abs(box.y1 - caption.y0), abs(box.y0 - caption.y1)) < 64
                      for box, _ in objects)
        if not crosses:
            right = middle + 12
    return fitz.Rect(left, page_rect.y0 + 24, right, page_rect.y1 - 26)


def _candidate_window(lane, caption, fences, above):
    nearest = caption.y0 if above else caption.y1
    top = max(lane.y0, nearest - 320) if above else nearest + 1
    bottom = nearest - 1 if above else min(lane.y1, nearest + 320)
    for fence in fences:
        overlap = max(0, min(lane.x1, fence.x1) - max(lane.x0, fence.x0))
        if overlap < min(fence.width, lane.width) * 0.5:
            continue
        if above and top < fence.y1 <= nearest:
            top = fence.y1 + 1
        elif not above and nearest <= fence.y0 < bottom:
            bottom = fence.y0 - 1
    return fitz.Rect(lane.x0, top, lane.x1, bottom)


def _graphics_crop(objects, snippets, window, above):
    neighbors = [(box & window, weight) for box, weight in objects
                 if (box & window).get_area() >= box.get_area() * 0.85]
    groups = _row_groups(neighbors, 26)
    for group in reversed(groups) if above else groups:
        crop = _union(box for box, _ in group)
        strength = sum(weight for _, weight in group)
        if strength < 5 or crop.width < 95 or crop.height < 44 or _caption_gap(crop, window, above) > 88:
            continue
        limits = crop + (-48, -52, 48, 70)
        for _ in range(2):
            nearby = crop + (-28, -22, 28, 31)
            for box, text in snippets:
                if (window.contains(box) and limits.contains(box) and box.intersects(nearby)
                        and len(text.split()) <= 12):
                    crop |= box
        return ((crop + (-4, -4, 4, 4)) & window, min(8, strength))
    return None


def _table_crop(words, window, above):
    rows = []
    for word in sorted(words, key=lambda item: (item[1] + item[3]) / 2):
        box = fitz.Rect(word[:4])
        if not window.contains(box):
            continue
        center = (box.y0 + box.y1) / 2
        if not rows or abs(center - rows[-1][0]) > 3:
            rows.append((center, []))
        rows[-1][1].append((box, word[4]))
    numeric_rows = []
    for _, cells in rows:
        hits = sum(bool(NUMBER.fullmatch(text)) for _, text in cells)
        if hits >= 3 and hits >= len(cells) * 0.25:
            numeric_rows.append((_union(box for box, _ in cells), hits))
    groups = _row_groups(numeric_rows, 23)
    for group in reversed(groups) if above else groups:
        crop = _union(box for box, _ in group)
        if len(group) < 3 or crop.width < 110 or _caption_gap(crop, window, above) > 62:
            continue
        for center, cells in reversed(rows):
            if crop.y0 - 13 <= center < crop.y0 and len(cells) >= 2:
                crop |= _union(box for box, _ in cells)
        return ((crop + (-5, -5, 5, 5)) & window, min(8, len(group)))
    return None


def _row_groups(items, tolerance):
    groups = []
    bottom = float("-inf")
    for box, weight in sorted(items, key=lambda pair: pair[0].y0):
        if box.y0 - bottom > tolerance:
            groups.append([])
            bottom = float("-inf")
        groups[-1].append((box, weight))
        bottom = max(bottom, box.y1)
    return groups


def _caption_gap(box, window, above):
    return window.y1 - box.y1 if above else box.y0 - window.y0


def _union(boxes):
    joined = fitz.Rect()
    for box in boxes:
        joined |= box
    return joined
