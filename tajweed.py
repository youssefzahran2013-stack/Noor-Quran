"""محلل أحكام التجويد للآيات القرآنية (مطابق لموقع نور)."""
import re

THROAT_LETTERS = "ءأإؤئاهعحغخ"
IDGHAM_GHUNNAH = "ينمو"
IDGHAM_NO_GHUNNAH = "لر"
IKHFA_LETTERS = "تثجدذزسشصضطظفقك"
QALQALAH_LETTERS = "قطبجد"

_TASHKEEL_RE = re.compile(r"[\u064B-\u065F\u0670\u06D6-\u06ED]")

def _strip_tashkeel(text: str) -> str:
    return _TASHKEEL_RE.sub("", text)

def analyze_verse_tajweed(arabic_text: str) -> list[dict]:
    rules_found: list[dict] = []
    words = [w for w in arabic_text.split() if w.strip()]

    for i, word in enumerate(words):
        next_word = words[i + 1] if i + 1 < len(words) else ""
        pair = f"{word} {next_word}" if next_word else word
        base_word = _strip_tashkeel(word)
        base_next = _strip_tashkeel(next_word)
        stripped_next = re.sub(r"^[ٱا]", "", base_next)
        first_next = stripped_next[0] if stripped_next else (base_next[0] if base_next else "")

        # 1. الإقلاب
        if ("\u06E2" in word) or (re.search(r"([ن][ْ]?|[ًٌٍ])$", word) and base_next.startswith("ب")) or re.search(r"نْ?ب", word):
            rules_found.append({"phrase": pair, "rule": "إقلاب (قلب النون/التنوين ميماً قبل الباء)"})

        # 2. النون الساكنة والتنوين
        if (re.search(r"نْ$", word) or re.search(r"[ًٌٍ][اوى]?$", word)) and first_next:
            if first_next in THROAT_LETTERS:
                rules_found.append({"phrase": pair, "rule": "إظهار حلقي"})
            elif first_next in IDGHAM_GHUNNAH:
                rules_found.append({"phrase": pair, "rule": "إدغام بغنة (حركتان)"})
            elif first_next in IDGHAM_NO_GHUNNAH:
                rules_found.append({"phrase": pair, "rule": "إدغام بلا غنة"})
            elif first_next in IKHFA_LETTERS:
                rules_found.append({"phrase": pair, "rule": "إخفاء حقيقي"})

        # 3. الميم الساكنة
        if re.search(r"مْ$", word) and first_next:
            if first_next == "ب":
                rules_found.append({"phrase": pair, "rule": "إخفاء شفوي"})
            elif first_next == "م":
                rules_found.append({"phrase": pair, "rule": "إدغام مثلين صغير"})
            else:
                rules_found.append({"phrase": pair, "rule": "إظهار شفوي"})

        # 4. الغنة المشددة
        if re.search(r"[نم]ّ", word):
            rules_found.append({"phrase": word, "rule": "غنة مشددة (حركتان)"})

        # 5. القلقلة
        if re.search(r"[قطبجد]ْ", word) or (i == len(words) - 1 and base_word and base_word[-1] in QALQALAH_LETTERS):
            rules_found.append({"phrase": word, "rule": "قلقلة"})

        # 6. المد الفرعي
        if "\u0653" in word or "آ" in word:
            rules_found.append({"phrase": word, "rule": "مد فرعي (٤–٦ حركات)"})

        # 7. لام لفظ الجلالة
        if "الله" in base_word or "لله" in base_word:
            prev_word = words[i - 1] if i > 0 else ""
            is_light = ("لله" in base_word) or bool(re.search(r"ِ$", prev_word))
            phrase = f"{prev_word} {word}" if (prev_word and "لله" not in base_word) else word
            rules_found.append({
                "phrase": phrase,
                "rule": "ترقيق لام لفظ الجلالة" if is_light else "تفخيم لام لفظ الجلالة",
            })

    seen = set()
    unique_rules = []
    for item in rules_found:
        key = (item["phrase"], item["rule"])
        if key not in seen:
            seen.add(key)
            unique_rules.append(item)
    return unique_rules
