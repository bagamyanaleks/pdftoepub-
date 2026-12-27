"""
AI-Assisted In-Painting & Deep Literary Text Repair Module.
Uses lightweight local LLMs (default: Qwen/Qwen3-1.7B with thinking disabled via cached
Transformers or local Ollama) to reconstruct heavily corrupted, physically cropped, or
low-confidence OCR paragraphs with strict anti-hallucination verification guardrails.
"""

import re
import os
import json
import urllib.request
from difflib import SequenceMatcher
from typing import List, Tuple, Optional, Dict, Any, Set


DEFAULT_AI_MODEL = "Qwen/Qwen3-1.7B"

# Global in-process cache so local models are loaded once and reused across jobs
_MODEL_CACHE: Dict[str, Tuple[Any, Any, str]] = {}

# Pre-compiled regexes for anti-hallucination & output sanitization
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_META_PREFIX_RE = re.compile(
    r"^(?:Onarılmış\s+paragraf|Düzeltilmiş\s+(?:metin|paragraf)|İşte\s+(?:düzeltilmiş|onarılmış|düzeltme)|"
    r"Elbette[,!:\s]*|Tabii[,!:\s]*|Not\s*:|Açıklama\s*:|Here\s+is)[\s:\-]*",
    re.IGNORECASE,
)
_FOREIGN_SCRIPT_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\u3040-\u30ff\uac00-\ud7af\u0400-\u04ff\u0600-\u06ff]")
_MULTI_DIGIT_RE = re.compile(r"\b\d{2,}\b")
_CLEAN_NOISE_FOR_SIM_RE = re.compile(r"[\^~°%&_\\/<>\*]+")

# Pre-compiled regex patterns indicating severe physical scan defects or printer noise
# (Carefully excludes normal em-dashes '—' and single hyphens)
_ANOMALY_PATTERNS = [
    re.compile(r"[\^~°%&_>\\\*]{2,}"),                                # Clustered noise symbols (^>*, ~&, %o&)
    re.compile(r"\b[a-zA-ZçğıöşüÇĞİÖŞÜâîûÂÎÛ]{2,}\s+[\^~°%&_>\*]+"),  # Word followed by trailing noise symbol
    re.compile(r"[\^~°%&_>\*]+\s+[a-zA-ZçğıöşüÇĞİÖŞÜâîûÂÎÛ]{1,3}\b"),  # Stray noise preceding fragment
    re.compile(r"\bcevap\s*v\b"),                                     # Truncated common verbs
    re.compile(r"\bbiraz\s*do\b"),                                    # Truncated words
    re.compile(r"\bçür['’]i"),                                        # Severely fragmented words
    re.compile(r"_\s*,\s*ur\b"),                                      # Bottom margin tear artifacts
    re.compile(r"\b[a-zA-ZçğıöşüÇĞİÖŞÜ]{2,}F,\s*ğimi\b"),             # Broken syllables across tears
]

_NOISE_CHARS_RE = re.compile(r"[\^~°%&_\\/<>]")
_LETTERS_RE = re.compile(r"[a-zA-ZçğıöşüÇĞİÖŞÜâîûÂÎÛ]")
_FRAGMENTS_RE = re.compile(r"(?<=\s)[b-df-hj-np-tv-zB-DF-HJ-NP-TV-Z]{1,2}(?=[\s\.,;\?!]|$)")
_GARBLED_INTERNAL_RE = re.compile(
    r"\b(?!iPhone|iPad|iOS|Mc[A-Z]|Mac[A-Z])[a-zçğıöşüâîû]{2,}[A-ZÇĞİÖŞÜ0-9][a-zçğıöşüâîû]{1,}\b"
)


