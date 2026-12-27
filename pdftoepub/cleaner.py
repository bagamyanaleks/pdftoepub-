"""
Text cleaner and Turkish linguistic post-processor for PDF to EPUB/AZW3 conversion.
Handles de-hyphenation (including circumflex vowels âîû), book-wide running header/footer removal,
Turkish diacritics & orthography fixes, OCR error correction, dialogue formatting,
and geometry-aware paragraph reconstruction with pre-compiled regexes for speed.
"""

import re
import unicodedata
from difflib import SequenceMatcher
from typing import List, Dict, Optional, Tuple, Set, Pattern


# Turkish alphabet classes including circumflex vowels (â, î, û)
_TR_L = "a-zçğıöşüâîû"
_TR_U = "A-ZÇĞİÖŞÜÂÎÛ"
_TR_A = _TR_L + _TR_U


def turkish_lower(s: str) -> str:
    """Correct Turkish lowercase conversion (maps 'İ' -> 'i', 'I' -> 'ı' without combining dot artifacts)."""
    if not s:
        return ""
    return s.replace("İ", "i").replace("I", "ı").lower().replace("i\u0307", "i").replace("ı\u0307", "i")


def turkish_upper(s: str) -> str:
    """Correct Turkish uppercase conversion (maps 'i' -> 'İ', 'ı' -> 'I')."""
    if not s:
        return ""
    return s.replace("i", "İ").replace("ı", "I").upper()


def _ascii_fuzzy(s: str) -> str:
    """Normalizes Turkish/Latin text to lowercase ASCII alphanumerics for fuzzy header matching."""
    table = str.maketrans({
        'ç': 'c', 'Ç': 'c', 'ğ': 'g', 'Ğ': 'g',
        'ı': 'i', 'I': 'i', 'İ': 'i', 'i': 'i',
        'ö': 'o', 'Ö': 'o', 'ş': 's', 'Ş': 's',
        'ü': 'u', 'Ü': 'u', 'â': 'a', 'Â': 'a',
        'î': 'i', 'Î': 'i', 'û': 'u', 'Û': 'u',
    })
    return re.sub(r"[^a-z0-9]", "", s.translate(table).lower())


# Common Turkish abbreviations where period before lowercase is expected
TURKISH_ABBREVIATIONS = {
    "vb", "vs", "bkz", "dr", "prof", "doç", "yrd", "av", "sn", "st", "jr", "sr",
    "mr", "mrs", "ms", "sf", "s", "no", "mad", "cad", "sok", "apt", "bl", "böl",
    "cm", "mm", "km", "kg", "gr", "mg", "ml", "lt", "dk", "sa", "yy", "örn", "ör",
    "krş", "çev", "haz", "der", "ed", "yay", "mah", "bul", "ltd", "şti", "inc", "co",
    "hz", "alb", "yzb", "bnb", "org", "gen", "uzm", "müh", "mim"
}


# Publisher font encoding mapping for corrupted Ethiopic glyphs (\u12e3 to \u130d)
ETHIOPIC_PDF_CHAR_MAP = {
    '\u12e3': 'ı', '\u12e4': 'e', '\u12e5': 't', '\u12e6': 'm', '\u12e7': 'ğ', '\u12e8': 'e',
    '\u12e9': "'", '\u12ea': 'r', '\u12eb': 'k', '\u12ec': 'e', '\u12ed': 'r', '\u12ee': 'y',
    '\u12ef': 'r', '\u12f0': 'ğ', '\u12f1': 'd', '\u12f2': 's', '\u12f3': 'n', '\u12f4': 'i',
    '\u12f5': 'a', '\u12f6': 'u', '\u12f7': 't', '\u12f8': 'e', '\u12f9': 'e', '\u12fa': 'e',
    '\u12fb': 'ş', '\u12fc': 's', '\u12fd': 'm', '\u12fe': 'r', '\u12ff': 'nd', '\u1300': 'z',
    '\u1301': 'ğil', '\u1302': 'r', '\u1303': ',"', '\u1304': 'ü', '\u1305': 'z', '\u1306': 'k',
    '\u1307': 'k', '\u1308': 't', '\u1309': 'a', '\u130a': 'a', '\u130b': 'y', '\u130c': 'k',
    '\u130d': 'e'
}
_ETHIOPIC_TRANS = str.maketrans(ETHIOPIC_PDF_CHAR_MAP)


