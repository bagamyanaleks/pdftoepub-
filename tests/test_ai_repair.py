import unittest
from pdftoepub.ai_repair import (
    DEFAULT_AI_MODEL,
    score_paragraph_anomaly,
    sanitize_llm_output,
    validate_repaired_paragraph,
    AIRepairEngine,
)


class TestAIRepair(unittest.TestCase):
    def test_default_model_is_qwen3(self):
        self.assertEqual(DEFAULT_AI_MODEL, "Qwen/Qwen3-1.7B")
        engine = AIRepairEngine()
        self.assertEqual(engine.model_name, "Qwen/Qwen3-1.7B")

    def test_score_clean_paragraph(self):
        clean_text = "Bu kitap Ali ve Ayşe'nin çocukluk günlerini anlatır. Her sabah erkenden uyanır ve nehir kenarında yürürlerdi."
        score = score_paragraph_anomaly(clean_text)
        self.assertLess(score, 0.15)

    def test_score_corrupted_paragraph(self):
        corrupted_text = "Kamera yaklaştı. Falkenbu sözle uen, buna ihtiyacı ğıttan okuyorve başını kaldırıp karm wV Gözlüğünün arkasında, yanda bir çür'i^^ sayfalarını çevirirken elleri titriyordu. ^ \\~& Lowe fikrini açıkladı. \"Onu birazdo ^ İ\" ^>*-- bToland, \"Çok ilginç,\" diye cevapv %o& ^-> dövdüklerini açıklıyorlar.\" u-~°"
        score = score_paragraph_anomaly(corrupted_text)
        self.assertGreaterEqual(score, 0.20)

    def test_sanitize_strips_think_blocks_and_meta(self):
        raw = "<think>Burada OCR hatasını düzelteceğim.</think>\nOnarılmış paragraf: Kapıyı yavaşça açtı."
        self.assertEqual(sanitize_llm_output(raw), "Kapıyı yavaşça açtı.")

    def test_anti_hallucination_gates(self):
        orig = "Kat kapıyı yavaşça açtı ve karanlık koridorda ^^ yürümeye devam etti."

        # 1. Valid minimal OCR repair passes
        ok, reason = validate_repaired_paragraph(orig, "Kat kapıyı yavaşça açtı ve karanlık koridorda yürümeye devam etti.")
        self.assertTrue(ok, reason)

        # 2. CJK leakage rejected
        ok, reason = validate_repaired_paragraph(orig, "Kat kapıyı yavaşça açtı ve 黑暗 koridorda yürümeye devam etti.")
        self.assertFalse(ok)
        self.assertEqual(reason, "foreign_script_leak")

        # 3. Invented prose / rewrite rejected
        ok, reason = validate_repaired_paragraph(
            orig,
            "Dedektif hızla binadan dışarı çıktı, arabasına bindi ve yağmurun altında uzaklaştı.",
        )
        self.assertFalse(ok)

        # 4. Expansion hallucination rejected
        ok, reason = validate_repaired_paragraph(
            orig,
            orig.replace("^^", "") + " Ardından telefonunu çıkarıp polisi aradı ve yardım istedi. Her şey çok korkunçtu.",
        )
        self.assertFalse(ok)

        # 5. Invented multi-digit numbers rejected
        ok, reason = validate_repaired_paragraph(
            orig,
            "Kat kapıyı 1998 kez yavaşça açtı ve karanlık koridorda yürümeye devam etti.",
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "invented_numbers")

    def test_mock_backend_repair(self):
        engine = AIRepairEngine(backend="transformers", model_name="mock")
        self.assertIsNotNone(engine)


if __name__ == "__main__":
    unittest.main()
