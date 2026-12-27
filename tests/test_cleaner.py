"""
Unit tests for Turkish Text Cleaner, De-hyphenation, and Linguistic Normalization.
"""

import unittest
from pdftoepub.cleaner import TextCleaner


class TestTextCleaner(unittest.TestCase):
    def setUp(self):
        self.cleaner = TextCleaner()

    def test_unicode_normalization(self):
        # Combining cedilla s + ¸ should normalize to ş in NFC
        decomposed = "s\u0327emsiye"
        normalized = self.cleaner.normalize_unicode(decomposed)
        self.assertEqual(normalized, "şemsiye")

    def test_dehyphenation_normal_words(self):
        # Hyphenated word broken across line
        text = "kitapları oku-\n yan öğrenciler"
        cleaned = self.cleaner.dehyphenate(text)
        self.assertIn("okuyan", cleaned)

    def test_dehyphenation_compound_words_preserved(self):
        # Legitimate compound word should retain its hyphen
        text = "sosyo-\n ekonomik durum"
        cleaned = self.cleaner.dehyphenate(text)
        self.assertIn("sosyo-ekonomik", cleaned)

        text2 = "Türk-\n İslam düşüncesi"
        cleaned2 = self.cleaner.dehyphenate(text2)
        self.assertIn("Türk-İslam", cleaned2)

    def test_ocr_error_replacements(self):
        text = "clünya üzerinde b1r gün 1çinde yap1lan işler"
        cleaned = self.cleaner.clean_ocr_errors(text)
        self.assertIn("dünya", cleaned)
        self.assertIn("bir gün", cleaned)
        self.assertIn("içinde", cleaned)
        self.assertIn("yapılan", cleaned)

    def test_page_number_detection(self):
        self.assertTrue(self.cleaner.is_likely_page_number("42"))
        self.assertTrue(self.cleaner.is_likely_page_number("- 125 -"))
        self.assertTrue(self.cleaner.is_likely_page_number("[ 14 ]"))
        self.assertTrue(self.cleaner.is_likely_page_number("iv"))
        self.assertTrue(self.cleaner.is_likely_page_number("XII"))
        self.assertTrue(self.cleaner.is_likely_page_number("139_"))
        self.assertTrue(self.cleaner.is_likely_page_number("149 ="))
        self.assertTrue(self.cleaner.is_likely_page_number("153 _"))
        self.assertFalse(self.cleaner.is_likely_page_number("Bu bir paragraftır."))

    def test_header_footer_detection(self):
        title = "Tutsak Güneş"
        author = "Ayşe Kulin"
        self.assertTrue(self.cleaner.is_likely_header_footer("TUTSAK GÜNEŞ", book_title=title, author=author))
        self.assertTrue(self.cleaner.is_likely_header_footer("AYŞE KULİN", book_title=title, author=author))
        self.assertTrue(self.cleaner.is_likely_header_footer("128", book_title=title, author=author))
        self.assertFalse(self.cleaner.is_likely_header_footer("Güneş yavaşça batıyordu ve oda karardı.", book_title=title, author=author))

    def test_paragraph_reconstruction(self):
        lines = [
            "Birinci satır burada başlıyor",
            "ve ikinci satırla devam ediyor.",
            "",
            "- Sen kimsin? diye sordu adam.",
            "— Ben yolcuyum, dedi kadın."
        ]
        paragraphs = self.cleaner.reconstruct_paragraphs(lines)
        self.assertEqual(len(paragraphs), 3)
        self.assertEqual(paragraphs[0], "Birinci satır burada başlıyor ve ikinci satırla devam ediyor.")
        self.assertTrue(paragraphs[1].startswith("— "))
        self.assertTrue(paragraphs[2].startswith("— "))

    def test_heal_split_words(self):
        sample = "Sinek küçüktür ama mide bu landırır, kan görmeye daya namaz, yedi se kiz yaşlarında."
        healed = self.cleaner.heal_split_words(sample)
        self.assertIn("bulandırır", healed)
        self.assertIn("dayanamaz", healed)
        self.assertIn("sekiz", healed)

        sample2 = "yüzü nü görünce, Sesini yük seltti, hallede yim, maka sı, sey reltti, şaşı rarak, birleş tirdi"
        healed2 = self.cleaner.heal_split_words(sample2)
        self.assertIn("yüzünü", healed2)
        self.assertIn("yükseltti", healed2)
        self.assertIn("halledeyim", healed2)
        self.assertIn("makası", healed2)
        self.assertIn("seyreltti", healed2)
        self.assertIn("şaşırarak", healed2)
        self.assertIn("birleştirdi", healed2)

    def test_publisher_font_corruptions(self):
        # 'Đdı -> "Adı
        t1 = "'Đdı ne bu arkadaşın?\" diye sordu."
        c1 = self.cleaner.clean_ocr_errors(t1)
        self.assertIn('"Adı', c1)

        # O kadar ını? -> O kadar mı?
        t2 = "O kadar ını? Soyadı yok mu?"
        c2 = self.cleaner.clean_ocr_errors(t2)
        self.assertIn("O kadar mı?", c2)

        # M k; > a as. -> Makas?
        t3 = '"M k; >" a as.'
        c3 = self.cleaner.clean_ocr_errors(t3)
        self.assertIn('"Makas?"', c3)

        # k, , çı ar. -> çıkar.
        t4 = "belki içinden bir plaster k, , çı ar."
        c4 = self.cleaner.clean_ocr_errors(t4)
        self.assertIn("çıkar.", c4)

    def test_circumflex_dehyphenation_and_em_dash_preservation(self):
        # Circumflex vowels (â, î, û) must dehyphenate cleanly
        self.assertEqual(self.cleaner.dehyphenate("antikacı dükkâ-\nnı"), "antikacı dükkânı")
        self.assertEqual(self.cleaner.dehyphenate("Kâ-\nğıt kalem"), "Kâğıt kalem")
        self.assertEqual(self.cleaner.dehyphenate("dükkâ- nı"), "dükkânı")
        # Em-dashes in Turkish prose must NEVER be glued together
        em = "sonra —yani mesele yansıdığında— herkes sustu"
        self.assertEqual(self.cleaner.dehyphenate(em), em)
        self.assertEqual(self.cleaner.heal_split_words(em), em)

    def test_safe_turkish_and_english_preservation(self):
        # Must NOT corrupt valid English words, numbered lists, or proper noun commas
        sample = "Claire ve Felix club kapısında geldi, Roma'da A sınıfı 2) ikinci madde (ne?) dedi."
        cleaned = self.cleaner.clean_ocr_errors(sample)
        cleaned = self.cleaner.heal_split_words(cleaned)
        self.assertIn("Claire", cleaned)
        self.assertIn("Felix", cleaned)
        self.assertIn("club", cleaned)
        self.assertIn("geldi, Roma'da", cleaned)
        self.assertIn("A sınıfı", cleaned)
        self.assertIn("2)", cleaned)
        self.assertIn("(ne?)", cleaned)

    def test_turkish_ocr_ii_and_repeated_headers(self):
        self.assertIn("Roma'dan", self.cleaner.clean_ocr_errors("Roma'daıı"))
        self.assertIn("Ayrıca", self.cleaner.clean_ocr_errors("Aynca"))
        self.assertIn("kâğıt", self.cleaner.clean_ocr_errors("kâgit"))
        self.cleaner.learn_repeated_headers([["Ateşin Şarkısı"], ["Tess Gerritsen"]] * 10, total_pages=20)
        self.assertTrue(self.cleaner.is_likely_header_footer("Ateşin Şarkısı"))
        self.assertTrue(self.cleaner.is_likely_header_footer("Test Gerrltsen"))
        self.assertFalse(self.cleaner.is_likely_header_footer("Ateşin şarkısı odada yankılanmaya başladı."))

    def test_turkish_asterisk_footnotes_and_apostrophe_digits(self):
        raw = (
            "Yerel bıçak ve silah kulübünün kı-\n"
            "----------\n"
            "*Kimliği belirsiz kadın. (ç.n.)\n"
            "7"
        )
        body, fns = self.cleaner.extract_page_footnotes(raw)
        self.assertEqual(body.strip(), "Yerel bıçak ve silah kulübünün kı-")
        self.assertEqual(fns, ["Kimliği belirsiz kadın. (ç.n.)"])

        raw2 = "Metin satırı.\n* İlk kez 1957 'de gösterime giren bir film. (ç.n.)\n76"
        body2, fns2 = self.cleaner.extract_page_footnotes(raw2)
        self.assertEqual(body2.strip(), "Metin satırı.")
        self.assertEqual(fns2, ["İlk kez 1957'de gösterime giren bir film. (ç.n.)"])

    def test_turkish_ordinal_chapters_and_junk_outline_rejection(self):
        from pdftoepub.structure import StructureDetector, is_junk_outline_title

        sd = StructureDetector()
        # Turkish 'İ' and ordinals > 10
        for heading in [
            "Birinci Bölüm",
            "İkinci Bölüm",
            "Onuncu Bölüm",
            "On Birinci Bölüm",
            "On İkinci Bölüm",
            "On Beşinci Bölüm",
            "Yirmi Üçüncü Bölüm",
        ]:
            self.assertTrue(sd.is_chapter_heading(heading), f"Failed to detect heading: {heading}")

        # Junk scanner bookmark rejection
        self.assertTrue(is_junk_outline_title("IMG_20200930_0003_1L"))
        self.assertTrue(is_junk_outline_title("Boş Sayfa"))
        self.assertTrue(is_junk_outline_title("Page 12"))
        self.assertFalse(is_junk_outline_title("Birinci Bölüm"))

        class _FakeDoc:
            def __init__(self, toc, n_pages):
                self._toc = toc
                self._n = n_pages
            def get_toc(self):
                return self._toc
            def __len__(self):
                return self._n

        scanner_doc = _FakeDoc(
            [[1, f"IMG_20200930_{i:04d}_1L", i] for i in range(1, 51)],
            n_pages=50,
        )
        self.assertEqual(sd.extract_pdf_outline(scanner_doc), {})

        valid_doc = _FakeDoc(
            [[1, "Birinci Bölüm", 8], [1, "İkinci Bölüm", 26], [1, "Üçüncü Bölüm", 42]],
            n_pages=100,
        )
        self.assertEqual(sd.extract_pdf_outline(valid_doc), {8: "Birinci Bölüm", 26: "İkinci Bölüm", 42: "Üçüncü Bölüm"})


if __name__ == "__main__":
    unittest.main()