# Pre-compiled Turkish OCR replacement rules
_RAW_OCR_REPLACEMENTS: List[Tuple[str, str]] = [
    # Ligatures
    (r"\ufb01", "fi"),
    (r"\ufb02", "fl"),
    (r"\ufb00", "ff"),
    (r"\ufb03", "ffi"),
    (r"\ufb04", "ffl"),

    # Numbers and symbols misread for whole common Turkish words
    (r"\bb[1ı]r\b", "bir"),
    (r"\b1le\b", "ile"),
    (r"\b1ç[1ı]n\b", "için"),
    (r"\b1çin\b", "için"),
    (r"\bıle\b", "ile"),
    (r"\bg[1ı]b[1ı]\b", "gibi"),
    (r"\byada\b", "ya da"),

    # High-confidence Turkish OCR orthography & diacritic repairs (zero false positives)
    (r"\bAynca\b", "Ayrıca"),
    (r"\baynca\b", "ayrıca"),
    (r"\bArtik\b", "Artık"),
    (r"\bartik\b", "artık"),
    (r"\bKâgit\b", "Kâğıt"),
    (r"\bkâgit\b", "kâğıt"),
    (r"\bkağit\b", "kâğıt"),
    (r"\bKskiden\b", "Eskiden"),
    (r"\bkskiden\b", "eskiden"),
    (r"\bkörkuyorum\b", "korkuyorum"),
    (r"\bbakmamısim\b", "bakmamışım"),
    (r"\bmatemadksiz\b", "matematiksiz"),
    (r"\btetikJemiş\b", "tetiklemiş"),
    (r"\bfisıltı\b", "fısıltı"),
    (r"\bfisilti\b", "fısıltı"),
    (r"\bcilderin\b", "ciltlerin"),

    # Middle dots and bullets appearing as dirt inside or around words
    (rf"(?<=[{_TR_A}])[ \t]*[·•][ \t]*(?=[{_TR_A}])", ""),
    (rf"[·•]\s*([{_TR_A}]+)", r"\1"),

    # In-word periods from dust/scan noise (skip URLs & domains)
    (rf"(?<!www)(?<=[{_TR_A}]{{2}})\.(?=[{_TR_L}]{{2,}}\b)(?!com\b|org\b|net\b|edu\b|gov\b|tr\b)", ""),

    # Double/stray quotes inside words (e.g. 'dünya"y"ıgözlerimizin' -> 'dünyayı gözlerimizin')
    (rf'([{_TR_A}])["”\']([{_TR_A}])["”\']([{_TR_A}])\s*', r'\1\2\3 '),
    (rf'(?<=[{_TR_L}])"(?=[{_TR_L}])', ""),
    (rf'\b[1ı]{{2}}(?=[{_TR_U}])', '"'),

    # Ampersand misrecognitions inside words & standard expressions
    (r"\bbu\s+ar&\s+da\s+da\b", "bu arada da"),
    (r"\bar&\s+da\s+da\b", "arada da"),
    (r"\bar&\s+da\b", "arada"),
    (r"\bd&vam\b", "devam"),
    (r"\bOys&\b", "Oysa"),
    (r"\boyn&\b", "oyna"),
    (rf"([{_TR_A}])&([{_TR_A}])", r"\1a\2"),

    # Digit '7' misread for question mark '?'
    (r"(\b(?:mı|mi|mu|mü|misin|misiniz|musun|musunuz|miydi|mıydı|miymiş|mıymış|miyim|mıyım))7\b", r"\1?"),
    (rf"([{_TR_A}]{{3,}})7\b(?=[\s\"”'\)—\.\?!]|$)", r"\1?"),
    (r"(\bm[ıi]|\bmu|\bmü):(?=\?)", r"\1"),
    (r":+\?", "?"),

    # Safe 'cl' -> 'd' ONLY when unmistakably Turkish (never corrupting club, classic, Claire, clinic)
    (r"\bcl([üöışğç][a-zçğıöşüâîû]+)", r"d\1"),
    (r"\bcl(ar|aha|emiştim|oktor|ışarı|ur[a-zçğıöşü]*|oğru[a-zçğıöşü]*)\b", r"d\1"),
    (r"\b[ı1]([aeiouöüAEIİOUÖÜ][a-zçğıöşü]{2,})\b", r"\1"),
    (r"\b1([a-zçğıöşü]{2,})", r"i\1"),
    (rf"([{_TR_L}])1([{_TR_L}])", r"\1ı\2"),

    # Specific legacy OCR corruptions preserved for compatibility
    (r"\bOscar\s+[ıIİi1]?[lL]ew[li]s\b", "Oscar Lewis"),
    (r"\b[ıIİi1][lL]ew[li]s\b", "Lewis"),
    (r"\böldüSünde\b", "öldüğünde"),
    (r"\bbaS\b", "bağ"),
    (r"\bteşekkOr\b", "teşekkür"),
    (r"\bÇOnkü\b", "Çünkü"),
    (r"\bçOnkü\b", "çünkü"),
    (r"\b[lL][1ıli]{2}tin\b", "Latin"),
    (r"\b[lıhI][1ıli]{1,3}nois\b", "Illinois"),
    (r"\bb['’]otçluyum\b", "borçluyum"),
    (r"\bpro\s*tok['’]?olleri\b", "protokolleri"),
    (r"\bçBzümleme[^\s]*\b", "çözümlemeler"),
    (r"\byardıiııci\b", "yardımcı"),
    (r"\boldu(?:ouiçin|ॗuiçin|u\s*için)\b", "olduğu için"),
    (r"\bte\s*şekkür\b", "teşekkür"),
    (r"\bTe['’]st\b", "Test"),
    (r"\bAy['’]nı\b", "Aynı"),
    (r"\bMek['’]sika\b", "Meksika"),
    (r"\bMek['’]sika'", "Meksika'"),
    (r"\bÇocukla['’]rı['’]nda\b", "Çocukları'nda"),
    (r"\banlayıx\b", "anlayış"),
    (r"\b([a-zçğıöşü]+)ıx\b", r"\1ış"),
    (r"\bCQCUKLARI\b", "ÇOCUKLARI"),
    (r"\bCQCUK\b", "ÇOCUK"),
    (r"\bSANCEZ\b", "SANÇEZ"),
    (r"\banlcıtılan\b", "anlatılan"),
    (r"\bdavrcınışla\b", "davranışla"),
    (r"\bde-?\s*vcım\b", "devam"),
    (r"\bdcı\b", "da"),
    (r"\bVecindacl\b", "Vecindad"),
    (r"\bvecindacl\b", "vecindad"),
    (r"\bVecinclad\b", "Vecindad"),
    (r"\bVect[ıi]dad\b", "Vecindad"),
    (r"\blııaldeki\b", "haldeki"),
    (r"\bhIaldeki\b", "haldeki"),
    (r"\bU\s+lan\b", "Ulan"),
    (r"\bEllt\s+altı\b", "Elli altı"),
    (r"\byuzu\s+gozu\b", "yüzü gözü"),

    # Legacy book-specific OCR distortions
    (r"\botw:\s*anların\b", "oturanların"),
    (r"\bPa:\s*[ıi1]w\b", "Pazar"),
    (r"\bgizlfliği([a-zçğıöşü]*)\b", r"gizliliği\1"),
    (r"\bCompaclre\b", "Compadre"),
    (r"\b([A-Za-zçğıöşü]+)clre\b", r"\1dre"),
    (r"\bekraba\b", "akraba"),
    (r"\b[ı1]evine\b", "evine"),
    (rf"\b([{_TR_A}]+)ıe(ri|re|r|k|n|ce|cek|di|miş|mez)\b", r"\1le\2"),
    (r"\bGua['’]dalupe\b", "Guadalupe"),
    (r"\bol[ıi1]?v[ıi1]ağı\b", "olanağı"),
    (r"\bBunlarkısa\b", "Bunlar kısa"),
    (r"\bTaca\s*\([o0]{2,3}\)", "Taco (*)"),
    (r"\bPulq['’]ue\b", "Pulque"),
    (r"\bSablrtıt['’]?uyla\b", "Sabır otuyla"),
    (r"\bhe[\.\s•]*[ıi]?,?\s*le\s*ne\s*rak\b", "haşlanarak"),
    (r"\blahme\.?eun\b", "lahmacun"),
    (r"\bTal[ıi]:\s*o:\s*", "Taco: "),
    (r"\bkültürü\s+[ıi1]\s+içinde\b", "kültürü içinde"),
    (r"\bclemiştim\b", "demiştim"),
    (r"\bmukavvadanclı\b", "mukavvadandı"),
    (r"\bcenclzeyle\b", "cenazeyle"),
    (r"\bGraclela\b", "Graciela"),
    (r"\bgeJ:irlerini\b", "gelirlerini"),
    (r"\bçocui:jU\b", "çocuğu"),
    (r"\btutıH:ağını\b", "tutacağını"),
    (r"\bhc:lt\b", "halt"),
    (r"\bso:ğnüyorum\b", "söylüyorum"),
    (r"\bso:rdu\b", "sordu"),
    (r"\bgide:k\b", "gidecek"),
    (r"\bolmc:dı\b", "olmadı"),
    (r"\bz:aman\b", "zaman"),
    (r"\bnıyordu:n\b", "nıyordun"),
    (r"\bipli:k\b", "iplik"),
    (r"\bCe[\.re]{3,6}mbe\.?\b", "Caramba"),
    (r"\bChnlto\b", "Chinito"),
    (r"\bmanatinas\b", "mañanitas"),
    (r"\bceatav'o\b", "centavo"),
    (r"\bNovl[ıi1]\.?\b", "Novia"),
    (r"\bNovlo\b", "Novio"),
    (r"\bTortille\.?\b", "Tortilla"),
    (r"\bAl:,\s*al:,\s*ak\b", "Agüita, agüita, agua"),
    (rf"([{_TR_A}]+)\s*[\.,;:>]+\s*:", r"\1:"),
    (r"\.\.(?!\.)", "."),

    # OCR noise: underscores inside words
    (rf"([{_TR_A}])_([{_TR_A}])", r"\1\2"),

    # OCR noise: \J or \j inside words
    (r"\bMan\\?Jel\b", "Manuel"),
    (rf"([{_TR_A}])\\[Jj]([{_TR_A}])", r"\1u\2"),
    (r"\bbüyuk\b", "büyük"),

    # Digits misread for letters or punctuation inside Turkish words
    (r"\b1Vecindadn\b", '"Vecindad"'),
    (r"\bcccompadre1\b", '"compadre"'),
    (r"\bAllah1\b", "Allah!"),
    (r"\b(ha|o|ki|ya|ne|mi|mı|mu|mü|bu|şu|kim|sen|ben|biz|siz|nerede|nasıl|niçin|neden)7\b", r"\1?"),
    (r"\b8ir\b", "bir"),
    (r"\bp2ra\b", "para"),
    (r"\by3tak", "yatak"),
    (r"\b([a-zçğıöşü]+)l8\b", r"\1li"),
    (r"\bg6r([a-zçğıöşü]*)", r"gör\1"),
    (r"\b9([a-zçğıöşü]{3,})", r"g\1"),
    (r"([a-zçğıöşü])9([a-zçğıöşü])", r"\1g\2"),

    # Trailing roman numerals at the end of preface paragraphs
    (r",\s*[ivxlcdmı1u]{1,6}\s*[·•\.]*$", "."),

    # Stray apostrophes splitting common lowercase words (skip valid contractions/names with uppercase)
    (r"\b([a-zçğıöşü]{3,})['’]([a-zçğıöşü]{3,})\b", r"\1\2"),

    # Turkish InDesign / publisher font corruption & glyph mapping fixes
    (rf"['\"‘“]?\u0110([{_TR_A}])", r'"A\1'),
    (r"\b\u0110([a-zçğıöşü]+)", r"A\1"),
    (r"\u0110", r'"A'),
    (r"[\.;:>\s]{0,2};>[\"”']?", '?"'),
    (r"[\.;:>\s]{0,2};>", '?'),
    (rf"\b([{_TR_A}]+)\s+[ıi]nı\?", r"\1 mı?"),
    (r"\b[ıi]nı\?", "mı?"),

    # Specific corrupted word / kerning artifacts
    (r"\bk\s*,\s*,\s*çı\s*ar\.?", " çıkar."),
    (r"[,„\s]{1,4}çı\s*kar\b", " çıkar"),
    (r"\bk\s*,\s*,\s*ıyıp\b", " kıyıp"),
    (r"[,„\s]{1,4}kıyıp\b", " kıyıp"),
    (r'["\'‘“]?M\s*k\s*;\s*>\s*["\'’”]?\s*a\s*as\.?', '"Makas?"'),
    (r'["\'‘“]?M\s*ak\s*as\s*[\.;>\?]+["\'’”]*', '"Makas?"'),
    (r'\bM\s*ak\s*as\b', "Makas"),
    (r'["\'‘“]?Yı\s*f["\'’”]?\s*usu\.?', '"Yusuf."'),
    (r'["\'‘“]?Yıusu\s*f[\.\"]*', '"Yusuf."'),
    (r'H\s*["\']ki\s*\.\s*d\s*["\']\s*er\s*ı\s*sı\s*e\s*\.{2,3}', 'Her ikisi de...'),
    (r'H\s*er\s*ı["\']ki\s*sı\s*d\s*e\s*\.{2,3}', 'Her ikisi de...'),
    (r'E\s*t\s*:\s*ve\s*[•\.]*', 'Evet.'),
    (r'b\s*\.\s*I["\']\s*arı\.?', 'bari.'),
    (r"\bN\s*e\s*den\s*[\.;>]+", 'Neden?"'),
    (r"\bYusufa\b", "Yusuf'a"),

    # Legacy paragraph repairs
    (r"\bt<\![\?ŞşsSl1ıt]{3,8}\.?", "taşıttı."),
    (r"\bmahallelıırinde\b", "mahallelerinde"),
    (rf"([{_TR_A}]+)lııri([a-zçğıöşü]*)", r"\1leri\2"),
    (r"\b(?:bir\s+)?süTü\b", "bir sürü"),
    (r"[«\"“<]{0,2}[Vv]ecindadn?dı\b", '"Vecindad"dı'),
    (r"\bikl\b(?=\s+[a-zçğıöşü]+)", "iki"),
    (r"\bizlenic\s+mini\b", "izlenimini"),
    (r"\bçengal([a-zçğıöşü]*)\b", r"çengel\1"),
    (r"\bEh\.\s*babam\b", "Eh, babam"),
    (r"\bHem\s*:\s*sonra\b", "Hem sonra"),
    (r"\bihaneye\s+uğra", "ihanete uğra"),

    # Strip leaked printer sheet forma signatures (e.g. "sançezin çocukları 81/6")
    (rf"\b[sSşŞ][{_TR_A}'’\s]{{3,22}}\s+\d{{1,4}}\s*[\/\\]\s*\d{{1,3}}\b\.?", ""),

    # General 'lıı' distortions
    (r"\bPaulıı\b", "Paula"),
    (r"\bNovlıı\b", "Novia"),
    (r"\balıırak\b", "alarak"),
    (r"\borı\s+larlıı\b", "onlarla"),
    (r"\btoplıımaya\b", "toplamaya"),
    (r"\bonlıırla\b", "onlarla"),
    (r"\bşarlıı([a-zçğıöşü]*)\b", r"şarkı\1"),
    (r"\bmutlıı\s*olacak\b", "mutlu olacak"),
    (r"\b(?:lıııcı|illlcı)\b", "ilacı"),
    (r"\blıabama\b", "babama"),
    (r"\bçıkl\!ıırdı\b", "çıkardı"),

    # 'ıı' NEVER occurs in valid Turkish words — classic OCR misread of 'n' (placed after specific 'lıı' rules)
    (rf"(?<=[{_TR_A}])ıı(?=[{_TR_A}'’])", "n"),
    (rf"(?<=[{_TR_A}])ıı\b", "n"),

    # Publisher font artifacts: capital 'A' for Turkish circumflex 'â'
    (r"\b(dükk|nik|sil|imk|fedak|rüzg|hik|ihtil|il|tel|şik)A([a-zçğıöşü]*)\b", r"\1â\2"),
    (r"\bplAtform([a-zçğıöşü]*)\b", r"platform\1"),
    (r"\bpilAv\b", "pilav"),
    (r"\bfanilA([a-zçğıöşü]*)\b", r"fanila\1"),

    # Internal uppercase letters in common words
    (r"\bbatJm\b", "babam"),
    (r"\btJaha\b", "daha"),
    (r"\bduyJum\b", "duydum"),
    (r"\bbütDn\b", "bütün"),
    (r"\bbüyDk\b", "büyük"),
    (r"\bkötülDkleri\b", "kötülükleri"),
    (r"\bkenQlmizi\b", "kendimizi"),
    (r"\bmahkQm([a-zçğıöşü]*)\b", r"mahkûm\1"),
    (r"\bşükQr\b", "şükür"),
    (r"\bhükCımet\b", "hükümet"),
    (r"\bdeğHdim\b", "değildim"),
    (r"\buzatabiHyorduk\b", "uzatabiliyorduk"),
    (r"\bolabiHr\b", "olabilir"),
    (r"\bgiriŞtim\b", "giriştim"),
    (r"\bkoŞuyorlardı\b", "koşuyorlardı"),
    (r"\bhoŞtu\b", "hoştu"),
    (r"\bgeÇirdi\b", "geçirdi"),
    (r"\bseYdiğini\b", "sevdiğini"),
    (r"\btutPrak\b", "tutarak"),
    (r"\bsöylPrdi\b", "söylerdi"),
    (r"\bsöylQyordu\b", "söylüyordu"),
    (r"\bbeklPdik\b", "bekledik"),
    (r"\bgelmEsine\b", "gelmesine"),
    (r"\bkirlePir\b", "kirletir"),
    (r"\byernPği\b", "yemeği"),
    (r"\bkötüIük([a-zçğıöşü]*)\b", r"kötülük\1"),
    (r"\b(çocuk|insan|birlik)I([a-zçğıöşü]+)\b", r"\1l\2"),

    # Spanish loan words & quotation normalization
    (r"\bcc([A-ZÇĞİÖŞÜ][a-zçğıöşü]+(?:n|nn)?)\b", r'"\1"'),
    (r"\bccvecindacb>a?", '"vecindad"a '),
    (r"\bccvecindadJ[\"']?\s*", '"vecindad" '),
    (r"\bctCompadre[\"']?", '"Compadre"'),
    (r"\bccAmor\b", '"Amor'),
    (r"\bccCabronn\b", '"Cabrón"'),
    (r"\bccPinche\b", '"Pinche'),
    (r"\bccUlan\b", '"Ulan'),

    # Words split/corrupted with exclamation mark and angle brackets
    (r"\bi<adar\b", "kadar"),
    (r"\barı<adaşlarım\b", "arkadaşlarım"),
    (r"\basr<erle\b", "askerle"),
    (r"\bbecerebil<irsin\b", "becerebilirsin"),
    (r"\bb<ıbamı\b", "babamı"),
    (r"\bduyam<ıdım\b", "duyamadım"),
    (r"\binandırm<ımız\b", "inandırmamız"),
    (r"\buzatm<ık\b", "uzatmak"),
    (r"\bkurtulm<ık\b", "kurtulmak"),
    (r"\bdış<ırı\b", "dışarı"),
    (r"\bharel<et\b", "hareket"),
    (r"\bterl<etmişti\b", "terk etmişti"),
    (r"\bçıl<armadan\b", "çıkarmadan"),
    (r"\böfl<ebelirtisi\b", "öfke belirtisi"),
    (r"\bı<onuşacağını\b", "konuşacağını"),
    (r"\bl<im\b", "kim"),
    (r"\bfarJ<lı\b", "farklı"),
    (r"\byal<aladığı\b", "yakaladığı"),
    (r"\bAvluc\!a\b", "Avluya"),
    (r"\bBöy\!ece\b", "Böylece"),
    (r"\badım\!arımı\b", "adımlarımı"),
    (r"\bbek\!erken\b", "beklerken"),
    (r"\bbit\!tin\b", "bittin"),
    (r"\bbu\!uşrnu\b", "buluşmuş"),
    (r"\bçal\!ıuk\b", "çabuk"),
    (r"\bdol\!rusu\b", "doğrusu"),
    (r"\bdönd\!lğü\b", "döndüğü"),
    (r"\bekme\!ti\b", "ekmekti"),
    (r"\bg\!llmezler\b", "gülmezler"),
    (r"\bh\!lla\b", "hâlâ"),
    (r"\biç\!erinde\b", "içlerinde"),
    (r"\bkarşılı\!jında\b", "karşılığında"),
    (r"\bkavl\!aederdik\b", "kavga ederdik"),
    (r"\bkaydo\!dum\b", "kaydoldum"),
    (r"\bkova\!ardı\b", "kovalardı"),
    (r"\bo\!du\b", "oldu"),
    (r"\bo\!ılan\b", "oğlan"),
    (r"\bon\!ar\b", "onlar"),
    (r"\bşek\!iıde\b", "şekilde"),
    (r"\bödememi\!sterdi\b", "ödememi isterdi"),
    (r"\bşi\!ymiş\b", "şeymiş"),
    (r"\bşiki\!ıyet\b", "şikâyet"),
    (r"\bya\!an\b", "yalan"),
    (r"\byer\!erse\b", "yerlerse"),
    (r"\byatal\!ileceğimizi\b", "yatabileceğimizi"),
    (r"\bpli\!ınlamayı\b", "planlamayı"),
    (r"\bKi\!ır\b", "Kâr"),
    (r"\bda\!Jlar\b", "dağlar"),
    (r"\boralf\!rın\b", "oraların"),
    (r"\bl\!Zatmayalım\b", "uzatmayalım"),

    # Manuel section and related vocabulary repairs
    (r"\b(\d+|bir|iki|üç|dört|beş|altı|yedi|sekiz|dokuz|on)\s+peao\b", r"\1 peso"),
    (r"\bpeao\b", "peso"),
    (r"\bHaHamtlan\s+blle\b", "babamdan bile"),
    (r"\bHaHamtlan\b", "babamdan"),
    (r"\bblle\b", "bile"),
    (r'["«“]?iyi,\s*demek\s+istediğ[a-zçğıöşüA-ZÇĞİÖŞÜ]{2,4}\s+eriştin\s+sonunda\s+hai[\'’\"”»« \t]*', '"İyi, demek istediğine eriştin sonunda ha!"'),
    (r"\bistediğ[a-zçğıöşüA-ZÇĞİÖŞÜ]{2,4}\b(?=\s+eriştin\b)", "istediğine"),
    (r"\bhai['’]", 'ha!'),
    (r"\bbenonu\b", "ben onu"),
    (r"\bitef[ıi]yordum\b", "itiyordum"),
    (r'[«\"“]?l:\s*çar[ıi]\s*gi[iıጂr\s]+n[\.ጃ,\s]*[\"”\'»]?\s*(?=dedi\b)', '"İçeri girin," '),
    (r'\bl:\s*çar[ıi]\s*gi[iıጂr\s]+n\b', "İçeri girin"),
    (r'\bYCizü[\"”\']?', "Yüzü"),
    (r'\bYüzü:\s*(?=bir\b)', "Yüzü "),
    (r'(?<=[\.\?!])\s*O:\s*[hH1ıil]?[ıi1]?asan[ıim]+\b', " O masanın"),
    (r'[·•\s]*O:\s*[hH1ıil]?[ıi1]?asan[ıim]+\b', "O masanın"),
    (r'\bkarşısıha\b', "karşısına"),
    (r'\b[fF]llç\s+kurusu\b', "Piç kurusu"),
    (r'\b[pP]l[ıi1ç]\s+kurusu\b', "Piç kurusu"),
    (r'\bevle[ıi1n]+ttin\b', "evlendin"),
    (r'ha\s*[?]*[>]+[)]*', 'ha?"'),
    (r"\bo\s*sıralardabir\b", "o sıralarda bir"),
    (r"\b(?:cl|d)M['’]andero['’]?[yY]a\b", "curandero'ya"),
    (r"\bcurandero['’][yY]a\b", "curandero'ya"),
    (r"\bcuranderoya\b", "curandero'ya"),
    (r'["«“]?Bu\s+cabrona,?\s*[ıi1]?>?[\"”\']?\s*(?=dedi\b)', '"Bu cabrona," '),
    (r'\bcabrona,\s*[ıi1]?>?[\"”\']?', 'cabrona,"'),
    (r'\bcabroma\b', "cabrona"),
    (r'\bya[alጆ]{1,3}ad[ıi]\b', "yakaladı"),
    (r'\bgücO\b', "gücü"),
    (r'\bb[Uuü]y[Ooö]\b', "büyü"),
    (r'\bb[Uuü]y[Ooö]ledi\b', "büyüledi"),
    (r'\bgôzleri\b', "gözleri"),
    (r'\byed[l1]ği\b', "yediği"),
    (r"\bye['’]dl-", "yediği"),
    (r'\bb[ôö]ttin\b', "bütün"),
    (r'\bgüvenleııfni\b', "güvenlerini"),
    (r'\bü\s+stünde\b', "üstünde"),
    (r'\bGEN\s+altı\b', "Elli altı"),
    (r'\bN\s+erede\b', "Nerede"),
    (r'\bsan\s+çıkarıyorsun\b', "sen çıkarıyorsun"),
    (r'\bl:iurada\b', "burada"),
    (r'\by["\']oksuldu\b', "yoksuldu"),
    (r'[\.,]\s*[\"”\']?\s*ce[\\/]?l\.*abını\s+verdim', '," cevabını verdim'),
    (r'\bce[\\/]?l\.*abını\b', 'cevabını'),
    (r'\bcmachete\b', "machete"),
    (r'[\"«“]?machete[\"»”]?[ \t]*c[·•\s*]>', '"machete" (*)'),
    (r'c[·•\s*]>', '(*)'),
    (r'\bTa\.hra\b', "Tahra"),
    (r'\bya\s+dıı\.\b', "ya da,"),

    # Underscores at start or end of words
    (rf"(?<=\s)_([{_TR_A}]+)", r"\1"),
    (rf"([{_TR_A}]+)_(?=[\s\.,;:\?!]|$)", r"\1"),

    # Quotation & punctuation normalization
    (r"[«»]|<<|>>", '"'),
    (rf"(?<=\s)<(?=[{_TR_A}])", '"'),
    (rf"(?<=[{_TR_A}])>(?=[\s\.,;:\?!]|$)", '"'),
    (r"\s+[<>]\s+", " "),
    (r"''", '"'),
    (r"[\u2018\u2019\u201A\u201B]", "'"),
    (r"[\u201C\u201D\u201E\u201F]", '"'),
    (r"[\u2013\u2014\u2015]", "—"),

    # OCR misread quotation marks (strictly in dialogue context, never breaking numbered lists or parentheses)
    (r"[,;:\.]*\s*[29]\)\s*(?=(?:dedi|diye|demi|sordu|fısıldadı|mırıldandı)\b)", '," '),
    (rf"[\.;:\'\*\_]+\s*[29]\)\s*(?=[{_TR_U}])", '." '),
    (rf"([{_TR_L}])\s*[29]\)\s*(?=[{_TR_U}])", r'\1." '),
    (r"[,;:]+\s*[29]\)", ',"'),
    (r"\(\(\s*['\"]?", '"'),
    (r"K[\(<]\s*['\"]?", '"'),
    (r"\(C['\"]\s*", '"'),
    (rf"\(6\s*(?=[0-9{_TR_U}])", '"'),
    (rf"(?<=\s)c(?=[{_TR_U}][{_TR_L}]+[\?!])", '"'),

    # Clean punctuation spacing & stray middle dots glued to punctuation
    (r"(?<=[\.\?!,;:])[·•]+", ""),
    (r"[·•]+(?=[\.\?!,;:])", ""),
    (r"\s*([,;:\.!?])", r"\1"),
    (r"([,;:])([^\s\d\"'\)—])", r"\1 \2"),
    (r'([\.!\?,;])"(?=[' + _TR_A + '])', r'\1" '),
    (r"\s+—\s+", " — "),
    (r"^[-–—]\s*", "— "),
    (r"\s*\.\.\.\s*", "... "),
    (r"\.\.\.\s+([\"”\'])", r"...\1"),
]

