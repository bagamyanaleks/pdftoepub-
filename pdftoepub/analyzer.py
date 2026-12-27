"""
Intelligent PDF Analyzer and OCR Decider.
Inspects each page in a single pass for selectable text, geometric paragraph breaks,
font sizes, full-page scan coverage, and embedded OCR corruption to decide OCR necessity accurately.
"""

import re
import statistics
from enum import Enum
from typing import List, Tuple, Optional
from dataclasses import dataclass, field


class PageType(Enum):
    DIGITAL_TEXT = "digital_text"              # Clean native text layer exists
    SCANNED_OCR_REQUIRED = "scanned_ocr"       # Pure image or scanned page (< 50 chars)
    CORRUPTED_OCR_REQUIRED = "corrupted_ocr"   # Text exists but has font/encoding or dirty embedded OCR errors
    BLANK = "blank"                            # Blank page


@dataclass
class PageAnalysis:
    page_number: int
    page_type: PageType
    char_count: int
    turkish_char_count: int
    image_count: int
    raw_text: str
    has_large_heading: bool
    largest_font_size: float
    body_font_size: float = 11.0
    has_full_page_image: bool = False
    corruption_score: float = 0.0
    top_margin_lines: List[str] = field(default_factory=list)
    bottom_margin_lines: List[str] = field(default_factory=list)
    heading_candidates: List[str] = field(default_factory=list)


@dataclass
class DocumentAnalysis:
    total_pages: int
    digital_page_count: int
    ocr_required_page_count: int
    blank_page_count: int
    pages: List[PageAnalysis]
    needs_ocr: bool
    title: Optional[str] = None
    author: Optional[str] = None
    is_scanned_book: bool = False


# Pre-compiled patterns for fast, accurate corruption detection
_TURKISH_CHAR_RE = re.compile(r"[çğıöşüÇĞİÖŞÜâîûÂÎÛ]")
_UNPRINTABLE_RE = re.compile(r"[\ufffd\x00-\x08\x0b\x0c\x0e-\x1f\u0900-\u0DFF\u1200-\u137F\u0A00-\u0A7F]")

# Genuine OCR corruption patterns (carefully excluding Turkish apostrophes like Kat'in, Sykes'ı, and valid English words)
_INTERNAL_UPPER_RE = re.compile(r"\b(?!iPhone|iPad|iOS|Mc[A-Z]|Mac[A-Z]|La[A-Z]|De[A-Z]|Le[A-Z])[a-zçğıöşüâîû]{2,}[A-ZÇĞİÖŞÜ][a-zçğıöşüâîû]{1,}\b")
_DIGIT_IN_WORD_RE = re.compile(r"\b(?:[a-zçğıöşüâîû]{2,}[0-9][a-zçğıöşüâîû]+|[a-zçğıöşüâîû]+[0-9][a-zçğıöşüâîû]{2,})\b")
_DIRTY_OCR_II_RE = re.compile(r"\b[a-zA-ZçğıöşüÇĞİÖŞÜâîûÂÎÛ]*ıı[a-zA-ZçğıöşüÇĞİÖŞÜâîûÂÎÛ]*\b")
_SYMBOL_IN_WORD_RE = re.compile(r"[a-zA-ZçğıöşüÇĞİÖŞÜ]{2,}[%\^\~\*<>\|\\@][a-zA-ZçğıöşüÇĞİÖŞÜ]{1,}|[a-zA-ZçğıöşüÇĞİÖŞÜ]{2,}[%\^\~\*<>]\b")
_DOT_IN_WORD_RE = re.compile(r"(?<!www)(?<!\bhttp)(?<=[a-zçğıöşü]{2})\.(?=[a-zçğıöşü]{2,}\b)(?!com\b|org\b|net\b|edu\b|gov\b|tr\b)")
_CLASSIC_BAD_TR_OCR_RE = re.compile(
    r"\b(?:Aynca|aynca|Kskiden|kskiden|b1r|1le|1çin|1çinde|cilderin|biııa|daıı|deıı|veni)\b"
)

_COMMON_SHORT_WORDS = {
    've', 'de', 'da', 'bu', 'şu', 'o', 'en', 'ne', 'ki', 'mi', 'mu', 'mü', 'mı',
    'ya', 'ile', 'bir', 'için', 'her', 'ama', 'ise', 'hem', 'pek', 'çok'
}