def is_ollama_available(api_base: str = "http://localhost:11434") -> bool:
    """Checks quickly (<0.8s) if a local Ollama server is running."""
    base = api_base.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    try:
        req = urllib.request.Request(f"{base}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=0.8) as resp:
            return resp.status == 200
    except Exception:
        return False


def list_ollama_models(api_base: str = "http://localhost:11434") -> List[str]:
    """Lists locally installed Ollama models."""
    base = api_base.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    try:
        req = urllib.request.Request(f"{base}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return [m.get("name", "") for m in data.get("models", []) if m.get("name")]
    except Exception:
        return []


def score_paragraph_anomaly(paragraph: str, ocr_confidence: Optional[float] = None) -> float:
    """
    Computes a corruption / anomaly score for a given paragraph (0.0 to 1.0+).
    High scores (>= 0.20) indicate severe physical scan defects or heavy OCR noise.
    Optionally incorporates Tesseract paragraph confidence.
    """
    if not paragraph or len(paragraph.strip()) < 20:
        return 0.0

    s = paragraph.strip()
    score = 0.0

    # 1. Match specific severe noise patterns
    for pat in _ANOMALY_PATTERNS:
        matches = pat.findall(s)
        if matches:
            score += len(matches) * 0.15

    # 2. Count exotic noise symbols relative to letters
    noise_chars = len(_NOISE_CHARS_RE.findall(s))
    letters = len(_LETTERS_RE.findall(s))
    if letters > 0:
        score += (noise_chars / letters) * 2.0

    # 3. Fragmented single/double consonant tokens surrounded by spaces/punctuation
    fragments = len(_FRAGMENTS_RE.findall(s))
    if fragments >= 3:
        score += fragments * 0.05

    # 4. Internal uppercase / digits inside Turkish words (strong OCR garble indicator)
    garbled_tokens = len(_GARBLED_INTERNAL_RE.findall(s))
    if garbled_tokens >= 2:
        score += garbled_tokens * 0.08

    # 5. Optional Tesseract low-confidence boost
    if ocr_confidence is not None and ocr_confidence < 68.0:
        score += 0.12

    return score


def sanitize_llm_output(raw_output: str) -> str:
    """Strips Qwen3 <think> blocks, meta-prefixes, and outer markdown/quote wrappers."""
    if not raw_output:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", raw_output).strip()
    # Strip unclosed <think> if max_new_tokens truncated mid-thought
    if "<think>" in cleaned.lower():
        cleaned = re.sub(r"<think>.*$", "", cleaned, flags=re.DOTALL | re.IGNORECASE).strip()
    cleaned = _META_PREFIX_RE.sub("", cleaned).strip()
    # Only strip outer triple backticks or unmatched wrapping quotes added by the LLM
    if cleaned.startswith("```") and cleaned.endswith("```"):
        cleaned = cleaned.strip("`").strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "`"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def validate_repaired_paragraph(original: str, repaired: str) -> Tuple[bool, str]:
    """
    Strict 7-layer anti-hallucination validator for LLM paragraph repairs.
    Returns (is_valid, reason). If False, caller MUST keep the original paragraph.
    """
    orig = (original or "").strip()
    rep = (repaired or "").strip()

    if not rep:
        return False, "empty_output"

    # 1. Reject chatty / refusal / meta-commentary responses
    if re.match(
        r"^(?:üzgünüm|maalesef|bu\s+metin|bu\s+paragraf|hata\s+bulunmamaktadır|düzeltme\s+gerekmiyor|sorry|i\s+cannot)",
        rep,
        re.IGNORECASE,
    ):
        return False, "meta_commentary"

    # 2. Reject leaked foreign scripts (CJK/Cyrillic/Arabic) absent from original
    if _FOREIGN_SCRIPT_RE.search(rep) and not _FOREIGN_SCRIPT_RE.search(orig):
        return False, "foreign_script_leak"

    # 3. Tight character-length ratio guardrail (blocks truncation and invented text)
    char_ratio = len(rep) / max(1, len(orig))
    min_ratio = 0.65 if len(orig) < 80 else 0.72
    max_ratio = 1.32 if len(orig) < 80 else 1.28
    if not (min_ratio <= char_ratio <= max_ratio):
        return False, f"length_ratio_out_of_bounds:{char_ratio:.2f}"

    # 4. Word-count stability guardrail
    orig_words = re.findall(r"[A-Za-zçğıöşüÇĞİÖŞÜâîûÂÎÛ0-9]+", orig)
    rep_words = re.findall(r"[A-Za-zçğıöşüÇĞİÖŞÜâîûÂÎÛ0-9]+", rep)
    if len(orig_words) >= 6:
        word_ratio = len(rep_words) / max(1, len(orig_words))
        if not (0.72 <= word_ratio <= 1.28):
            return False, f"word_ratio_out_of_bounds:{word_ratio:.2f}"

    # 5. High textual similarity floor (prevents rewriting/paraphrasing/hallucinating new prose)
    orig_norm = re.sub(r"\s+", " ", _CLEAN_NOISE_FOR_SIM_RE.sub("", orig)).lower().strip()
    rep_norm = re.sub(r"\s+", " ", rep).lower().strip()
    sim = SequenceMatcher(None, orig_norm, rep_norm).ratio()
    if sim < 0.68:
        return False, f"low_similarity:{sim:.2f}"

    # 6. Prevent inventing brand-new multi-digit numbers not present in the source paragraph
    orig_nums = set(_MULTI_DIGIT_RE.findall(orig))
    rep_nums = set(_MULTI_DIGIT_RE.findall(rep))
    if rep_nums - orig_nums:
        return False, "invented_numbers"

    # 7. Never accept an output that is noisier than the input
    if score_paragraph_anomaly(rep) > score_paragraph_anomaly(orig) + 0.05:
        return False, "higher_anomaly_score"

    return True, "ok"


class AIRepairEngine:
    """
    Selective Local AI Repair Engine for damaged book paragraphs.
    Supports cached Transformers (auto GPU fp16/bf16 or optimized CPU) and local Ollama.
    Default model: Qwen/Qwen3-1.7B with non-thinking greedy decoding & strict anti-hallucination gates.
    """

    def __init__(
        self,
        enabled: bool = False,
        backend: str = "transformers",  # "transformers", "openai_compatible", "ollama"
        model_name: str = DEFAULT_AI_MODEL,
        api_base: str = "http://localhost:11434/v1",
        api_key: str = "ollama",
        temperature: float = 0.0,
        anomaly_threshold: float = 0.22,
        max_cpu_repairs: int = 40,
    ):
        self.enabled = enabled
        self.backend = backend
        self.model_name = model_name
        self.api_base = api_base
        self.api_key = api_key
        self.temperature = temperature
        self.anomaly_threshold = anomaly_threshold
        self.max_cpu_repairs = max_cpu_repairs

        self._tokenizer = None
        self._model = None
        self._device = "cpu"

    def _init_local_transformers(self):
        """Lazy-loads and caches the local HuggingFace model (auto GPU if CUDA is available)."""
        if self._model is not None:
            return

        if self.model_name in _MODEL_CACHE:
            self._tokenizer, self._model, self._device = _MODEL_CACHE[self.model_name]
            return

        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        use_cuda = torch.cuda.is_available()
        device = "cuda" if use_cuda else "cpu"

        if use_cuda:
            dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        else:
            # Cap CPU threads to avoid starving the OS while keeping fast matrix multiplication
            torch.set_num_threads(min(8, max(2, (os.cpu_count() or 4) // 2)))
            dtype = torch.bfloat16 if hasattr(torch, "bfloat16") else torch.float32

        print(f"[AIRepair] Local model yükleniyor: {self.model_name} (Cihaz: {device}, dtype: {dtype})...")
        tokenizer = AutoTokenizer.from_pretrained(self.model_name)
        model = AutoModelForCausalLM.from_pretrained(
            self.model_name,
            dtype=dtype,
            low_cpu_mem_usage=True,
        )
        model.to(device)
        model.eval()

        _MODEL_CACHE[self.model_name] = (tokenizer, model, device)
        self._tokenizer, self._model, self._device = tokenizer, model, device
        print(f"[AIRepair] Model belleğe alındı ({device}).")

    def repair_paragraph(self, paragraph: str, context_before: str = "", context_after: str = "") -> str:
        """
        Repairs an isolated corrupted paragraph using deterministic contextual literary in-painting.
        """
        if not self.enabled or not paragraph.strip():
            return paragraph

        system_prompt = (
            "Sen yalnızca OCR tarama hatalarını düzelten titiz bir Türkçe düzeltmensin.\n"
            "KESİN KURALLAR:\n"
            "1. YALNIZCA tarama sembollerini (^, ~, %, &, *) sil, kırık/birleşik harfleri ve bariz OCR yazım hatalarını düzelt.\n"
            "   Örnek: 'mırıl&dandı' -> 'mırıldandı', 'getiri1miş' -> 'getirilmiş', '%& Ahmet' -> 'Ahmet', 'okuyorve' -> 'okuyor ve'.\n"
            "2. Yazarın cümlelerini ASLA yeniden yazma, özetleme, kısaltma veya yeni kelime/cümle uydurma.\n"
            "3. Özel isimleri, yer adlarını, sayıları ve anlamlı kelimeleri olduğu gibi koru.\n"
            "4. Yorum, not veya başlık ekleme; YALNIZCA onarılmış Türkçe paragrafı döndür."
        )

        # Keep context compact so prefill latency stays minimal on local hardware
        ctx_b = context_before[-180:].strip() if context_before else ""
        ctx_a = context_after[:180].strip() if context_after else ""

        user_content = ""
        if ctx_b:
            user_content += f"Önceki bağlam (değiştirme):\n{ctx_b}\n\n"
        user_content += f"Onarılacak hasarlı paragraf:\n{paragraph}\n\n"
        if ctx_a:
            user_content += f"Sonraki bağlam (değiştirme):\n{ctx_a}\n\n"
        user_content += "Yalnızca onarılmış paragraf:"

        try:
            if self.backend == "transformers":
                import torch

                self._init_local_transformers()
                messages = [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ]
                # Explicitly disable Qwen3 thinking mode for fast, deterministic, non-hallucinatory edits
                try:
                    text = self._tokenizer.apply_chat_template(
                        messages,
                        tokenize=False,
                        add_generation_prompt=True,
                        enable_thinking=False,
                    )
                except TypeError:
                    text = self._tokenizer.apply_chat_template(
                        messages,
                        tokenize=False,
                        add_generation_prompt=True,
                    )

                model_inputs = self._tokenizer([text], return_tensors="pt").to(self._device)

                # Tight token ceiling prevents runaway generation or invented sentences
                para_token_len = len(self._tokenizer.encode(paragraph, add_special_tokens=False))
                max_new_tokens = max(32, min(int(para_token_len * 1.25) + 20, 480))

                gen_kwargs: Dict[str, Any] = {
                    "max_new_tokens": max_new_tokens,
                    "do_sample": False,
                    "repetition_penalty": 1.05,
                    "pad_token_id": self._tokenizer.eos_token_id,
                }
                # Clear sampling defaults on model.generation_config when greedy decoding
                if getattr(self._model, "generation_config", None) is not None:
                    self._model.generation_config.temperature = None
                    self._model.generation_config.top_p = None
                    self._model.generation_config.top_k = None

                with torch.inference_mode():
                    generated_ids = self._model.generate(**model_inputs, **gen_kwargs)

                trimmed = [
                    output_ids[len(input_ids):]
                    for input_ids, output_ids in zip(model_inputs.input_ids, generated_ids)
                ]
                raw_repaired = self._tokenizer.batch_decode(trimmed, skip_special_tokens=True)[0]

            elif self.backend in ("openai_compatible", "ollama"):
                approx_tokens = max(48, min(int(len(paragraph) / 2.6) + 32, 512))
                payload: Dict[str, Any] = {
                    "model": self.model_name,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_content},
                    ],
                    "temperature": 0.0,
                    "max_tokens": approx_tokens,
                }
                if self.backend == "ollama":
                    payload["think"] = False
                req = urllib.request.Request(
                    f"{self.api_base.rstrip('/')}/chat/completions",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
                )
                with urllib.request.urlopen(req, timeout=30) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    raw_repaired = data["choices"][0]["message"]["content"]
            else:
                return paragraph

            repaired = sanitize_llm_output(raw_repaired)
            is_valid, reason = validate_repaired_paragraph(paragraph, repaired)
            if is_valid:
                return repaired
            print(f"[AIRepair] Halüsinasyon/sapma engellendi ({reason}), orijinal paragraf korundu.")
            return paragraph

        except Exception as e:
            print(f"[AIRepair] Paragraf onarımında hata oluştu ({e}), orijinal metin korunuyor.")
            return paragraph

    def repair_full_text(
        self,
        text: str,
        low_conf_indices: Optional[Set[int]] = None,
        repairs_done_so_far: int = 0,
    ) -> Tuple[str, int]:
        """
        Scans all paragraphs in text, identifies damaged ones, and repairs them selectively.
        Returns (repaired_text, repair_count).
        """
        if not self.enabled or not text:
            return text, 0

        # Protect CPU-only runs from stalling on extremely noisy books
        is_cpu_transformers = (self.backend == "transformers" and self._device == "cpu")
        if is_cpu_transformers and repairs_done_so_far >= self.max_cpu_repairs:
            return text, 0

        paragraphs = text.split("\n\n")
        repaired_paragraphs = []
        repair_count = 0
        low_conf_set = low_conf_indices or set()

        for idx, p in enumerate(paragraphs):
            if is_cpu_transformers and (repairs_done_so_far + repair_count) >= self.max_cpu_repairs:
                repaired_paragraphs.append(p)
                continue

            ocr_conf = 60.0 if idx in low_conf_set else None
            score = score_paragraph_anomaly(p, ocr_confidence=ocr_conf)
            if score >= self.anomaly_threshold:
                ctx_before = paragraphs[idx - 1] if idx > 0 else ""
                ctx_after = paragraphs[idx + 1] if idx < len(paragraphs) - 1 else ""

                print(f"[AIRepair] Hasarlı paragraf tespit edildi (Skor: {score:.2f}). AI Onarımı başlatılıyor...")
                repaired_p = self.repair_paragraph(p, context_before=ctx_before, context_after=ctx_after)
                # Refresh device status after lazy init
                is_cpu_transformers = (self.backend == "transformers" and self._device == "cpu")
                repaired_paragraphs.append(repaired_p)
                repair_count += 1
            else:
                repaired_paragraphs.append(p)

        return "\n\n".join(repaired_paragraphs), repair_count