# Pre-compile all OCR regexes once at import time
COMPILED_OCR_REPLACEMENTS: List[Tuple[Pattern, str]] = [
    (re.compile(pat), rep) for pat, rep in _RAW_OCR_REPLACEMENTS
]

# Backwards-compatible alias
OCR_REPLACEMENTS = _RAW_OCR_REPLACEMENTS

# Common Turkish words split by stray spaces or bad line breaks
KNOWN_WORD_SPLITS: List[Tuple[str, str]] = [
    (r"\bbu\s+landırır\b", "bulandırır"),
    (r"\bdaya\s+namaz\b", "dayanamaz"),
    (r"\bse\s+kiz\b", "sekiz"),
    (r"\byüzü\s+nü\b", "yüzünü"),
    (r"\byük\s+seltti\b", "yükseltti"),
    (r"\bhallede\s+yim\b", "halledeyim"),
    (r"\bmaka\s+sı\b", "makası"),
    (r"\bsey\s+reltti\b", "seyreltti"),
    (r"\bşaşı\s+rarak\b", "şaşırarak"),
    (r"\bbirleş\s+tirdi\b", "birleştirdi"),
    (r"\bmilletve\s+kili\b", "milletvekili"),
    (r"\bistifa\s+sını\b", "istifasını"),
    (r"\bhayıfla\s+nan\b", "hayıflanan"),
    (r"\bbakı\s+açısı\b", "bakış açısı"),
    (r"\bHAS\s+R\s+ET\b", "HASRET"),
    (r"\bE\s+LVE\s+DA\b", "ELVEDA"),
    (r"\bVATAN\s+I\s+M\b", "VATANIM"),
    (r"\bAYR\s+I\s+LI\s+K\b", "AYRILIK"),
    (r"\bY\s+[İIıi]\s+N\s+E\b", "YİNE"),
    (r"\bZ\s+[VÜüUu]\s+R\s+[İIıi]\s+H\s*['’]?\s*TE\b", "ZÜRİH'TE"),
    (r"\bZ\s+[VÜüUu]\s+R\s+[İIıi]\s+H\b", "ZÜRİH"),
    (r"\bZAMAN\s+1\b", "ZAMANI"),
    (r"\bAYYILDIZLl\b", "AYYILDIZLI"),
    (r"\bCONSUE\s+LO\b", "CONSUELO"),
    (r"\bConsue\s+lo\b", "Consuelo"),
    (r"\bizlenic\s+mini\b", "izlenimini"),
    (r"\bBir\s*\n\s*Pazar\s+günü\b", "Bir Pazar günü"),
]