def _reconstruct_text_from_dict(page_dict: dict, page_rect) -> Tuple[str, float, float, bool, List[str], List[str], List[str]]:
    """
    Single-pass geometric extraction from PyMuPDF's page.get_text("dict").
    Returns:
      (text_with_paragraph_breaks, body_font_size, largest_font_size, has_large_heading,
       top_margin_lines, bottom_margin_lines, heading_candidates)
    """
    page_h = float(page_rect.height) if page_rect and page_rect.height else 800.0
    page_w = float(page_rect.width) if page_rect and page_rect.width else 600.0

    raw_lines = []  # list of (y0, x0, y1, x1, max_size, text)
    font_sizes: List[float] = []

    for block in page_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            if not spans:
                continue

            # Reconstruct line text while gluing single-letter tracked kerning fragments
            tokens = []
            line_max_size = 0.0
            for span in spans:
                stxt = span.get("text", "")
                if not stxt:
                    continue
                size = float(span.get("size", 0.0))
                if size > 0 and len(stxt.strip()) > 0:
                    font_sizes.append(size)
                    if size > line_max_size:
                        line_max_size = size
                sbbox = span.get("bbox", line.get("bbox", (0, 0, 0, 0)))
                tokens.append((sbbox[0], sbbox[2], stxt))

            if not tokens:
                continue

            # Join spans in horizontal reading order
            tokens.sort(key=lambda t: t[0])
            parts = [tokens[0][2]]
            for idx in range(len(tokens) - 1):
                _, curr_x1, curr_t = tokens[idx]
                next_x0, _, next_t = tokens[idx + 1]
                gap = next_x0 - curr_x1
                if gap > 2.2 and not curr_t.endswith(" ") and not next_t.startswith(" "):
                    parts.append(" ")
                parts.append(next_t)

            line_text = "".join(parts).strip()
            if not line_text:
                continue

            bbox = line.get("bbox", (0, 0, 0, 0))
            raw_lines.append((float(bbox[1]), float(bbox[0]), float(bbox[3]), float(bbox[2]), line_max_size, line_text))

    if not raw_lines:
        return "", 11.0, 0.0, False, [], [], []

    # Sort top-to-bottom, left-to-right, and merge spans sitting on the same visual baseline
    raw_lines.sort(key=lambda r: (r[0], r[1]))
    merged_lines = []
    for item in raw_lines:
        if merged_lines and abs(item[0] - merged_lines[-1][0]) <= 3.0:
            prev = merged_lines[-1]
            gap = item[1] - prev[3]
            sep = " " if gap > 2.0 else ""
            merged_lines[-1] = (
                min(prev[0], item[0]),
                min(prev[1], item[1]),
                max(prev[2], item[2]),
                max(prev[3], item[3]),
                max(prev[4], item[4]),
                (prev[5] + sep + item[5]).strip()
            )
        else:
            merged_lines.append(item)

    body_font_size = statistics.median(font_sizes) if font_sizes else 11.0
    largest_font_size = max(font_sizes) if font_sizes else 0.0

    # Estimate body text left/right margins from lines of normal length
    body_x0s = [ln[1] for ln in merged_lines if len(ln[5]) >= 25]
    body_x1s = [ln[3] for ln in merged_lines if len(ln[5]) >= 25]
    if body_x0s:
        sorted_x0 = sorted(body_x0s)
        body_left = sorted_x0[max(0, int(len(sorted_x0) * 0.20))]
    else:
        body_left = min(ln[1] for ln in merged_lines)

    if body_x1s:
        sorted_x1 = sorted(body_x1s)
        body_right = sorted_x1[min(len(sorted_x1) - 1, int(len(sorted_x1) * 0.85))]
    else:
        body_right = max(ln[3] for ln in merged_lines)

    line_heights = [max(4.0, ln[2] - ln[0]) for ln in merged_lines]
    median_lh = statistics.median(line_heights) if line_heights else 14.0

    top_band = page_h * 0.09
    bottom_band = page_h * 0.91

    top_margin_lines: List[str] = []
    bottom_margin_lines: List[str] = []
    heading_candidates: List[str] = []
    has_large_heading = False

    # Build text with geometric paragraph breaks (\n\n)
    out_chunks: List[str] = []
    prev_ln = None

    for ln in merged_lines:
        y0, x0, y1, x1, fsize, ltext = ln
        # Track margin lines (top/bottom bands) for running header/footer stripping
        if y1 <= top_band and len(ltext) <= 80:
            top_margin_lines.append(ltext)
        elif y0 >= bottom_band and len(ltext) <= 80:
            bottom_margin_lines.append(ltext)

        # Track genuine heading candidates (larger font than body, or centered standalone chapter number in upper-mid page)
        is_significantly_larger = fsize >= max(13.0, body_font_size * 1.28)
        is_in_body_zone = (y0 >= page_h * 0.08) and (y1 <= page_h * 0.88)
        is_centered = abs(((x0 + x1) / 2.0) - (page_w / 2.0)) <= page_w * 0.14
        if is_in_body_zone and len(ltext) <= 70:
            if is_significantly_larger and len(ltext) >= 1:
                has_large_heading = True
                heading_candidates.append(ltext)
            elif is_centered and re.match(r"^(?:\d{1,3}|[IVXLCDM]{1,6})$", ltext) and y0 <= page_h * 0.45:
                # Centered standalone chapter number in upper half (not page number in margin)
                has_large_heading = True
                heading_candidates.append(ltext)

        if prev_ln is None:
            out_chunks.append(ltext)
        else:
            py0, px0, py1, px1, pfsize, ptext = prev_ln
            v_gap = y0 - py1
            is_indented = (x0 - body_left) >= max(8.0, median_lh * 0.75)
            prev_short = (body_right - px1) >= max(24.0, (body_right - body_left) * 0.12)
            prev_ends_terminal = bool(re.search(r"[\.!\?…\"”'’]$", ptext))
            prev_ends_hyphen = bool(re.search(r"[-–\xad·•\u2010\u2011]$", ptext))
            is_dialogue = ltext.startswith(("—", "- ", "– "))
            large_gap = v_gap >= median_lh * 0.85

            if (not prev_ends_hyphen) and (large_gap or is_indented or is_dialogue or (prev_short and prev_ends_terminal)):
                out_chunks.append("\n\n" + ltext)
            else:
                out_chunks.append("\n" + ltext)
        prev_ln = ln

    return "".join(out_chunks), body_font_size, largest_font_size, has_large_heading, top_margin_lines, bottom_margin_lines, heading_candidates


