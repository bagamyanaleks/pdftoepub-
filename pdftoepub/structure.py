"""
Chapter and Document Structure Detector for PDF to EPUB/AZW3 conversion.
Identifies chapters from native PDF bookmarks, printed TOCs, geometric chapter numbers,
and heading patterns, then builds a clean Table of Contents (TOC).
"""

import re
from typing import List, Dict, Optional, Set
from dataclasses import dataclass, field
from .cleaner import turkish_lower


CHAPTER_PATTERNS = [
    # BÖLÜM 1, 1. BÖLÜM, BİRİNCİ BÖLÜM .. DOKSAN DOKUZUNCU BÖLÜM (matched against turkish_lower)
    r"^(?:(?:bölüm|kısım|fasıl)\s+\d+|(?:bölüm|kısım)\s+[ivxlcdm]+|\d+\.\s*(?:bölüm|kısım)|(?:(?:on|yirmi|otuz|kırk|elli|altmış|yetmiş|seksen|doksan)\s+)?(?:birinci|ikinci|üçüncü|dördüncü|beşinci|altıncı|yedinci|sekizinci|dokuzuncu|onuncu|yirminci|otuzuncu|kırkıncı|ellinci|altmışıncı|yetmişinci|sekseninci|doksanıncı)\s+(?:bölüm|kısım))$",
    # Common Turkish book structural sections
    r"^(?:giriş|önsöz|ön\s*söz|sonsöz|son\s*söz|epilog|prolog|ithaf|teşekkür|teşekkürler|başlangıç|sonuç|kaynakça|içindekiler|yazar\s+hakkında|ek|notlar)$",
    # Numbered chapter heading like "1. Yolculuk" or "1 - Başlangıç"
    r"^\d{1,3}\s*[\.\-–—]\s*[a-zçğıöşüâîû\s]{3,40}$",
]

COMPILED_CHAPTER_REGEX = [re.compile(p) for p in CHAPTER_PATTERNS]
# Roman numeral headings must be STRICTLY uppercase (case-insensitive would match 'ic', 'di', 'mi', 'li'!)
_ROMAN_HEADING_RE = re.compile(r"^[IVXLCDM]{1,6}$")
_BARE_NUMBER_RE = re.compile(r"^\d{1,3}$")

# Scanner / camera / file / per-page bookmark junk patterns (e.g. 'IMG_20200930_0003_1L', 'Boş Sayfa', 'Page 1')
_JUNK_OUTLINE_PATTERNS = [
    re.compile(r"^(?:img|dsc|scan|photo|pic|image|page|sayfa|pg|slide|doc|file|untitled|tarama)[_\-\s]*\d+", re.IGNORECASE),
    re.compile(r"\.(?:jpe?g|png|tiff?|bmp|gif|webp|pdf)$", re.IGNORECASE),
    re.compile(r"[_-]\d+[lr]$", re.IGNORECASE),
    re.compile(r"^(?:boş\s*sayfa|bos\s*sayfa|blank\s*page|empty\s*page|kapak|arka\s*kapak|cover\s*\d*)$", re.IGNORECASE),
]


def is_junk_outline_title(title: str) -> bool:
    """Returns True if a PDF bookmark title is a scanner/file/per-page artifact rather than a chapter title."""
    t = title.strip()
    if not t:
        return True
    for pat in _JUNK_OUTLINE_PATTERNS:
        if pat.search(t):
            return True
    return False


@dataclass
class DocumentBlock:
    text: str
    block_type: str = "paragraph"  # "heading", "paragraph", "image", "footnote", "break"
    image_path: Optional[str] = None
    level: int = 1  # heading level (1 for h1, 2 for h2)


@dataclass
class Chapter:
    title: str
    chapter_id: str
    blocks: List[DocumentBlock] = field(default_factory=list)


BOILERPLATE_WORDS = {
    "isbn", "yayın", "yayınları", "yayıncılık", "baskı", "cilt", "basım",
    "matbaa", "sertifika", "tel", "faks", "eserleri", "eserler", "editör",
    "düzeltmen", "kapak", "tasarımı", "sayfa", "everest", "yayınevi",
    "bestseller", "times", "martı", "epsilon", "pegasus", "koridor",
    "çeviren", "çeviri", "copyright", "tüm hakları", "bandrol", "kitaplar",
    "www", "http", "com", "net", "org"
}