COMPILED_WORD_SPLITS: List[Tuple[Pattern, str]] = [
    (re.compile(pat, re.IGNORECASE), rep) for pat, rep in KNOWN_WORD_SPLITS
]

# Pre-compiled helper regexes used in hot paths
_RE_GURMUKHI = re.compile(r"[\u0A00-\u0A7F]")
_RE_EXOTIC_NOISE = re.compile(
    r"[\u0900-\u0DFF\u0530-\u058F\u0F00-\u109F\u1200-\u137F\u1780-\u17FF\u0250-\u02AF\u036E\u036F\u25A0-\u27BF]"
)
_RE_CAP_O = re.compile(rf"\b[{_TR_A}]+O[{_TR_L}]+\b")
_RE_PERIOD_AS_COMMA = re.compile(rf"\b([{_TR_A}]{{2,}})\.\s+([{_TR_L}]{{3,}})\b")
_RE_VERB_BOUNDARY = re.compile(
    rf"\b((?:[{_TR_A}]{{2,}}?(?:"
    r"yorduk|yordular|yordu|yormuş|yorsunuz|yorsanız|yordum|"
    r"mıştı|mişti|muştu|müştü|mıştık|miştik|muştuk|müştük|"
    r"caktır|cektir|maktadır|mektedir|acaktır|ecektir|"
    r"irdim|erdim|ırdım|urdum|ürdüm|irdi|erdi|ırdı|urdu|ürdü|irdiler|erdiler|"
    r"dim|dım|dum|düm|tim|tım|tum|tüm|"
    r"dik|dık|duk|dük|tik|tık|tuk|tük|"
    r"di|dı|du|dü|ti|tı|tu|tü|"
    r"iyorlar|ıyorlar|üyorlar|uyorlar|diler|dılar|dular|düler|"
    r"iyor|ıyor|üyor|uyor|arlar|erler|"
    r"erse|arsa|mezse|mazsa|miş|mış|muş|müş|"
    rf"erkekti)|doğrusu|tabii|böyle))([{_TR_U}][{_TR_L}]{{2,}})\b"
)
_RE_MULTI_SPACE = re.compile(r"[ \t]{2,}")