def extract_geometric_page_text(page) -> str:
    """
    Extracts selectable text from a PDF page using geometric layout & bounding boxes.
    Preserves true paragraph boundaries while avoiding tracked-font character splits.
    """
    try:
        page_dict = page.get_text("dict")
        text, _, _, _, _, _, _ = _reconstruct_text_from_dict(page_dict, page.rect)
        if text.strip():
            return text
    except Exception:
        pass
    return page.get_text("text", sort=True) or ""


def compute_text_corruption_score(text: str, char_count: int) -> Tuple[float, int]:
    """
    Measures genuine OCR / font-encoding corruption in extracted text.
    Returns (corruption_score, corrupt_signal_count).
    Avoids false positives on Turkish apostrophes (Kat'in, Sykes'ı) and normal English names.
    """
    if not text or char_count <= 0:
        return 0.0, 0

    unprintable = len(_UNPRINTABLE_RE.findall(text))
    unprintable_ratio = unprintable / max(char_count, 1)

    internal_upper = len(_INTERNAL_UPPER_RE.findall(text))
    digit_in_word = len(_DIGIT_IN_WORD_RE.findall(text))
    dirty_ii = len(_DIRTY_OCR_II_RE.findall(text))
    symbol_in_word = len(_SYMBOL_IN_WORD_RE.findall(text))
    dot_in_word = len(_DOT_IN_WORD_RE.findall(text))
    classic_bad = len(_CLASSIC_BAD_TR_OCR_RE.findall(text))

    signal_count = (
        internal_upper
        + digit_in_word
        + dirty_ii * 2
        + symbol_in_word * 2
        + dot_in_word
        + classic_bad * 2
    )

    # Normalize per 1000 chars plus unprintable penalty
    score = unprintable_ratio * 10.0 + (signal_count / max(char_count / 1000.0, 0.5)) * 0.15
    return score, signal_count


