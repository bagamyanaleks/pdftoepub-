"""
Multi-Engine Turkish OCR Module for PDF to EPUB/AZW3 Studio.
Supports parallel multi-core Tesseract 5 (high-accuracy LSTM with TSV layout & confidence)
and EasyOCR (PyTorch GPU CUDA acceleration) with automatic detection and fallback.
"""

import os
import re
import shutil
import statistics
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple
import numpy as np


@dataclass
class OCRPageResult:
    """Structured OCR output for a single page, including layout margins and confidence."""
    text: str
    avg_confidence: float = 100.0
    low_conf_paragraphs: List[int] = field(default_factory=list)
    top_margin_lines: List[str] = field(default_factory=list)
    bottom_margin_lines: List[str] = field(default_factory=list)
    heading_candidates: List[str] = field(default_factory=list)


def get_optimal_ocr_workers() -> int:
    """Returns a safe parallel worker count for Tesseract without saturating the system."""
    cpus = os.cpu_count() or 4
    if cpus <= 2:
        return 1
    if cpus <= 4:
        return 2
    return min(8, max(2, cpus // 2))


def find_tesseract_binary() -> Optional[str]:
    """
    Finds the Tesseract OCR executable on the system.
    Searches custom environment variables, PATH, and standard Windows installation paths.
    """
    env_cmd = os.environ.get("TESSERACT_CMD") or os.environ.get("TESSERACT_PATH")
    if env_cmd and os.path.isfile(env_cmd):
        return env_cmd

    which_tess = shutil.which("tesseract")
    if which_tess:
        return which_tess

    user_home = os.path.expanduser("~")
    candidates = [
        os.path.join(user_home, "AppData", "Local", "Programs", "Tesseract-OCR", "bin", "tesseract.exe"),
        os.path.join(user_home, "AppData", "Local", "Programs", "Tesseract-OCR", "tesseract.exe"),
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.join(user_home, "AppData", "Local", "Tesseract-OCR", "tesseract.exe"),
    ]

    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate

    return None


def get_tessdata_dir(tesseract_binary: Optional[str] = None) -> Optional[str]:
    """Locates the tessdata language models directory."""
    if os.environ.get("TESSDATA_PREFIX") and os.path.isdir(os.environ["TESSDATA_PREFIX"]):
        return os.environ["TESSDATA_PREFIX"]

    candidates = [
        "/usr/share/tesseract-ocr/5/tessdata",
        "/usr/share/tesseract-ocr/4.00/tessdata",
        "/usr/share/tesseract-ocr/tessdata",
        "/usr/share/tessdata",
        "/opt/homebrew/share/tessdata",
        "/usr/local/share/tessdata",
    ]

    if tesseract_binary:
        bin_dir = os.path.dirname(os.path.abspath(tesseract_binary))
        candidates = [
            os.path.join(bin_dir, "tessdata"),
            os.path.join(bin_dir, "..", "tessdata"),
            os.path.join(bin_dir, "..", "share", "tessdata"),
        ] + candidates

    for c in candidates:
        norm = os.path.abspath(c)
        if os.path.isdir(norm):
            return norm

    return None


def is_tesseract_available() -> bool:
    """Returns True if Tesseract OCR executable and Turkish traineddata are ready."""
    binary = find_tesseract_binary()
    if not binary:
        return False
    tessdata = get_tessdata_dir(binary)
    if tessdata:
        tur_path = os.path.join(tessdata, "tur.traineddata")
        if os.path.isfile(tur_path):
            return True
    return False


def _preprocess_pil_for_ocr(img):
    """
    Lightweight, lossless-leaning preprocessing for book scans:
    converts to grayscale and gently normalizes contrast only if the scan is visibly faded.
    """
    from PIL import ImageOps

    if img.mode != "L":
        img = img.convert("L")

    extrema = img.getextrema()
    if extrema:
        lo, hi = extrema
        # Apply gentle autocontrast only for faded/low-contrast scans
        if lo > 25 or hi < 225:
            img = ImageOps.autocontrast(img, cutoff=1)
    return img


def _tsv_dict_to_ocr_result(data: dict, img_width: int, img_height: int) -> OCRPageResult:
    """
    Reconstructs clean paragraphs, running header/footer bands, chapter heading candidates,
    and per-paragraph confidence scores from Tesseract's image_to_data output.
    """
    n = len(data.get("text", []))
    if n == 0:
        return OCRPageResult(text="")

    # Group words by (block_num, par_num, line_num)
    line_map: Dict[Tuple[int, int, int], List[Tuple[int, int, int, int, float, str]]] = {}
    for i in range(n):
        txt = (data["text"][i] or "").strip()
        if not txt:
            continue
        try:
            conf = float(data["conf"][i])
        except (ValueError, TypeError):
            conf = -1.0
        if conf < 0:
            continue
        # Drop isolated ultra-low-confidence 1-char dirt specks (dust/border dots)
        if conf < 20 and len(txt) == 1 and not txt.isalnum():
            continue

        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        left = int(data["left"][i])
        top = int(data["top"][i])
        width = int(data["width"][i])
        height = int(data["height"][i])
        line_map.setdefault(key, []).append((left, top, left + width, top + height, conf, txt))

    if not line_map:
        return OCRPageResult(text="")

    # Assemble visual lines sorted top-to-bottom
    lines = []  # (top, left, bottom, right, height, avg_conf, low_conf_words, key_block_par, line_text)
    for (bnum, pnum, lnum), words in line_map.items():
        words.sort(key=lambda w: w[0])
        l_left = min(w[0] for w in words)
        l_top = min(w[1] for w in words)
        l_right = max(w[2] for w in words)
        l_bottom = max(w[3] for w in words)
        l_height = max(1, l_bottom - l_top)
        confs = [w[4] for w in words]
        avg_c = sum(confs) / len(confs)
        low_c = sum(1 for c in confs if c < 55)
        l_text = " ".join(w[5] for w in words).strip()
        if l_text:
            lines.append((l_top, l_left, l_bottom, l_right, l_height, avg_c, low_c, (bnum, pnum), l_text))

    if not lines:
        return OCRPageResult(text="")

    lines.sort(key=lambda x: (x[0], x[1]))

    # Compute page body geometry
    long_lines = [ln for ln in lines if len(ln[8]) >= 25]
    if long_lines:
        sorted_lefts = sorted(ln[1] for ln in long_lines)
        sorted_rights = sorted(ln[3] for ln in long_lines)
        body_left = sorted_lefts[max(0, int(len(sorted_lefts) * 0.20))]
        body_right = sorted_rights[min(len(sorted_rights) - 1, int(len(sorted_rights) * 0.85))]
        median_lh = statistics.median(ln[4] for ln in long_lines)
    else:
        body_left = min(ln[1] for ln in lines)
        body_right = max(ln[3] for ln in lines)
        median_lh = statistics.median(ln[4] for ln in lines)

    median_lh = max(12.0, float(median_lh))
    bottom_margin_lines: List[str] = []
    # Drop isolated footer ornaments / misread page numbers sitting near the bottom of the page
    # (e.g. 1-4 char tokens like 'Sk', 'St', 'Rc', 'Ac', 'Sik', 'İc' from publisher bottom-page graphics)
    while len(lines) >= 2:
        last_ln = lines[-1]
        prev_ln = lines[-2]
        l_top, l_left, l_bottom, l_right, l_lh, l_conf, _, _, l_txt = last_ln
        v_gap = l_top - prev_ln[2]
        is_near_bottom = l_top >= img_height * 0.84
        is_tiny_noise = (
            len(l_txt) <= 4
            and not re.search(r"[\.!\?…\"”]$", l_txt)
            and (
                l_conf < 82.0
                or v_gap >= median_lh * 0.55
                or re.match(r"^[A-ZÇĞİÖŞÜ][a-zçğıöşü]{1,2}$", l_txt)
            )
        )
        if is_near_bottom and is_tiny_noise:
            bottom_margin_lines.append(l_txt)
            lines.pop()
        else:
            break

    top_band = img_height * 0.085
    bottom_band = img_height * 0.915

    top_margin_lines: List[str] = []
    heading_candidates: List[str] = []

    paragraphs: List[List[Tuple]] = []
    current_para: List[Tuple] = []

    for ln in lines:
        top, left, bottom, right, lh, avg_c, low_c, bp_key, l_text = ln

        # Running header / footer detection by vertical page band
        if bottom <= top_band and len(l_text) <= 80:
            top_margin_lines.append(l_text)
            continue
        if top >= bottom_band and len(l_text) <= 80:
            bottom_margin_lines.append(l_text)
            continue

        # Detect centered standalone chapter numbers or oversized headings inside body zone
        line_center = (left + right) / 2.0
        is_centered = abs(line_center - (img_width / 2.0)) <= img_width * 0.15
        is_large = lh >= median_lh * 1.32
        if len(l_text) <= 65:
            if is_large and top <= img_height * 0.65:
                heading_candidates.append(l_text)
            elif is_centered and re.match(r"^(?:\d{1,3}|[IVXLCDM]{1,6})$", l_text) and top <= img_height * 0.45:
                heading_candidates.append(l_text)

        if not current_para:
            current_para.append(ln)
            continue

        prev = current_para[-1]
        p_top, p_left, p_bottom, p_right, p_lh, _, _, p_bp, p_text = prev

        v_gap = top - p_bottom
        is_indented = (left - body_left) >= max(median_lh * 0.95, 16.0)
        prev_short = (body_right - p_right) >= max((body_right - body_left) * 0.11, median_lh * 2.0)
        prev_ends_terminal = bool(re.search(r"[\.!\?…\"”'’]$", p_text))
        prev_ends_hyphen = bool(re.search(r"[-–\xad·•\u2010\u2011]$", p_text))
        is_dialogue = l_text.startswith(("—", "- ", "– "))
        new_tess_par = (bp_key != p_bp)
        large_gap = v_gap >= median_lh * 1.15
        is_heading_line = l_text in heading_candidates or p_text in heading_candidates

        should_break = (
            is_heading_line
            or (
                not prev_ends_hyphen
                and (
                    large_gap
                    or is_indented
                    or is_dialogue
                    or (prev_short and prev_ends_terminal)
                    or (new_tess_par and (v_gap >= median_lh * 0.65 or prev_ends_terminal))
                )
            )
        )

        if should_break:
            paragraphs.append(current_para)
            current_para = [ln]
        else:
            current_para.append(ln)

    if current_para:
        paragraphs.append(current_para)

    para_texts: List[str] = []
    low_conf_indices: List[int] = []
    all_confs: List[float] = []

    for idx, p_lines in enumerate(paragraphs):
        p_text = "\n".join(ln[8] for ln in p_lines).strip()
        if not p_text:
            continue
        p_avg_conf = sum(ln[5] for ln in p_lines) / len(p_lines)
        p_low_words = sum(ln[6] for ln in p_lines)
        all_confs.append(p_avg_conf)
        if p_avg_conf < 72.0 or p_low_words >= 4:
            low_conf_indices.append(len(para_texts))
        para_texts.append(p_text)

    page_avg_conf = sum(all_confs) / len(all_confs) if all_confs else 100.0
    return OCRPageResult(
        text="\n\n".join(para_texts),
        avg_confidence=page_avg_conf,
        low_conf_paragraphs=low_conf_indices,
        top_margin_lines=top_margin_lines,
        bottom_margin_lines=bottom_margin_lines,
        heading_candidates=heading_candidates,
    )


class OCREngine:
    def __init__(
        self,
        engine: str = "auto",  # "auto", "tesseract", "easyocr"
        languages: Optional[List[str]] = None,
        use_gpu: Optional[bool] = None,
        tesseract_cmd: Optional[str] = None,
        dpi: int = 250,
        max_workers: Optional[int] = None,
    ):
        self.requested_engine = engine.lower()
        # Default to Turkish only for Tesseract (30-40% faster & higher Turkish diacritic accuracy)
        self.languages = languages or ["tr"]
        self._use_gpu = use_gpu
        self._custom_tess_cmd = tesseract_cmd
        self.default_dpi = dpi
        self.max_workers = max_workers or get_optimal_ocr_workers()
        self._reader = None
        self._cuda_available = None
        self._active_engine = None
        self._tesseract_bin: Optional[str] = None
        self._tess_lang: Optional[str] = None

        self._resolve_engine()

    def _resolve_engine(self):
        tess_bin = self._custom_tess_cmd or find_tesseract_binary()

        if self.requested_engine == "tesseract":
            if not tess_bin:
                raise RuntimeError("Tesseract OCR bulunamadı. Lütfen Tesseract 5 kurun veya 'easyocr' modunu seçin.")
            self._active_engine = "tesseract"
        elif self.requested_engine == "easyocr":
            self._active_engine = "easyocr"
        else:  # "auto"
            if tess_bin and is_tesseract_available():
                self._active_engine = "tesseract"
            else:
                self._active_engine = "easyocr"

        if self._active_engine == "tesseract":
            import pytesseract

            self._tesseract_bin = tess_bin
            pytesseract.pytesseract.tesseract_cmd = tess_bin
            tessdata = get_tessdata_dir(tess_bin)
            if tessdata:
                os.environ["TESSDATA_PREFIX"] = tessdata

            tess_langs = []
            for lang in self.languages:
                if lang in ("tr", "tur"):
                    tess_langs.append("tur")
                elif lang in ("en", "eng"):
                    tess_langs.append("eng")
                else:
                    tess_langs.append(lang)
            self._tess_lang = "+".join(dict.fromkeys(tess_langs)) if tess_langs else "tur"
            print(
                f"[OCREngine] Active Engine: Tesseract 5 "
                f"(Binary: {self._tesseract_bin}, Lang: {self._tess_lang}, Workers: {self.max_workers}, DPI: {self.default_dpi})"
            )
        else:
            print(f"[OCREngine] Active Engine: EasyOCR (Languages: {self.languages})")

    @property
    def active_engine(self) -> str:
        return self._active_engine

    @property
    def is_cuda_available(self) -> bool:
        if self._cuda_available is None:
            try:
                import torch  # type: ignore
                self._cuda_available = torch.cuda.is_available()
            except ImportError:
                self._cuda_available = False
        return self._cuda_available

    def _get_easyocr_reader(self):
        if self._reader is None:
            import easyocr  # type: ignore
            import torch  # type: ignore

            gpu_flag = self.is_cuda_available if self._use_gpu is None else self._use_gpu
            device_name = torch.cuda.get_device_name(0) if (gpu_flag and torch.cuda.is_available()) else "CPU"
            easy_langs = ["tr", "en"] if self.languages == ["tr"] else self.languages
            print(f"[OCREngine] Initializing EasyOCR (Languages: {easy_langs}, Device: {device_name})")
            self._reader = easyocr.Reader(easy_langs, gpu=gpu_flag)
        return self._reader

    def _ocr_pil_tesseract_structured(self, img) -> OCRPageResult:
        import pytesseract

        prepped = _preprocess_pil_for_ocr(img)
        data = pytesseract.image_to_data(
            prepped,
            lang=self._tess_lang,
            config="--psm 3",
            output_type=pytesseract.Output.DICT,
        )
        return _tsv_dict_to_ocr_result(data, prepped.width, prepped.height)

    def _render_page_for_ocr(self, page, dpi: int):
        import pymupdf as fitz
        from PIL import Image

        if self._active_engine == "tesseract":
            pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
            return Image.frombytes("L", [pix.width, pix.height], pix.samples)
        else:
            pix = page.get_pixmap(dpi=dpi)
            return pix

    def ocr_page_structured(self, page, dpi: Optional[int] = None) -> OCRPageResult:
        """Runs structured OCR on a single PyMuPDF page and returns text + geometry + confidence."""
        target_dpi = dpi or self.default_dpi
        rendered = self._render_page_for_ocr(page, target_dpi)
        if self._active_engine == "tesseract":
            return self._ocr_pil_tesseract_structured(rendered)
        text = self._ocr_pixmap_easyocr(rendered)
        return OCRPageResult(text=text)

    def ocr_page(self, page, dpi: Optional[int] = None) -> str:
        """Renders a PyMuPDF page and extracts Turkish text preserving reading order and paragraphs."""
        return self.ocr_page_structured(page, dpi=dpi).text

    def ocr_pages_parallel(
        self,
        doc,
        page_indices: List[int],
        dpi: Optional[int] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> Dict[int, OCRPageResult]:
        """
        Runs OCR across multiple PDF pages in memory-bounded parallel batches.
        PyMuPDF rendering stays on the main thread (thread-safe), while Tesseract subprocesses
        run concurrently across CPU cores (6x-8x faster on multi-core machines).
        """
        target_dpi = dpi or self.default_dpi
        results: Dict[int, OCRPageResult] = {}
        total = len(page_indices)
        if total == 0:
            return results

        if self._active_engine != "tesseract" or self.max_workers <= 1 or total == 1:
            for done_count, idx in enumerate(page_indices, start=1):
                results[idx] = self.ocr_page_structured(doc[idx], dpi=target_dpi)
                if progress_callback:
                    progress_callback(done_count, total)
            return results

        # Process in chunks of (workers * 2) to keep peak RAM usage low even on 1000-page books
        # Temporarily set OMP_THREAD_LIMIT=1 ONLY during Tesseract subprocess execution so PyTorch keeps all threads
        prev_omp = os.environ.get("OMP_THREAD_LIMIT")
        os.environ["OMP_THREAD_LIMIT"] = "1"
        batch_size = max(self.max_workers * 2, 4)
        completed = 0

        try:
            with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
                for start in range(0, total, batch_size):
                    chunk_indices = page_indices[start:start + batch_size]
                    rendered_batch = [
                        (idx, self._render_page_for_ocr(doc[idx], target_dpi))
                        for idx in chunk_indices
                    ]
                    future_map = {
                        executor.submit(self._ocr_pil_tesseract_structured, img): idx
                        for idx, img in rendered_batch
                    }
                    for fut in as_completed(future_map):
                        idx = future_map[fut]
                        try:
                            results[idx] = fut.result()
                        except Exception as e:
                            print(f"[OCREngine] Sayfa {idx + 1} OCR hatası: {e}")
                            results[idx] = OCRPageResult(text="")
                        completed += 1
                        if progress_callback:
                            progress_callback(completed, total)
        finally:
            if prev_omp is None:
                os.environ.pop("OMP_THREAD_LIMIT", None)
            else:
                os.environ["OMP_THREAD_LIMIT"] = prev_omp

        return results

    def _ocr_pixmap_easyocr(self, pix) -> str:
        img_np = np.frombuffer(pix.samples, dtype=np.uint8).reshape((pix.height, pix.width, pix.n))
        if pix.n == 4:
            img_np = img_np[:, :, :3]

        reader = self._get_easyocr_reader()
        results = reader.readtext(img_np, paragraph=True)
        sorted_results = sorted(results, key=lambda item: item[0][0][1])
        extracted_paragraphs = [text.strip() for _, text in sorted_results if text.strip()]
        return "\n\n".join(extracted_paragraphs)

    def ocr_image_bytes(self, image_bytes: bytes) -> str:
        """Runs OCR directly on raw image bytes."""
        import io
        from PIL import Image

        img = Image.open(io.BytesIO(image_bytes))

        if self._active_engine == "tesseract":
            import pytesseract

            prepped = _preprocess_pil_for_ocr(img)
            raw_text = pytesseract.image_to_string(prepped, lang=self._tess_lang, config="--psm 3")
            paragraphs = [p.strip() for p in raw_text.split("\n\n") if p.strip()]
            return "\n\n".join(paragraphs)
        else:
            img_np = np.array(img)
            if len(img_np.shape) == 3 and img_np.shape[2] == 4:
                img_np = img_np[:, :, :3]

            reader = self._get_easyocr_reader()
            results = reader.readtext(img_np, paragraph=True)
            sorted_results = sorted(results, key=lambda item: item[0][0][1])
            return "\n\n".join([text.strip() for _, text in sorted_results if text.strip()])