def clean_chapter_title(title: str) -> str:
    """Cleans up OCR noise, spacing, and publisher price tags in detected chapter headings."""
    t = title.strip()
    if _BARE_NUMBER_RE.match(t):
        return f"Bölüm {int(t)}"
    if re.search(r"\b(?:LİRA|LIRA|FIYATI|FİYATI)\b", t, re.IGNORECASE) or re.match(r"^\d+[\s\d]*L[Iİ]RA", t, re.I):
        return "Arka Kapak"
    t = re.sub(r"\bO[ÇÇç][OOUUöü\s]*NC[OOUUöü]\b", "DÖRDÜNCÜ", t, flags=re.I)
    t = re.sub(r"\bOÇONCO\b", "DÖRDÜNCÜ", t)
    t = re.sub(r"\bO[ÜUüu]ONC[OOUu]\b", "DÖRDÜNCÜ", t, flags=re.I)
    t = re.sub(r"\bÜNCÜ\b", "ÜÇÜNCÜ", t)
    t = re.sub(r"\bC\s*O\s*NS\s*U\s*EL\s*O\b", "CONSUELO", t, flags=re.I)
    t = re.sub(r"\bJES[UÜ]S\b", "JESÚS", t, flags=re.I)
    return t


class StructureDetector:
    def __init__(self):
        pass

    def is_chapter_heading(
        self,
        line: str,
        is_large_font: bool = False,
        book_title: Optional[str] = None,
        author: Optional[str] = None,
        geometric_candidates: Optional[Set[str]] = None,
    ) -> bool:
        """Determines if a given text line represents a legitimate chapter heading."""
        cleaned = line.strip()
        if not cleaned or len(cleaned) > 60:
            return False

        # Geometrically confirmed standalone chapter number (e.g. centered '1', '2', '14' in body zone)
        if geometric_candidates and cleaned in geometric_candidates and _BARE_NUMBER_RE.match(cleaned):
            num_val = int(cleaned)
            return 1 <= num_val <= 150

        if len(cleaned) < 2:
            return False

        # Headings NEVER start with dialogue dashes or quotes
        if re.match(r'^[\-–—"\'‘“„]', cleaned):
            return False

        # Headings NEVER end with conversational terminal punctuation or quotes enclosing them
        if re.search(r'[\.!\?,;:]["\'”’]?$', cleaned) and not re.match(r'^\d+\.', cleaned):
            return False

        # Reject math expressions, equals signs, or printer metadata
        if "=" in cleaned or re.search(r"\bxxx[ivxlcdmı1u]*\s*=", cleaned, re.IGNORECASE):
            return False

        # Reject character/index lists with multiple scattered numbers (e.g. 'GILMO PERLMUTTER 45 BRUNO 9')
        if len(re.findall(r"\b\d+\b", cleaned)) >= 2:
            return False

        lower_clean = re.sub(r"[^\w\s]", "", turkish_lower(cleaned))
        lower_compact = re.sub(r"\s+", "", lower_clean)

        # Reject if matches author name or book title
        if author:
            auth_clean = re.sub(r"[^\w\s]", "", turkish_lower(author))
            auth_compact = re.sub(r"\s+", "", auth_clean)
            if auth_compact and (auth_compact in lower_compact or lower_compact in auth_compact):
                return False

        if book_title:
            title_parts = [book_title] + (book_title.split(" - ") if " - " in book_title else [])
            for tp in title_parts:
                title_clean = re.sub(r"[^\w\s]", "", turkish_lower(tp))
                title_compact = re.sub(r"\s+", "", title_clean)
                if title_compact and (title_compact in lower_compact or lower_compact in title_compact):
                    return False

                title_words = set(w for w in title_clean.split() if len(w) >= 3)
                heading_words = set(w for w in lower_clean.split() if len(w) >= 3)
                if heading_words and heading_words.issubset(title_words):
                    return False

        # Reject publisher boilerplate / cover blurbs
        words = set(re.findall(r"\b\w+\b", lower_clean))
        if words & BOILERPLATE_WORDS:
            return False
        for bp in BOILERPLATE_WORDS:
            if len(bp) >= 4 and bp in lower_compact:
                return False

        # Check explicit chapter regex patterns against Turkish-aware lowercase
        # (Python's re.IGNORECASE fails on Turkish 'İ' -> 'i\u0307', breaking 'İkinci Bölüm' / 'On İkinci Bölüm'!)
        cleaned_tr_lower = turkish_lower(cleaned)
        for regex in COMPILED_CHAPTER_REGEX:
            if regex.match(cleaned_tr_lower):
                return True

        # Strictly uppercase Roman numerals (I, II, III, IV...) when >=2 chars or confirmed as heading
        if _ROMAN_HEADING_RE.match(cleaned) and (len(cleaned) >= 2 or is_large_font):
            return True

        # Pure uppercase titles: require meaningful letters & either large font or geometric confirmation
        # (prevents random ALL-CAPS blurbs or OCR noise like 'N INN' from creating bogus chapters)
        no_apos = re.sub(r"(?<=[a-zA-ZçğıöşüÇĞİÖŞÜâîûÂÎÛ])['’](?=[a-zA-ZçğıöşüÇĞİÖŞÜâîûÂÎÛ])", "", cleaned)
        alpha_tokens = re.findall(r"[A-ZÇĞİÖŞÜÂÎÛ]{2,}", no_apos)
        if (
            no_apos.isupper()
            and 4 <= len(cleaned) <= 45
            and len(alpha_tokens) >= 1
            and any(len(tok) >= 4 for tok in alpha_tokens)
            and not re.search(r'[\.!\?,;:\"”\d]', no_apos)
            and not cleaned.startswith(('"', "'", "“", "—", "-"))
        ):
            if is_large_font or (geometric_candidates and cleaned in geometric_candidates):
                return True

        return False

    def extract_pdf_outline(self, doc) -> Dict[int, str]:
        """
        Extracts native PDF bookmarks / outline (doc.get_toc()) ONLY if it represents
        genuine book chapters rather than scanner-generated per-page filenames
        (e.g. 'IMG_20200930_0003_1L', 'Page 1', 'Boş Sayfa').
        """
        toc_map: Dict[int, str] = {}
        try:
            raw_toc = doc.get_toc()
            if not raw_toc:
                return toc_map

            total_pages = len(doc)
            candidates = []
            for level, title, page_num in raw_toc:
                if level <= 2 and title and 1 <= page_num <= total_pages:
                    clean_t = title.strip()
                    if clean_t:
                        candidates.append((clean_t, page_num))

            if not candidates:
                return toc_map

            # Reject scanner/per-page junk outlines:
            # 1) >= 25% of entries look like scanner filenames / 'Boş Sayfa' / 'Page N'
            junk_count = sum(1 for t, _ in candidates if is_junk_outline_title(t))
            if (junk_count / len(candidates)) >= 0.25:
                return {}

            # 2) Outline has > 20 entries and > 60% are bare numbers matching their own page numbers
            if len(candidates) > 20:
                bare_page_matches = sum(
                    1 for t, pn in candidates if _BARE_NUMBER_RE.match(t) and abs(int(t) - pn) <= 10
                )
                if (bare_page_matches / len(candidates)) >= 0.60:
                    return {}

            # Filter out individual stray junk bookmarks (e.g. a lone 'Boş Sayfa' or 'Kapak')
            for clean_t, page_num in candidates:
                if is_junk_outline_title(clean_t):
                    continue
                if page_num not in toc_map:
                    toc_map[page_num] = clean_t

            # 3) A real book with 20+ pages never starts a new chapter on > 45% of its pages
            if total_pages >= 20 and len(toc_map) > total_pages * 0.45:
                return {}

            # 4) Reject outlines where almost every bookmark has the exact same title
            if len(toc_map) >= 4 and len(set(turkish_lower(v) for v in toc_map.values())) <= 2:
                return {}
        except Exception:
            return {}
        return toc_map

    def extract_printed_toc(self, doc) -> Dict[int, str]:
        """
        Scans the early pages of the PDF for a printed Table of Contents (İÇİNDEKİLER / TOC).
        Returns a mapping of {page_number (1-indexed): clean_chapter_title}.
        """
        toc: Dict[int, str] = {}
        toc_pages: List[int] = []
        for p in range(min(15, len(doc))):
            text = doc[p].get_text("text")
            if re.search(r"NDEK.*LER|İÇİNDEKİLER|ICINDEKILER", text, re.IGNORECASE):
                toc_pages.append(p)
                for next_p in range(p + 1, min(p + 4, len(doc))):
                    nt = doc[next_p].get_text("text")
                    if re.search(r"[\.·\s]{3,}\s*\d", nt):
                        toc_pages.append(next_p)
                    else:
                        break
                break

        if not toc_pages:
            return toc

        pending_title = ""
        for p in toc_pages:
            text = doc[p].get_text("text")
            for line in text.splitlines():
                line = line.strip()
                if not line or re.search(r"NDEK.*LER|İÇİNDEKİLER|ICINDEKILER", line, re.IGNORECASE):
                    continue
                m = re.search(r"^(.*?)\s*[\.·_\-\s]{3,}\s*(\d[\s\d]*\d|\d+)\s*$", line)
                if m:
                    part = m.group(1).strip()
                    full_title = f"{pending_title} {part}".strip() if pending_title else part
                    pg_str = re.sub(r"\s+", "", m.group(2))
                    page_num = int(pg_str)
                    if 1 <= page_num <= len(doc) and len(full_title) >= 2:
                        toc[page_num] = full_title
                    pending_title = ""
                else:
                    if not re.match(r"^(?:[Iİ1-9ivxlcdm]+[\-\s]+[A-ZÇĞİÖŞÜa-zçğıöşü\s]+)$", line) and len(line) > 3 and not line.isdigit():
                        pending_title = line
                    else:
                        pending_title = ""

        return toc

    def build_chapters(self, blocks: List[DocumentBlock], default_title: str = "Bölüm") -> List[Chapter]:
        """
        Groups sequential document blocks into logical chapters.
        Cleans up empty headings, merges orphan front matter, and partitions huge single-chapter dumps cleanly.
        """
        raw_chapters: List[Chapter] = []
        current_chapter: Optional[Chapter] = None
        chapter_counter = 0

        for block in blocks:
            if block.block_type == "heading":
                chapter_counter += 1
                title = clean_chapter_title(block.text.strip())
                block.text = title
                chap_id = f"chapter_{chapter_counter:03d}"
                current_chapter = Chapter(title=title, chapter_id=chap_id)
                raw_chapters.append(current_chapter)
                current_chapter.blocks.append(block)
            else:
                if current_chapter is None:
                    chapter_counter += 1
                    current_chapter = Chapter(title="Giriş", chapter_id=f"chapter_{chapter_counter:03d}")
                    raw_chapters.append(current_chapter)
                current_chapter.blocks.append(block)

        meaningful_chapters: List[Chapter] = []
        for chap in raw_chapters:
            content_blocks = [b for b in chap.blocks if b.block_type in ("paragraph", "image", "footnote")]
            if content_blocks:
                meaningful_chapters.append(chap)
            elif meaningful_chapters:
                meaningful_chapters[-1].blocks.extend(chap.blocks)

        if not meaningful_chapters:
            return [Chapter(title="Kitap", chapter_id="chapter_001", blocks=blocks)]

        # Fallback: if the entire book ended up in 1 giant chapter (> 120 blocks), split into readable chunks
        if len(meaningful_chapters) == 1 and len(meaningful_chapters[0].blocks) > 120:
            single = meaningful_chapters[0]
            chunk_size = 60
            chunked: List[Chapter] = []
            for i in range(0, len(single.blocks), chunk_size):
                num = (i // chunk_size) + 1
                chunked.append(
                    Chapter(
                        title=f"{default_title} {num}",
                        chapter_id=f"chapter_{num:03d}",
                        blocks=single.blocks[i:i + chunk_size],
                    )
                )
            return chunked

        for idx, chap in enumerate(meaningful_chapters):
            chap.chapter_id = f"chapter_{idx + 1:03d}"

        return meaningful_chapters
