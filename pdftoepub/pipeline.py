"""
Master Conversion Pipeline.
Orchestrates single-pass PDF analysis, parallel multi-core OCR, book-wide header/footer
removal, Turkish linguistic cleaning & dehyphenation, selective local AI repair,
image/media extraction, chapter segmentation, and EPUB/AZW3 generation.
"""

import os
import re
import time
import shutil
import tempfile
from typing import Optional, Callable, Dict, Any, List, Set
import pymupdf as fitz

from .analyzer import PDFAnalyzer, PageType
from .ocr import OCREngine, OCRPageResult
from .cleaner import TextCleaner
from .ai_repair import AIRepairEngine
from .structure import StructureDetector, DocumentBlock
from .media import MediaManager
from .builder_epub import EPUBBuilder
from .converter_azw import AZW3Converter


def _normalize_fuzzy_title(s: str) -> str:
    table = str.maketrans({
        'ç': 'c', 'Ç': 'c', 'ğ': 'g', 'Ğ': 'g',
        'ı': 'i', 'I': 'i', 'İ': 'i', 'i': 'i',
        'ö': 'o', 'Ö': 'o', 'ş': 's', 'Ş': 's',
        'ü': 'u', 'Ü': 'u', 'â': 'a', 'Â': 'a',
        'î': 'i', 'Î': 'i', 'û': 'u', 'Û': 'u',
    })
    s = s.translate(table).lower()
    return re.sub(r'[^a-z0-9]', '', s)


_MONTHS_PATTERN = r'(?:ocak|şubat|mart|nisan|mayıs|haziran|temmuz|ağustos|eylül|ekim|kasım|aralık|januar|februar|märz|april|mai|juni|juli|august|september|oktober|november|dezember)'


def _is_date_or_place_subtitle(text: str) -> bool:
    t = text.lower()
    has_year = bool(re.search(r'\b(19\d\d|20\d\d)\b', t))
    has_month = bool(re.search(_MONTHS_PATTERN, t))
    return (has_year or has_month) and len(text) <= 60


def _is_chapter_header_or_noise(p: str, title: str) -> bool:
    p_stripped = p.strip()
    if not p_stripped or len(p_stripped) <= 3:
        return True
    uppers = sum(1 for c in p_stripped if c.isupper())
    lowers = sum(1 for c in p_stripped if c.islower())
    total_letters = uppers + lowers

    if _is_date_or_place_subtitle(p_stripped):
        return False

    norm_p = _normalize_fuzzy_title(p_stripped)
    title_words = [_normalize_fuzzy_title(w) for w in title.split() if len(_normalize_fuzzy_title(w)) >= 4]
    if any(tw in norm_p for tw in title_words) and len(p_stripped) <= 80:
        return True

    if (uppers >= 3 and lowers <= 3 and len(p_stripped) <= 70) or (
        total_letters > 0 and uppers / total_letters > 0.60 and len(p_stripped) <= 70
    ):
        return True
    if len(p_stripped) <= 25 and not re.search(r'[\.!\?…]$', p_stripped):
        return True
    return False