# Dehyphenation regexes (including circumflex vowels âîû and Unicode hyphens; NEVER touching em-dash '—' in prose!)
_RE_DEHYPH_NL = re.compile(rf"([{_TR_A}]+)[ \t]*[-\xad\u2010\u2011–·•][ \t]*\n[ \t]*([{_TR_A}]+)")
_RE_DEHYPH_WS = re.compile(rf"([{_TR_A}]+)[ \t]*[-\xad\u2010\u2011·•][ \t]+([{_TR_L}]+)")
_RE_DEHYPH_WS_CAPS = re.compile(rf"([{_TR_U}]{{2,}})[ \t]*[-\xad\u2010\u2011·•][ \t]+([{_TR_U}]{{2,}})")

# Split word healing regexes
_RE_APOS_SPACE_1 = re.compile(rf"(?<=[{_TR_A}0-9])[ \t]*['’][ \t]*([{_TR_A}]+)")
_RE_APOS_SPACE_2 = re.compile(rf"\b(['’])[ \t]*([{_TR_A}]+)")
_RE_BROKEN_HYPHEN_WS = re.compile(rf"(?<=[{_TR_A}])[ \t]*[-\xad\u2010\u2011·•][ \t]+([{_TR_L}]+)")
_RE_SINGLE_LETTER_RUN = re.compile(rf"\b[{_TR_A}](?:[ \t]+[{_TR_A}]){{2,}}\b")
_RE_DETACHED_SUFFIX = re.compile(rf"\b([{_TR_A}]{{3,}})[ \t]+(sını|sini|tirdi|türdü|tırdı|turdu|seltti|reltti|rarak|rerek)\b")
_RE_STRANDED_LOWER_CHAR = re.compile(r"(?<!['’])\b([a-np-zçğıöşüâîû])[ \t]+([a-zçğıöşüâîû]{2,})\b")
_RE_STRANDED_APOS_CHAR = re.compile(rf"(?<!['’])\b([A-NP-ZÇĞİÖŞÜ])[ \t]+([{_TR_L}]{{2,}}['’][{_TR_L}]+)\b")
_RE_STRANDED_MID_CONS = re.compile(rf"\b([{_TR_A}]{{2,}})[ \t]+([bcçdfgğhjklmnprsştvyzBCÇDFGĞHJKLMNPRSŞTVYZ])[ \t]+([{_TR_A}]{{2,}})\b")
_RE_TRAILING_POSS = re.compile(rf"\b([{_TR_A}]{{3,}})[ \t]+([IİıiUÜuü])[ \t]+([mMkKnN])\b")
_RE_TRAILING_VERB = re.compile(rf"\b([{_TR_A}]{{3,}}d[ıiueü]|malıy[ıi]|meliy[iı])[ \t]+([mnk])\b")
_RE_SPACE_BEFORE_PUNCT = re.compile(r"[ \t]+([,\.;:!\?])")

