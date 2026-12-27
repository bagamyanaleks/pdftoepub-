"""
AI-Assisted In-Painting & Deep Literary Text Repair Module.
Uses lightweight local LLMs (Qwen 2.5 via cached Transformers or local Ollama)
to reconstruct heavily corrupted, physically cropped, or low-confidence OCR paragraphs.
"""

import re
import os
import json
import urllib.request
from typing import List, Tuple, Optional, Dict, Any, Set


# Global in-process cache so local models are loaded once and reused across jobs
_MODEL_CACHE: Dict[str, Tuple[Any, Any, str]] = {}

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


class AIRepairEngine:
    """
    Selective Local AI Repair Engine for damaged book paragraphs.
    Supports cached Transformers (auto GPU fp16/bf16 or optimized CPU) and local Ollama.
    Only invokes the LLM on genuinely damaged paragraphs with strict token & length guardrails.
    """

    def __init__(
        self,
        enabled: bool = False,
        backend: str = "transformers",  # "transformers", "openai_compatible", "ollama"
        model_name: str = "Qwen/Qwen2.5-1.5B-Instruct",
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
            "Sen uzman bir Türk dili ve kitap editörüsün. "
            "Sana taranmış bir romandan alınan ve OCR/tarama hataları içeren bir paragraf verilecek.\n"
            "GÖREVİN:\n"
            "1. Anlamsız tarama sembollerini ve bozuk OCR karakterlerini temizle.\n"
            "2. Türkçe imla, noktalama ve eksik/yanlış okunmuş harfleri bağlama uygun düzelt.\n"
            "3. Yazarın üslubunu, cümle yapısını, olayları ve karakter isimlerini ASLA değiştirme veya özetleme.\n"
            "4. Açıklama ya da yorum ekleme; YALNIZCA onarılmış Türkçe paragrafı döndür."
        )

        # Keep context compact so prefill latency stays minimal on local hardware
        ctx_b = context_before[-220:].strip() if context_before else ""
        ctx_a = context_after[:220].strip() if context_after else ""

        user_content = ""
        if ctx_b:
            user_content += f"Önceki bağlam:\n\"{ctx_b}\"\n\n"
        user_content += f"Hasarlı paragraf:\n\"{paragraph}\"\n\n"
        if ctx_a:
            user_content += f"Sonraki bağlam:\n\"{ctx_a}\"\n\n"
        user_content += "Onarılmış paragraf:"

        try:
            if self.backend == "transformers":
                import torch

                self._init_local_transformers()
                messages = [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ]
                text = self._tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
                model_inputs = self._tokenizer([text], return_tensors="pt").to(self._device)

                # Accurate token-based ceiling (NOT character count!) to prevent slow runaway generation
                para_token_len = len(self._tokenizer.encode(paragraph, add_special_tokens=False))
                max_new_tokens = max(48, min(int(para_token_len * 1.35) + 32, 512))

                gen_kwargs: Dict[str, Any] = {
                    "max_new_tokens": max_new_tokens,
                    "do_sample": False,
                    "repetition_penalty": 1.12,
                    "pad_token_id": self._tokenizer.eos_token_id,
                }

                with torch.inference_mode():
                    generated_ids = self._model.generate(**model_inputs, **gen_kwargs)

                trimmed = [
                    output_ids[len(input_ids):]
                    for input_ids, output_ids in zip(model_inputs.input_ids, generated_ids)
                ]
                repaired = self._tokenizer.batch_decode(trimmed, skip_special_tokens=True)[0].strip()

            elif self.backend in ("openai_compatible", "ollama"):
                approx_tokens = max(48, min(int(len(paragraph) / 2.5) + 48, 600))
                payload = {
                    "model": self.model_name,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_content},
                    ],
                    "temperature": 0.1,
                    "max_tokens": approx_tokens,
                }
                req = urllib.request.Request(
                    f"{self.api_base.rstrip('/')}/chat/completions",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
                )
                with urllib.request.urlopen(req, timeout=30) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    repaired = data["choices"][0]["message"]["content"].strip()
            else:
                return paragraph

            # Guardrails: strip any meta prefixes
            repaired = re.sub(
                r"^(?:Onarılmış\s+paragraf|Düzeltilmiş\s+metin|İşte\s+düzeltme)[\s:]*",
                "",
                repaired,
                flags=re.IGNORECASE,
            )
            repaired = repaired.strip('"`\n ')

            # Validation: Length should stay faithfully close to original (0.6x .. 1.45x)
            ratio = len(repaired) / max(1, len(paragraph))
            if 0.60 <= ratio <= 1.45:
                return repaired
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