class PDFAnalyzer:
    def __init__(self, min_char_threshold: int = 50, corruption_threshold: float = 0.05):
        self.min_char_threshold = min_char_threshold
        self.corruption_threshold = corruption_threshold

    def analyze_pdf(self, pdf_path: str) -> DocumentAnalysis:
        """Analyzes all pages in the PDF in a single pass and determines OCR necessity accurately."""
        import pymupdf as fitz

        doc = fitz.open(pdf_path)
        total_pages = len(doc)

        metadata = doc.metadata or {}
        extracted_title = (metadata.get("title") or "").strip() or None
        extracted_author = (metadata.get("author") or "").strip() or None

        pages_analysis: List[PageAnalysis] = []
        full_scan_pages = 0
        corrupt_scan_pages = 0

        for page_num in range(total_pages):
            page = doc[page_num]
            page_w = float(page.rect.width) if page.rect.width else 600.0
            page_h = float(page.rect.height) if page.rect.height else 800.0

            # Single-pass dict extraction
            page_dict = page.get_text("dict")
            (
                text,
                body_font_size,
                largest_font,
                has_heading,
                top_lines,
                bottom_lines,
                heading_cands,
            ) = _reconstruct_text_from_dict(page_dict, page.rect)

            clean_text = text.strip()
            char_count = len(re.sub(r"\s+", "", clean_text))

            image_list = page.get_images()
            image_count = len(image_list)

            # Check image coverage: full-page scan (>=75% W & H) vs tiny corner watermark
            has_full_page_image = False
            max_image_area_ratio = 0.0
            page_area = max(page_w * page_h, 1.0)
            if image_list:
                for img_item in image_list:
                    try:
                        rects = page.get_image_rects(img_item[0])
                        if rects:
                            for r in rects:
                                if r.width >= page_w * 0.75 and r.height >= page_h * 0.75:
                                    has_full_page_image = True
                                ratio = (max(0.0, r.width) * max(0.0, r.height)) / page_area
                                if ratio > max_image_area_ratio:
                                    max_image_area_ratio = ratio
                        else:
                            # Conservatively assume an XObject image without bbox may be a real scan
                            max_image_area_ratio = max(max_image_area_ratio, 0.5)
                    except Exception:
                        max_image_area_ratio = max(max_image_area_ratio, 0.5)
            if has_full_page_image:
                full_scan_pages += 1

            turkish_matches = len(_TURKISH_CHAR_RE.findall(clean_text))
            unprintable_count = len(_UNPRINTABLE_RE.findall(clean_text))
            unprintable_ratio = unprintable_count / max(char_count, 1)

            corr_score, corr_signals = compute_text_corruption_score(clean_text, char_count)

            # Page-level classification
            if char_count == 0 and max_image_area_ratio < 0.08:
                # Truly blank page (or blank page containing only a tiny corner watermark stamp)
                p_type = PageType.BLANK
            elif char_count < self.min_char_threshold and max_image_area_ratio >= 0.08:
                p_type = PageType.SCANNED_OCR_REQUIRED
            elif char_count < self.min_char_threshold:
                # Short digital page (e.g. dedication / epigraph / divider) with no scannable image
                p_type = PageType.DIGITAL_TEXT
            elif unprintable_ratio >= self.corruption_threshold or corr_signals >= 4:
                p_type = PageType.CORRUPTED_OCR_REQUIRED
                if has_full_page_image:
                    corrupt_scan_pages += 1
            elif has_full_page_image and corr_signals >= 1:
                # Page is a full-page scanned image with an embedded OCR layer that already shows OCR errors
                p_type = PageType.CORRUPTED_OCR_REQUIRED
                corrupt_scan_pages += 1
            else:
                p_type = PageType.DIGITAL_TEXT

            pages_analysis.append(PageAnalysis(
                page_number=page_num + 1,
                page_type=p_type,
                char_count=char_count,
                turkish_char_count=turkish_matches,
                image_count=image_count,
                raw_text=clean_text,
                has_large_heading=has_heading,
                largest_font_size=largest_font,
                body_font_size=body_font_size,
                has_full_page_image=has_full_page_image,
                corruption_score=corr_score,
                top_margin_lines=top_lines,
                bottom_margin_lines=bottom_lines,
                heading_candidates=heading_cands,
            ))

        doc.close()

        # Document-level consensus for scanned books with a low-quality embedded OCR layer:
        # If >= 65% of pages are full-page scanned images AND >= 15% of them exhibit OCR corruption,
        # the entire book's embedded OCR layer is unreliable -> upgrade all full-page scan pages to OCR.
        is_scanned_book = total_pages > 0 and (full_scan_pages / total_pages) >= 0.65
        if is_scanned_book and full_scan_pages > 0 and (corrupt_scan_pages / full_scan_pages) >= 0.15:
            for p in pages_analysis:
                if p.has_full_page_image and p.page_type == PageType.DIGITAL_TEXT:
                    p.page_type = PageType.CORRUPTED_OCR_REQUIRED

        digital_count = sum(1 for p in pages_analysis if p.page_type == PageType.DIGITAL_TEXT)
        ocr_count = sum(1 for p in pages_analysis if p.page_type in (PageType.SCANNED_OCR_REQUIRED, PageType.CORRUPTED_OCR_REQUIRED))
        blank_count = sum(1 for p in pages_analysis if p.page_type == PageType.BLANK)

        return DocumentAnalysis(
            total_pages=total_pages,
            digital_page_count=digital_count,
            ocr_required_page_count=ocr_count,
            blank_page_count=blank_count,
            pages=pages_analysis,
            needs_ocr=ocr_count > 0,
            title=extracted_title,
            author=extracted_author,
            is_scanned_book=is_scanned_book,
        )