# Line classifier regexes
_RE_PAGE_NUM = re.compile(r"^[-–—_=\*•~·\[\(\s]*\d{1,4}[-–—_=\*•~·\]\)\.\s]*$")
_RE_ROMAN = re.compile(r"^[ivxcdm]+$")
_RE_FORMA_SIG = re.compile(r"\b\d{1,4}\s*[\/\\]\s*\d{1,3}\b")
_RE_TOC_DOTS = re.compile(r"\.{3,}\s*\d+$")
_RE_ORNAMENT = re.compile(r"^[\s§\*•~♦—\-_=\'\"]{1,10}$")
_RE_PRINTER_META = re.compile(r"\bxxx[ivxlcdmı1u]*\s*=", re.IGNORECASE)
_RE_PRINTER_META_2 = re.compile(r"^s?\d+\s*['\"]\s*[ivxlcdmı1u\s=]+\d+$", re.IGNORECASE)
_RE_CTRL_PREFIX = re.compile(r"^[\!A-Za-z0-9\s]{0,5}[\x00-\x1f]")
_RE_LETTERS = re.compile(rf"[{_TR_A}]")
_RE_VOWELS = re.compile(r"[aeıioöuüâîûAEIİOÖUÜÂÎÛ]")
_RE_TRAILING_ROMAN = re.compile(r",\s*[ivxlcdmı1u]{1,6}\s*[·•\.]*$", re.IGNORECASE)
_RE_TRAILING_COMMA = re.compile(r",\s*$")

# Patterns for compound hyphenated words that should PRESERVE hyphens
COMPOUND_PREFIXES = {
    "sosyo", "psiko", "fiziko", "biyo", "morfo", "etno", "makro", "mikro",
    "oto", "tele", "antrop", "termo", "aristo", "türk", "islam", "osmanlı",
    "arap", "avrupa", "asya", "batı", "doğu", "kuzey", "güney", "yarı",
    "alt", "üst", "ön", "arka", "orta", "dış", "iç"
}