class ConversionPipeline:
    def __init__(
        self,
        ocr_mode: str = "auto",          # "auto", "force", "none"
        ocr_engine: str = "tesseract",   # "auto", "tesseract", "easyocr"
        use_gpu: Optional[bool] = None,
        calibre_path: Optional[str] = None,
        ai_repair: bool = True,
        ai_backend: str = "transformers",
        ai_model: str = "Qwen/Qwen2.5-1.5B-Instruct",
        ai_api_base: str = "http://localhost:11434/v1",
        ocr_dpi: int = 250,
        ocr_lang: str = "tur",
        ocr_workers: Optional[int] = None,
    ):
        self.ocr_mode = ocr_mode
        self.ocr_engine = ocr_engine
        self.use_gpu = use_gpu
        self.ai_repair = ai_repair
        self.ocr_dpi = ocr_dpi
        self.ocr_lang = ocr_lang
        self.ocr_workers = ocr_workers

        self.analyzer = PDFAnalyzer()
        self.cleaner = TextCleaner()
        self.ai_repair_engine = AIRepairEngine(
            enabled=ai_repair,
            backend=ai_backend,
            model_name=ai_model,
            api_base=ai_api_base,
        )
        self.structure_detector = StructureDetector()
        self.azw_converter = AZW3Converter(custom_calibre_path=calibre_path)
        self._ocr_engine: Optional[OCREngine] = None

    def _get_ocr_engine(self) -> OCREngine:
        if self._ocr_engine is None:
            langs = [l.strip() for l in self.ocr_lang.split("+") if l.strip()] or ["tur"]
            self._ocr_engine = OCREngine(
                engine=self.ocr_engine,
                languages=langs,
                use_gpu=self.use_gpu,
                dpi=self.ocr_dpi,
                max_workers=self.ocr_workers,
            )
        return self._ocr_engine

    def convert(
        self,
        pdf_path: str,
        output_dir: Optional[str] = None,
        title: Optional[str] = None,
        author: Optional[str] = None,
        progress_callback: Optional[Callable[[float, str], None]] = None,
    ) -> Dict[str, Any]:
        """
        Executes the end-to-end conversion process with parallel OCR, learned header/footer removal,
        geometry-aware paragraph reconstruction, and selective AI repair.
        """
        t_start = time.time()
        if not os.path.exists(pdf_path):
            raise FileNotFoundError(f"PDF bulunamadı: {pdf_path}")

        filename = os.path.basename(pdf_path)
        base_name, _ = os.path.splitext(filename)
        base_name = re.sub(r"^[0-9a-fA-F\-]{32,38}_", "", base_name)

        if not output_dir:
            output_dir = os.path.dirname(os.path.abspath(pdf_path))

        def update_progress(percent: float, message: str):
            if progress_callback:
                progress_callback(percent, message)
            else:
                print(f"[{int(percent * 100)}%] {message}")

        update_progress(0.05, f"PDF analiz ediliyor: {filename}")

        # Step 1: Single-pass Document Analysis
        analysis = self.analyzer.analyze_pdf(pdf_path)

        # Smart title & author resolution (handles "Author - Title" even if passed in `title`)
        clean_basename = re.sub(
            r"\s*(?:Everest|Can|İletişim|Doğan|Yapı\s+Kredi|İş\s+Bankası|Martı|Epsilon|Pegasus|Koridor|Altın\s+Kitaplar)\s+Yayınları\s*(?:\(\d+\))?",
            "",
            base_name,
            flags=re.IGNORECASE,
        ).strip()
        # Strip z-lib / parenthetical download tags
        clean_basename = re.sub(r"\s*\((?:z-library|1lib|z-lib)[^)]*\)", "", clean_basename, flags=re.IGNORECASE).strip()

        guessed_author = None
        guessed_title = clean_basename
        if " - " in clean_basename:
            guessed_author, guessed_title = [p.strip() for p in clean_basename.split(" - ", 1)]
        else:
            words = clean_basename.split()
            if len(words) >= 4 and words[0].isalpha() and words[1].isalpha():
                first_two = f"{words[0]} {words[1]}"
                if first_two.lower() in (
                    "ayşe kulin", "jojo moyes", "orhan pamuk", "ahmet ümit",
                    "sabahattin ali", "yaşar kemal", "elif şafak", "zülfü livaneli",
                    "tess gerritsen", "graham greene", "lucy foley", "pınar kür",
                ):
                    guessed_author = first_two
                    guessed_title = " ".join(words[2:]).strip()

        # If caller/UI passed combined "Author - Title" in `title` with no `author`, split cleanly
        if title and not author and " - " in title:
            t_auth, t_title = [p.strip() for p in title.split(" - ", 1)]
            if t_auth and t_title:
                author = t_auth
                title = t_title

        book_title = title or analysis.title or guessed_title or base_name
        book_author = author or analysis.author or guessed_author or "Bilinmeyen Yazar"

        total_pages = analysis.total_pages

        # Decide which pages will undergo OCR
        ocr_page_indices: List[int] = []
        for p_info in analysis.pages:
            if self.ocr_mode == "force":
                if p_info.page_type != PageType.BLANK:
                    ocr_page_indices.append(p_info.page_number - 1)
            elif self.ocr_mode == "auto":
                if p_info.page_type in (PageType.SCANNED_OCR_REQUIRED, PageType.CORRUPTED_OCR_REQUIRED):
                    ocr_page_indices.append(p_info.page_number - 1)

        ocr_page_set = set(ocr_page_indices)
        actual_ocr_count = len(ocr_page_indices)

        update_progress(
            0.12,
            f"Analiz tamamlandı ({total_pages} sayfa — {actual_ocr_count} sayfa OCR, {total_pages - actual_ocr_count} dijital)",
        )

        temp_workspace = tempfile.mkdtemp(prefix="pdftoepub_")
        media_mgr = MediaManager(temp_workspace)

        doc = fitz.open(pdf_path)
        total_ai_repairs = 0
        document_blocks: List[DocumentBlock] = []
        pending_footnotes: List[str] = []

        def flush_footnotes():
            nonlocal pending_footnotes
            if pending_footnotes:
                for fn in pending_footnotes:
                    document_blocks.append(DocumentBlock(text=fn, block_type="footnote"))
                pending_footnotes = []

        # Detect native PDF outline first, then printed TOC
        printed_toc = self.structure_detector.extract_pdf_outline(doc)
        if not printed_toc:
            printed_toc = self.structure_detector.extract_printed_toc(doc)
        if printed_toc:
            print(f"[Structure] İçindekiler tablosundan {len(printed_toc)} bölüm algılandı.")

        try:
            # Step 2: Extract Cover Image from Page 1
            if total_pages > 0:
                first_page = doc[0]
                first_images = first_page.get_images()
                if first_images and len(first_images) == 1:
                    xref = first_images[0][0]
                    base_image = doc.extract_image(xref)
                    media_mgr.save_optimized_image(
                        base_image["image"],
                        f"cover.{base_image['ext']}",
                        quality=92,
                    )
                    media_mgr.cover_path = os.path.join(media_mgr.images_dir, f"cover.{base_image['ext']}")
                else:
                    media_mgr.render_page_as_cover(first_page, dpi=200)

            # Step 3: Run Parallel Multi-Core OCR on all OCR-targeted pages
            ocr_results: Dict[int, OCRPageResult] = {}
            if ocr_page_indices:
                ocr_engine = self._get_ocr_engine()
                eng_label = (
                    f"Tesseract 5 ({ocr_engine.max_workers} çekirdek, {self.ocr_dpi} DPI)"
                    if ocr_engine.active_engine == "tesseract"
                    else "EasyOCR"
                )
                update_progress(0.15, f"{actual_ocr_count} sayfa {eng_label} ile paralel taranıyor...")

                def on_ocr_step(done: int, total_ocr: int):
                    frac = 0.15 + 0.50 * (done / max(total_ocr, 1))
                    if done == total_ocr or done % max(1, min(5, total_ocr // 20 or 1)) == 0:
                        update_progress(frac, f"OCR taranıyor: {done}/{total_ocr} sayfa ({eng_label})")

                ocr_results = ocr_engine.ocr_pages_parallel(
                    doc,
                    ocr_page_indices,
                    dpi=self.ocr_dpi,
                    progress_callback=on_ocr_step,
                )

            # Step 3b: Learn book-wide repeated running headers & footers from all pages BEFORE cleaning!
            all_margin_lines: List[List[str]] = []
            for p_info in analysis.pages:
                idx = p_info.page_number - 1
                if idx in ocr_results:
                    res_o = ocr_results[idx]
                    lines_o = [ln.strip() for ln in res_o.text.splitlines() if ln.strip()]
                    edge_lines = list(res_o.top_margin_lines) + list(res_o.bottom_margin_lines)
                    if lines_o:
                        edge_lines.append(lines_o[0])
                        if len(lines_o) > 1:
                            edge_lines.append(lines_o[-1])
                    all_margin_lines.append(edge_lines)
                else:
                    lines_d = [ln.strip() for ln in p_info.raw_text.splitlines() if ln.strip()]
                    edge_lines = list(p_info.top_margin_lines) + list(p_info.bottom_margin_lines)
                    if lines_d:
                        edge_lines.append(lines_d[0])
                        if len(lines_d) > 1:
                            edge_lines.append(lines_d[-1])
                    all_margin_lines.append(edge_lines)

            self.cleaner.learn_repeated_headers(all_margin_lines, total_pages)
            if self.cleaner.repeated_headers:
                print(f"[Cleaner] Otomatik tespit edilen tekrarlı üst/alt başlık sayısı: {len(self.cleaner.repeated_headers)}")

            # Step 4: Clean, Repair, Extract Illustrations & Assemble Document Blocks
            update_progress(0.68, "Türkçe dil temizliği, hece birleştirme ve bölüm yapısı işleniyor...")

            for i, p_info in enumerate(analysis.pages):
                page_idx = p_info.page_number - 1
                page = doc[page_idx]
                do_ocr = page_idx in ocr_page_set

                low_conf_paras: Set[int] = set()
                heading_cands: Set[str] = set()

                if do_ocr:
                    ocr_res = ocr_results.get(page_idx, OCRPageResult(text=""))
                    page_raw_text = ocr_res.text
                    low_conf_paras = set(ocr_res.low_conf_paragraphs)
                    heading_cands = set(ocr_res.heading_candidates)
                    # Fallback: if Tesseract skipped a decorative single-digit chapter number (e.g. '1'..'9')
                    # that exists as a centered/large chapter heading in the PDF's own text layer, prepend it
                    if not any(re.match(r"^\d{1,3}$", h) for h in heading_cands):
                        pdf_num_heads = [h for h in p_info.heading_candidates if re.match(r"^\d{1,3}$", h) and 1 <= int(h) <= 100]
                        if len(pdf_num_heads) == 1 and not page_raw_text.lstrip().startswith(pdf_num_heads[0] + "\n"):
                            heading_cands.add(pdf_num_heads[0])
                            page_raw_text = f"{pdf_num_heads[0]}\n\n{page_raw_text}"
                    trust_breaks = (self._get_ocr_engine().active_engine == "tesseract")
                else:
                    page_raw_text = p_info.raw_text
                    heading_cands = set(p_info.heading_candidates)
                    trust_breaks = True

                # Extract genuine embedded illustrations ONLY (NEVER embed full-page background scans!)
                page_image_blocks = []
                if i > 0 and not do_ocr and not p_info.has_full_page_image:
                    page_w = float(page.rect.width)
                    page_h = float(page.rect.height)
                    for img_idx, img_item in enumerate(page.get_images()):
                        xref = img_item[0]
                        try:
                            rects = page.get_image_rects(xref)
                            if rects and any(r.width >= page_w * 0.78 and r.height >= page_h * 0.78 for r in rects):
                                continue

                            base_img = doc.extract_image(xref)
                            img_w = base_img.get("width", 0)
                            img_h = base_img.get("height", 0)
                            if not rects and img_w >= page_w * 2.0 and img_h >= page_h * 2.0:
                                continue

                            if img_w > 80 and img_h > 80:
                                img_name = f"fig_p{p_info.page_number}_{img_idx}.{base_img['ext']}"
                                saved_img = media_mgr.save_optimized_image(
                                    base_img["image"],
                                    img_name,
                                    quality=85,
                                )
                                if saved_img:
                                    page_image_blocks.append(
                                        DocumentBlock(text="", block_type="image", image_path=saved_img)
                                    )
                        except Exception:
                            pass

                page_num = p_info.page_number
                is_toc_chapter_start = page_num in printed_toc
                chapter_title = printed_toc.get(page_num, "")

                if is_toc_chapter_start:
                    flush_footnotes()
                    document_blocks.append(
                        DocumentBlock(text=chapter_title, block_type="heading", level=1)
                    )
                    if page_image_blocks:
                        document_blocks.extend(page_image_blocks)
                        page_image_blocks = []

                if page_raw_text.strip():
                    page_body_raw, page_fns = self.cleaner.extract_page_footnotes(page_raw_text)
                    if page_fns:
                        pending_footnotes.extend(page_fns)

                    # Preserve geometrically confirmed chapter numbers (e.g. centered '1', '2', '3')
                    preserved_nums = {h for h in heading_cands if re.match(r"^\d{1,3}$", h)}

                    cleaned_page_text = self.cleaner.process_full_text(
                        page_body_raw,
                        book_title=book_title,
                        author=book_author,
                        trust_paragraph_breaks=trust_breaks,
                        preserve_chapter_numbers=preserved_nums,
                    )

                    # Step 5: Selective AI Repair ONLY on truly damaged / low-confidence paragraphs
                    if self.ai_repair and self.ai_repair_engine:
                        cleaned_page_text, rep_count = self.ai_repair_engine.repair_full_text(
                            cleaned_page_text,
                            low_conf_indices=low_conf_paras,
                            repairs_done_so_far=total_ai_repairs,
                        )
                        total_ai_repairs += rep_count

                    paragraphs = cleaned_page_text.split("\n\n")
                    first_p = True
                    past_header = not is_toc_chapter_start

                    for p in paragraphs:
                        p_stripped = p.strip()
                        if not p_stripped:
                            continue

                        if not past_header:
                            if _is_date_or_place_subtitle(p_stripped):
                                past_header = True
                                document_blocks.append(DocumentBlock(text=p_stripped, block_type="paragraph"))
                                continue
                            if _is_chapter_header_or_noise(p_stripped, chapter_title):
                                continue
                            else:
                                past_header = True

                        if not is_toc_chapter_start:
                            is_heading = self.structure_detector.is_chapter_heading(
                                p_stripped,
                                is_large_font=p_info.has_large_heading or (p_stripped in heading_cands),
                                book_title=book_title,
                                author=book_author,
                                geometric_candidates=heading_cands,
                            )

                            if is_heading:
                                flush_footnotes()
                                document_blocks.append(
                                    DocumentBlock(text=p_stripped, block_type="heading", level=1)
                                )
                                if page_image_blocks:
                                    document_blocks.extend(page_image_blocks)
                                    page_image_blocks = []
                                first_p = False
                                continue

                        # Cross-page paragraph & hyphenated-word continuation
                        prev_p_idx = None
                        if first_p and document_blocks:
                            for b_i in range(len(document_blocks) - 1, -1, -1):
                                if document_blocks[b_i].block_type == "paragraph":
                                    prev_p_idx = b_i
                                    break
                                elif document_blocks[b_i].block_type in ("heading", "footnote"):
                                    break

                        if prev_p_idx is not None:
                            prev_text = document_blocks[prev_p_idx].text.strip()
                            ends_with_terminal = bool(re.search(r'[\.!\?…\"”\']$', prev_text))
                            ends_with_hyphen = bool(re.search(r'[-\xad\u2010\u2011–·•]$', prev_text))
                            is_dialogue = p_stripped.startswith(("—", "- ", '"', '“'))

                            if not is_dialogue and (ends_with_hyphen or not ends_with_terminal):
                                if ends_with_hyphen:
                                    merged = self.cleaner.dehyphenate(prev_text + "\n" + p_stripped)
                                else:
                                    merged = prev_text + " " + p_stripped
                                document_blocks[prev_p_idx].text = self.cleaner.heal_split_words(merged)
                                first_p = False
                                continue

                        first_p = False
                        document_blocks.append(
                            DocumentBlock(text=p_stripped, block_type="paragraph")
                        )

                if page_image_blocks:
                    document_blocks.extend(page_image_blocks)

                if i % 25 == 0:
                    update_progress(0.68 + 0.10 * (i / max(total_pages, 1)), f"Sayfalar birleştiriliyor: {i + 1}/{total_pages}")

            flush_footnotes()
            for b in reversed(document_blocks):
                if b.block_type == "paragraph":
                    b.text = re.sub(r"[-\xad\u2010\u2011–·•]+$", ".", b.text)
                    break
            doc.close()

            # Step 6: Build Book Chapters & TOC
            update_progress(0.80, "Bölümler ve içindekiler tablosu (TOC) oluşturuluyor...")
            chapters = self.structure_detector.build_chapters(document_blocks, default_title="Bölüm")

            # Step 7: Build EPUB 3
            update_progress(0.86, "EPUB 3 dosyası derleniyor...")
            epub_path = os.path.join(output_dir, f"{base_name}.epub")
            builder = EPUBBuilder(title=book_title, author=book_author, language="tr")
            epub_path = builder.create_epub(
                chapters=chapters,
                output_filepath=epub_path,
                cover_image_path=media_mgr.cover_path,
                embedded_images=media_mgr.extracted_images,
            )

            # Step 8: Build AZW3 (Calibre conversion)
            update_progress(0.93, "AZW3 formatına dönüştürülüyor...")
            azw3_path = os.path.splitext(epub_path)[0] + ".azw3"
            azw3_success, azw3_msg = self.azw_converter.convert_epub_to_azw3(epub_path, azw3_path)

            elapsed = round(time.time() - t_start, 1)
            update_progress(1.0, f"Dönüştürme {elapsed} sn içinde başarıyla tamamlandı!")

            return {
                "success": True,
                "title": book_title,
                "author": book_author,
                "total_pages": total_pages,
                "ocr_pages_count": actual_ocr_count,
                "ai_repairs_count": total_ai_repairs,
                "chapter_count": len(chapters),
                "elapsed_seconds": elapsed,
                "epub_path": epub_path,
                "azw3_path": azw3_path if azw3_success else None,
                "azw3_message": azw3_msg,
                "cover_path": media_mgr.cover_path,
            }

        finally:
            try:
                shutil.rmtree(temp_workspace, ignore_errors=True)
            except Exception:
                pass