class TextCleaner:
    def __init__(self):
        self.repeated_headers: Set[str] = set()
        self._repeated_headers_fuzzy: List[str] = []

    def learn_repeated_headers(self, margin_lines_per_page: List[List[str]], total_pages: int) -> None:
        """
        Learns recurring running headers and footers across the book (e.g. book title on even pages,
        author name or noisy OCR variants like 'Test Gerrltsen' on odd pages).
        """
        self.repeated_headers.clear()
        self._repeated_headers_fuzzy.clear()

        if total_pages < 6:
            return

        # Count fuzzy-normalized candidate strings (min 4 chars)
        clusters: List[Tuple[str, int]] = []  # (canonical_fuzzy, count)
        for page_lines in margin_lines_per_page:
            seen_on_page = set()
            for ln in page_lines:
                s = ln.strip()
                if not s or len(s) > 75 or self.is_likely_page_number(s):
                    continue
                fz = _ascii_fuzzy(s)
                if len(fz) < 4:
                    continue
                matched_idx = None
                for idx, (canon, cnt) in enumerate(clusters):
                    if canon == fz or (abs(len(canon) - len(fz)) <= 4 and SequenceMatcher(None, canon, fz).ratio() >= 0.72):
                        matched_idx = idx
                        break
                if matched_idx is not None:
                    if matched_idx not in seen_on_page:
                        canon, cnt = clusters[matched_idx]
                        clusters[matched_idx] = (canon, cnt + 1)
                        seen_on_page.add(matched_idx)
                else:
                    clusters.append((fz, 1))
                    seen_on_page.add(len(clusters) - 1)

        min_occurrences = max(4, int(total_pages * 0.08))
        for canon, cnt in clusters:
            if cnt >= min_occurrences:
                self.repeated_headers.add(canon)
                self._repeated_headers_fuzzy.append(canon)

    def normalize_unicode(self, text: str) -> str:
        """Normalizes Unicode characters into standard NFC form and fixes decomposed diacritics & non-Latin OCR glyphs."""
        if not text:
            return ""
        text = text.translate(_ETHIOPIC_TRANS)
        text = text.replace("\u0957", "ğ")
        text = _RE_GURMUKHI.sub("Ğ", text)
        text = _RE_EXOTIC_NOISE.sub("", text)
        return unicodedata.normalize("NFC", text)

    def clean_ocr_errors(self, text: str) -> str:
        """Fixes common OCR recognition artifacts, ligatures, and Turkish vowel harmony distortions."""
        for regex, replacement in COMPILED_OCR_REPLACEMENTS:
            text = regex.sub(replacement, text)

        # Capital 'O' in lowercase words (Turkish vowel harmony correction)
        def fix_capital_o(m):
            word = m.group(0)
            idx = word.find("O")
            before = word[:idx]
            front_vowels = set("eiöüEİÖÜ")
            has_front = any(c in front_vowels for c in before)
            if word.lower().startswith("mahk"):
                rep = "û"
            elif word.lower().startswith("hük"):
                rep = "ü"
            else:
                rep = "ü" if has_front else "u"
            return word.replace("O", rep)

        text = _RE_CAP_O.sub(fix_capital_o, text)

        # Comma misread as period in non-sentence lists (respecting expanded Turkish abbreviations)
        def fix_period_as_comma(m):
            w1 = m.group(1)
            w2 = m.group(2)
            if turkish_lower(w1) in TURKISH_ABBREVIATIONS:
                return m.group(0)
            return f"{w1}, {w2}"

        text = _RE_PERIOD_AS_COMMA.sub(fix_period_as_comma, text)

        # Repair merged sentence boundaries where a verb is fused with the following capitalized word without a period
        text = _RE_VERB_BOUNDARY.sub(r"\1. \2", text)

        # Collapse multiple spaces
        text = _RE_MULTI_SPACE.sub(" ", text)
        return text

    def heal_split_words(self, text: str) -> str:
        """
        Repairs Turkish words split by unintended whitespace, faulty font kerning, or broken line-wraps.
        Preserves em-dashes (—) and valid single-letter labels like 'A sınıfı'.
        """
        if not text:
            return ""

        # Step 0: Normalize whitespace around apostrophes
        text = _RE_APOS_SPACE_1.sub(r"'\1", text)
        text = _RE_APOS_SPACE_2.sub(r"\1\2", text)

        # Step 1: Broken ASCII/soft hyphen with spaces around it (NEVER touching em-dash '—'!)
        text = _RE_BROKEN_HYPHEN_WS.sub(r"\1", text)

        # Step 2: Specific known splits
        for regex, rep in COMPILED_WORD_SPLITS:
            text = regex.sub(rep, text)

        # Step 3: Runs of 3+ single letters (e.g. 'Y İ N E' -> 'YİNE', 'b i z i m' -> 'bizim')
        text = _RE_SINGLE_LETTER_RUN.sub(lambda m: "".join(m.group(0).split()), text)

        # Step 4: Impossible standalone Turkish suffixes detached from root
        text = _RE_DETACHED_SUFFIX.sub(r"\1\2", text)

        # Step 5: Single lowercase letter (excluding 'o') or uppercase before apostrophized word (e.g. "E sra'm" -> "Esra'm")
        text = _RE_STRANDED_LOWER_CHAR.sub(r"\1\2", text)
        text = _RE_STRANDED_APOS_CHAR.sub(r"\1\2", text)

        # Step 6: Single consonants stranded inside words (e.g. 'HAS R ET' -> 'HASRET')
        text = _RE_STRANDED_MID_CONS.sub(r"\1\2\3", text)

        # Step 7: Trailing possessive/case single letters (e.g. 'VATAN I M' -> 'VATANIM')
        text = _RE_TRAILING_POSS.sub(r"\1\2\3", text)

        # Step 8: Trailing verbal suffixes (e.g. 'açmamalıydı m' -> 'açmamalıydım')
        text = _RE_TRAILING_VERB.sub(r"\1\2", text)

        # Step 9: Strip accidental whitespace before punctuation
        text = _RE_SPACE_BEFORE_PUNCT.sub(r"\1", text)
        text = _RE_MULTI_SPACE.sub(" ", text)

        return text

    def is_likely_page_number(self, line: str) -> bool:
        """Determines if a single line is just a page number (e.g. '14', '- 25 -', '[ 42 ]', 'iv', 'XII')."""
        s = line.strip()
        if not s:
            return False
        if _RE_PAGE_NUM.match(s):
            return True
        s_roman = (
            s.lower()
            .replace("·", "").replace("•", "")
            .replace("ı", "i").replace("l", "i")
            .replace("1", "i").replace("u", "ii")
            .replace(" ", "").replace("-", "")
        )
        if _RE_ROMAN.match(s_roman) and 1 <= len(s_roman) <= 8:
            return True
        return False

    def is_likely_header_footer(self, line: str, book_title: Optional[str] = None, author: Optional[str] = None) -> bool:
        """
        Determines if a line is a running header or footer using exact checks,
        book-wide learned repeated headers, and fuzzy similarity (catches OCR variants like 'Test Gerrltsen').
        """
        s = line.strip()
        if not s or len(s) > 100:
            return False

        if self.is_likely_page_number(s):
            return True

        # Publisher forma signatures at bottom of print sheets (e.g. "Sançez'in Çocukları 81/6")
        if _RE_FORMA_SIG.search(s) and len(s) < 55:
            return True

        s_fz = _ascii_fuzzy(s)
        if not s_fz:
            return False

        # 1. Check against learned book-wide repeated headers (fuzzy match >= 0.72)
        if self._repeated_headers_fuzzy and len(s) <= 75:
            for rh in self._repeated_headers_fuzzy:
                if s_fz == rh or (abs(len(s_fz) - len(rh)) <= 4 and SequenceMatcher(None, s_fz, rh).ratio() >= 0.72):
                    return True

        # 2. Check against book_title and author (including parts split by ' - ')
        candidates = []
        if book_title:
            candidates.append(book_title)
            if " - " in book_title:
                candidates.extend(book_title.split(" - "))
        if author:
            candidates.append(author)

        for cand in candidates:
            c_fz = _ascii_fuzzy(cand)
            if len(c_fz) < 4:
                continue
            # Exact containment in either direction when line is short (fixes "Author - Title" vs "Title"!)
            if (c_fz in s_fz or s_fz in c_fz) and len(s_fz) >= 4 and len(s) <= max(len(cand) + 15, 65):
                # Avoid deleting genuine long body sentences that happen to contain a short 4-char word
                if len(s_fz) <= len(c_fz) + 10 and (len(s_fz) / max(len(c_fz), 1)) >= 0.45:
                    return True
            # Fuzzy match for OCR-damaged author/title headers (e.g. "Î®M Gerrrtten", "Te** Gerrit*en")
            if abs(len(s_fz) - len(c_fz)) <= 5 and SequenceMatcher(None, s_fz, c_fz).ratio() >= 0.62:
                return True

        # Footer lines like author + roman numeral e.g. 'Oscar Lewis vuı ·'
        if author:
            auth_lower = turkish_lower(author).strip()
            s_lower_raw = turkish_lower(s).strip()
            if auth_lower and auth_lower in s_lower_raw and len(s_lower_raw) <= len(auth_lower) + 12:
                rem = s_lower_raw.replace(auth_lower, "").strip()
                if not rem or self.is_likely_page_number(rem):
                    return True

        return False

    def is_likely_garbage_line(self, line: str) -> bool:
        """Detects OCR noise lines caused by illustrations, diagrams, or decorative graphics."""
        s = line.strip()
        if not s:
            return False

        if self.is_likely_page_number(s):
            return False
        if _RE_TOC_DOTS.search(s):
            return False
        if _RE_ORNAMENT.match(s):
            return True
        if _RE_PRINTER_META.search(s) or _RE_PRINTER_META_2.match(s):
            return True
        if len(s) == 1 and not s.isdigit():
            return True
        if s.lower() in ("görsel", "resim", "şekil", "fotoğraf"):
            return True
        if _RE_CTRL_PREFIX.match(s):
            return True

        letters = _RE_LETTERS.findall(s)
        total_len = len(s)

        if len(letters) == 0:
            return True

        ratio = len(letters) / total_len
        if total_len >= 3 and ratio < 0.40:
            if re.search(r"[\\/_;:,\.]{2,}|[\\/]|--\.\.|:\s*[A-Z]", s) or len(letters) <= 2:
                return True

        if total_len <= 15 and len(letters) <= 2 and re.search(r"[-–—_=\\/\.:;,\'\"!§\*~]", s):
            return True

        has_vowel = bool(_RE_VOWELS.search(s))
        if not has_vowel and len(letters) >= 3 and not (s.isupper() and len(letters) <= 4):
            return True

        return False

    def dehyphenate(self, text: str) -> str:
        """
        Reconstructs Turkish words broken across line wraps by a hyphen, soft-hyphen (\xad),
        Unicode hyphen (\u2010/\u2011), or middle dot (·/•), including circumflex vowels (âîû).
        Preserves legitimate compound words (sosyo-ekonomik, Türk-İslam) and em-dashes (—).
        """
        if not text:
            return ""

        def merge_hyphen(match):
            word1 = match.group(1)
            word2 = match.group(2)

            if turkish_lower(word1) in COMPOUND_PREFIXES:
                return f"{word1}-{word2}"
            if word1.isupper() and word2.isupper() and len(word1) > 1 and len(word2) > 1:
                return f"{word1}-{word2}"
            if word1[0].isupper() and word2[0].isupper():
                return f"{word1}-{word2}"
            # Never glue a lowercase prefix onto a Title-Case token (e.g. 'oldu-\nSk' footer artifact)
            if word1[-1].islower() and word2[0].isupper():
                return match.group(0)
            return f"{word1}{word2}"

        # 1. Across explicit newlines (includes '-', soft hyphen, en-dash at line break, bullets)
        text = _RE_DEHYPH_NL.sub(merge_hyphen, text)

        # 2. Broken hyphen already flattened to whitespace (e.g. 'dükkâ- nı' -> 'dükkânı', 'son - raki' -> 'sonraki')
        #    NEVER matches em-dash '—' so Turkish parentheticals '—yani ...—' stay intact!
        text = _RE_DEHYPH_WS.sub(merge_hyphen, text)
        text = _RE_DEHYPH_WS_CAPS.sub(merge_hyphen, text)

        # 3. Remove any remaining soft hyphens (\xad) inside words
        text = text.replace("\xad", "")
        return text

    def reconstruct_paragraphs(
        self,
        lines: List[str],
        trust_paragraph_breaks: bool = False,
        preserve_chapter_numbers: Optional[Set[str]] = None,
    ) -> List[str]:
        """
        Takes raw lines from a page or chapter and reconstructs flowing paragraphs.
        When trust_paragraph_breaks=True (geometry/TSV input where empty lines mark true paragraphs),
        single line breaks are joined within a paragraph instead of falsely splitting on every period+capital.
        """
        paragraphs: List[str] = []
        current_p: List[str] = []
        keep_nums = preserve_chapter_numbers or set()

        for line in lines:
            stripped = line.strip()
            if not stripped:
                if current_p:
                    paragraphs.append(" ".join(current_p))
                    current_p = []
                continue

            is_preserved_chap_num = stripped in keep_nums

            if not is_preserved_chap_num and self.is_likely_page_number(stripped):
                continue

            if not is_preserved_chap_num and self.is_likely_garbage_line(stripped):
                if current_p:
                    paragraphs.append(" ".join(current_p))
                    current_p = []
                continue

            if is_preserved_chap_num:
                if current_p:
                    paragraphs.append(" ".join(current_p))
                    current_p = []
                paragraphs.append(stripped)
                continue

            upper_chars = sum(1 for c in stripped if c.isupper())
            lower_chars = sum(1 for c in stripped if c.islower())
            is_standalone_heading = (
                (upper_chars >= 3 and lower_chars <= 2 and len(stripped) <= 60)
                or bool(re.match(r"^(?:bölüm|kısım|\d+\.|\w+\s+günü)\b", stripped, re.IGNORECASE))
            ) and not re.search(r"[\.!\?,;:]$", stripped)

            is_dialogue = stripped.startswith("—") or stripped.startswith("- ")

            if is_standalone_heading:
                if current_p:
                    paragraphs.append(" ".join(current_p))
                    current_p = []
                clean_heading = re.sub(r"[-–—_]{2,}", " ", stripped)
                clean_heading = re.sub(r"\s+", " ", clean_heading).strip()
                if not clean_heading:
                    continue

                can_merge = (
                    paragraphs
                    and len(paragraphs[-1]) <= 35
                    and paragraphs[-1].isupper()
                    and not re.search(r"[\.!\?,;:]$", paragraphs[-1])
                    and not re.search(r"[\d,]", stripped)
                    and not re.search(r"[\d,]", paragraphs[-1])
                )
                if can_merge:
                    paragraphs[-1] = f"{paragraphs[-1]} {clean_heading}"
                else:
                    paragraphs.append(clean_heading)
            elif is_dialogue:
                if current_p:
                    paragraphs.append(" ".join(current_p))
                    current_p = []
                current_p.append(stripped)
            elif not current_p:
                current_p.append(stripped)
            elif trust_paragraph_breaks:
                # Geometry/TSV already inserted blank lines between true paragraphs;
                # keep lines inside the same paragraph together!
                current_p.append(stripped)
            else:
                prev_text = current_p[-1].strip()
                prev_upper = sum(1 for c in prev_text if c.isupper()) >= 3 and sum(1 for c in prev_text if c.islower()) <= 2
                ends_with_terminal = bool(re.search(r"[\.!\?…\"”']$", prev_text))
                is_dialogue_start = stripped.startswith(('"', '“', '—', '- '))

                if (ends_with_terminal or prev_upper or is_dialogue_start) and (
                    stripped[0].isupper() or stripped[0].isdigit() or is_dialogue_start
                ):
                    paragraphs.append(" ".join(current_p))
                    current_p = [stripped]
                else:
                    current_p.append(stripped)

        if current_p:
            paragraphs.append(" ".join(current_p))

        # Final lightweight per-paragraph cleanup (no redundant full regex re-scan!)
        cleaned_paragraphs = []
        for p in paragraphs:
            if p in keep_nums:
                cleaned_paragraphs.append(p)
                continue
            p = _RE_MULTI_SPACE.sub(" ", p).strip()
            p = self.dehyphenate(p)
            p = self.heal_split_words(p)
            p = _RE_TRAILING_ROMAN.sub(".", p)
            p = _RE_TRAILING_COMMA.sub(".", p)
            # Clean leading dialogue dash if still ASCII
            if p.startswith("- "):
                p = "— " + p[2:]
            if p:
                cleaned_paragraphs.append(p)

        return cleaned_paragraphs

    def process_full_text(
        self,
        text: str,
        book_title: Optional[str] = None,
        author: Optional[str] = None,
        trust_paragraph_breaks: bool = False,
        preserve_chapter_numbers: Optional[Set[str]] = None,
    ) -> str:
        """Runs the complete cleaning pipeline on raw text in a single fast pass."""
        if not text:
            return ""
        keep_nums = preserve_chapter_numbers or set()

        text = self.normalize_unicode(text)
        # Dehyphenate BEFORE filtering/joining so cross-line broken words become whole words first
        text = self.dehyphenate(text)
        text = self.clean_ocr_errors(text)

        lines = text.split("\n")
        filtered_lines = []
        for l in lines:
            s = l.strip()
            if not s:
                filtered_lines.append("")
                continue
            if s in keep_nums:
                filtered_lines.append(s)
                continue
            if self.is_likely_header_footer(s, book_title=book_title, author=author):
                continue
            if self.is_likely_garbage_line(s):
                continue
            filtered_lines.append(l)

        paragraphs = self.reconstruct_paragraphs(
            filtered_lines,
            trust_paragraph_breaks=trust_paragraph_breaks,
            preserve_chapter_numbers=keep_nums,
        )
        return "\n\n".join(paragraphs)

    def extract_page_footnotes(self, raw_text: str) -> Tuple[str, List[str]]:
        """
        Detects footnotes located at the bottom of a page, strips them from the body text lines,
        cleans them linguistically, and returns (body_text_without_footnotes, cleaned_footnotes).
        Supports bracketed markers '(*)', Spanish/glossary definitions, and Turkish translator
        asterisk footnotes ('* ... (ç.n.)', '* ... (y.n.)', '* Term: ...') with optional '---' rule.
        """
        if not raw_text:
            return "", []

        lines = raw_text.split("\n")
        footnote_pattern = re.compile(
            r"^(?:[\(\<\[][\s•\*~·\d\w\?O]{1,5}[\)\>\]]|,?\s*\.{2,}\s*>)\s*(?:[A-Za-zçğıöşüÇĞİÖŞÜ\s']{1,25}:|[A-Za-zçğıöşüÇĞİÖŞÜ]{2,})|"
            r"^\*\s*(?![\*\s]*$)(?:[A-Za-zçğıöşüÇĞİÖŞÜ0-9][^\*]{3,}(?:\((?:ç\.?\s*n\.?|y\.?\s*n\.?|ed\.?\s*n\.?)\)|:)|[A-ZÇĞİÖŞÜ][^\*]{5,}\.)|"
            r"^(?:Vecindad|Pulqueria|Pulque|Taco|Talı|Compadre|Compadrazgo|Avocado|Tortilla|Chinito|Chino|Novia|Novio|Caramba|Madre|Hombre|Tequila|Baro|Mañanitas)\s*:",
            re.IGNORECASE
        )
        divider_pattern = re.compile(r"^[-–—_·•]{4,}$")

        footnote_start_idx = -1
        start_search = max(0, len(lines) - 14)
        for idx in range(start_search, len(lines)):
            l_str = lines[idx].strip()
            if not l_str:
                continue
            if footnote_pattern.match(l_str):
                footnote_start_idx = idx
                break

        if footnote_start_idx == -1:
            return raw_text, []

        # Strip any horizontal rule separator (e.g. '----------') immediately above the footnote
        body_end_idx = footnote_start_idx
        while body_end_idx > 0 and (
            not lines[body_end_idx - 1].strip() or divider_pattern.match(lines[body_end_idx - 1].strip())
        ):
            if divider_pattern.match(lines[body_end_idx - 1].strip()):
                body_end_idx -= 1
                break
            body_end_idx -= 1
        else:
            # No divider found; keep original split point
            body_end_idx = footnote_start_idx

        body_lines = lines[:body_end_idx]
        fn_lines_raw = lines[footnote_start_idx:]

        clean_fn = []
        current_fn = []

        for l in fn_lines_raw:
            s = l.strip()
            if not s or divider_pattern.match(s):
                continue
            if self.is_likely_page_number(s):
                continue
            if footnote_pattern.match(s):
                if current_fn:
                    clean_fn.append(" ".join(current_fn))
                    current_fn = []
                s_clean = re.sub(r"^(?:[\(\<\[][\s•\*~·\d\w\?O]{1,5}[\)\>\]]|,?\s*\.{2,}\s*>|\*)\s*", "", s)
                current_fn.append(s_clean)
            else:
                current_fn.append(s)

        if current_fn:
            clean_fn.append(" ".join(current_fn))

        processed_fn = []
        for fn in clean_fn:
            fn_clean = self.normalize_unicode(fn)
            fn_clean = self.dehyphenate(fn_clean)
            fn_clean = self.clean_ocr_errors(fn_clean)
            fn_clean = self.heal_split_words(fn_clean)
            fn_clean = _RE_MULTI_SPACE.sub(" ", fn_clean).strip()
            if fn_clean:
                processed_fn.append(fn_clean)

        return "\n".join(body_lines), processed_fn
