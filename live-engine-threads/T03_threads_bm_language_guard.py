#!/usr/bin/env python3
# ==============================================================================
# PROJEK: PS2-RETRO-NOSTALGIA - MODUL PENGAWAL BAHASA MELAYU MALAYSIA (T03)
# LOKASI: /home/braderdin/ps2-retro-nostalgia/live-engine-threads/T03_threads_bm_language_guard.py
#
# FUNGSI UTAMA:
# 1. Kamus rasmi penukaran kosa kata Indonesia, frasa terjemahan kaku, serta
#    perkataan rosak/pelik model 4B kepada Bahasa Melayu harian Malaysia
#    (`INDONESIAN_TO_BM_DICT`, `AWKWARD_PHRASE_TO_BM_DICT`, `GARBLED_WORD_FIX_DICT`).
# 2. Pembersih output LLM (`scrub_indonesian_to_bm`) yang membuang blok <think>,
#    menukar kata ganti nama Indonesia (`aku/saya` -> `min` sambil memelihara
#    imbuhan `-ku` seperti `membuatku`), dan mengekalkan gaya sembang santai MY.
# 3. Pengesah kualiti bahasa (`validate_clean_bm_text`) untuk menolak ayat yang
#    mengandungi perkataan pelik/cacat atau sisa bahasa Indonesia sebelum terbit.
# 4. Pengesan, pengelas segmen & penilai keutamaan pengguna Malaysia
#    (`is_genuine_malay_post`, `is_non_malaysian_regional_text`, `evaluate_malaysian_priority`).
# ==============================================================================

import re
from typing import Dict, List, Set, Tuple

# Kamus utama kosa kata Indonesia -> Bahasa Melayu harian Malaysia
INDONESIAN_TO_BM_DICT: Dict[str, str] = {
    "sore": "petang",
    "dinosaurus": "dinosaur",
    "balapan": "perlumbaan",
    "ribet": "rumit",
    "ayo": "jom",
    "yuk": "jom",
    "bisa": "boleh",
    "banget": "sangat",
    "nggak": "tak",
    "gak": "tak",
    "enggak": "tak",
    "ngak": "tak",
    "udah": "dah",
    "sudah": "dah",
    "capek": "penat",
    "cape": "penat",
    "kangen": "rindu",
    "bareng": "bersama",
    "nongkrong": "lepak",
    "ngopi": "minum kopi",
    "gimana": "macam mana",
    "bentar": "sekejap",
    "sebentar": "sekejap",
    "doang": "sahaja",
    "aja": "je",
    "mending": "lebih baik",
    "mendingan": "lebih baik",
    "sembari": "sambil",
    "bikin": "buat",
    "gampang": "senang",
    "cobain": "cuba",
    "coba": "cuba",
    "cocok": "sesuai",
    "kalian": "korang",
    "anda": "korang",
    "keren": "hebat",
    "seru": "menarik",
    "keseruan": "keseronokan",
    "beda": "berbeza",
    "berbeda": "berbeza",
    "autentik": "asli",
    "nyata": "sebenar",
    "intens": "sengit",
    "legendaris": "legenda",
    "misterius": "misteri",
    "tetesan": "titisan",
    "tetes": "titis",
    "menengok": "menonton",
    "pasal": "tentang",
    "kulkas": "peti sejuk",
    "berantakan": "berselerak",
    "uang": "duit",
    "lemari": "almari",
    "kayak": "macam",
    "kalo": "kalau",
    "pake": "guna",
    "pakai": "guna",
    "teman-teman": "kawan-kawan",
    "temen": "kawan",
    "teman": "kawan",
    "beneran": "betul-betul",
    "bener": "betul",
    "emang": "memang",
    "sih": "lah",
    "dong": "lah",
    "deh": "lah",
    "nih": "ni",
    "tuh": "tu",
    "gue": "min",
    "gw": "min",
    "lo": "korang",
    "lu": "korang",
    "kamu": "korang",
    "jadul": "klasik",
    "gokil": "hebat",
    "kocak": "kelakar",
    "mantul": "padu",
    "cuan": "untung",
    "mager": "malas gerak",
    "baper": "terbawa perasaan",
    "ongkir": "kos pos",
    "hp": "telefon",
    "ponsel": "telefon",
    "komputer jinjing": "komputer riba",
    "kartu memori": "memory card",
    "stik": "controller",
    "kaset": "CD game",
    "ketahuan": "dapat tahu",
    "kriminal": "penjenayah",
    "sensasi": "rasa",
    "sedemikian": "begitu",
    "kerusakan": "kerosakan",
    "rusak": "rosak",
    "maupun": "mahupun",
    "menantang": "mencabar",
    "dilewatkan": "dilepaskan",
    "melewatkan": "melepaskan",
    "kepribadian": "perwatakan",
    "bawahan": "orang suruhan",
    "bawaan": "terbina",
    "beresonans": "bergema",
    "beresonansi": "bergema",
    "melaju": "memecut",
    "kekompakan": "keserasian",
    "sering": "selalu",
    "tertawa": "gelak",
    "karakter": "watak",
    "kustom": "ubah suai",
    "nitrus": "nitro",
    "mengendalikan": "mengawal",
    "merasakan": "merasai",
    "memasuki": "memulakan",
    "pertarungan": "pertempuran",
}

# Kamus pembaikan perkataan rosak/typo halusinasi model 4B
GARBLED_WORD_FIX_DICT: Dict[str, str] = {
    "punyeran": "punya",
    "sajan": "haiwan",
    "sebalihnya": "sebaliknya",
    "tengam": "tengok",
    "tengap": "tengok",
    "citer": "cerita",
    "tempak": "tempat",
    "kesedih": "sedih",
    "sereis": "siri",
    "membalikkan": "mengubah",
}

# Pembaikan frasa berbilang perkataan & terjemahan literal kaku
AWKWARD_PHRASE_TO_BM_DICT: Dict[str, str] = {
    "nggak usah": "tak payah",
    "gak usah": "tak payah",
    "enggak usah": "tak payah",
    "tidak usah": "tak payah",
    "terima kasih banyak": "terima kasih",
    "benda mati": "tersadai",
    "konsol masa emas": "konsol legenda",
    "era emas permainan": "zaman kegemilangan permainan",
    "pakej keselamatan": "sistem sekuriti",
    "dicantum semasa produksi awal": "dipasang terus dari kilang",
    "teknologi serba digital hari ini": "cara moden hari ni",
    "menyebabkan keputusasaan": "membuatkan ramai buntu",
    "waktu terbaikmu": "masa terbaik korang",
    "selamat sore": "selamat petang",
    "menunggang kereta": "memandu kereta",
    "selamat malam semua": "selamat malam geng",
    "apa kabar": "apa khabar",
    "kabar baik": "khabar baik",
    "gang-gang kriminal": "kumpulan samseng",
    "gang kriminal": "kumpulan samseng",
    "dalam hati kami semua": "dalam ingatan kita semua",
    "tak ada apa-apa": "memang lain macam seronoknya",
    "tahun lalu": "pada zamannya",
}

# Senarai hitam perkataan pelik / sisa slanga tegar yang memicu penjanaan semula LLM
FORBIDDEN_WEIRD_OR_ID_TOKENS: Set[str] = {
    "punyeran", "sajan", "sebalihnya", "tengam", "tengap", "kesedih", "sereis",
    "nggak", "enggak", "banget", "gimana", "doang", "kalian", "gue", "gw",
    "wkwk", "wkwkwk", "anjir", "anjay", "menfess", "gabut", "mager", "baper",
}

MALAYSIA_SEGMENT_RULES: Dict[str, Tuple[str, ...]] = {
    "AFFILIATE_SHOPEE_MY": (
        "shopee", "shope.ee", "lazada", "tiktok shop", "beg kuning",
        "racun shopee", "link bio", "voucher", "parcel", "pos laju",
        "j&t", "spx", "affiliate", "checkout", "free shipping",
    ),
    "PENIAGA_KECIL_MY": (
        "preloved", "bundle", "dropship", "stokis", "ready stock",
        "niaga", "bisnes", "order", "pm tepi", "dm tepi", "bazar",
        "kuih raya", "kek batik", "sambal", "cod", "agent sah",
    ),
    "BERITA_SEMASA_MY": (
        "malaysiakini", "astro awani", "bernama", "sinar harian",
        "amanz", "soyacincau", "paultan", "kwsp", "lhdn", "jpj",
        "kkm", "sprm", "unifi", "rtm", "utusan", "berita harian",
        "harian metro", "buletin utama", "bank negara", "tabung haji",
    ),
    "POLITIK_DASAR_MY": (
        "pmx", "anwar", "rafizi", "khairy", "syed saddiq",
        "anthony loke", "hannah yeoh", "fahmi fadzil", "parlimen", "madani",
        "ringgit", "subsidi", "belanjawan", "ekonomi", "kabinet", "dewan rakyat",
    ),
    "SUKAN_MALAYSIA_MY": (
        "jdt", "harimau malaya", "selangor fc", "terengganu fc", "sabah fc",
        "badminton", "lee zii jia", "aaron chia", "sepang", "motogp",
        "liga super", "piala malaysia", "bukit jalil", "arif aiman", "faisal halim",
    ),
    "AUTOMOTIF_GAJET_MY": (
        "myvi", "proton", "perodua", "bezza", "axia", "kapcai",
        "banjir", "puspakom", "roadtax", "gajet", "x50", "saga",
    ),
    "MAKANAN_LEPAK_MY": (
        "nasi lemak", "teh tarik", "roti canai", "mamak", "nasi kandar",
        "kuey teow", "ayam gepuk", "kopi ais", "satay", "rendang",
        "laksa", "nasi kerabu", "milo ais", "pisang goreng", "pasar malam",
    ),
    "RETRO_GAMING_MY": (
        "ps2", "playstation 2", "ps1", "playstation 1", "psx", "psp", "opl", "fmcb",
        "opentuna", "fortuna", "dualshock", "memory card", "anbernic", "rg35xx",
        "miyoo mini", "retroid", "retro", "emulator", "winning eleven", "gta",
    ),
    "CERITA_VIRAL_MY": (
        "cerita", "kisah", "luahan", "seram", "lawak", "viral",
        "netizen", "warganet", "uitm", "ukm", "upm", "utm",
        "kahwin", "kenduri", "gaji", "kerja", "rumah", "kucing",
    ),
}

MALAYSIA_LOCATION_CULTURE_SIGNALS: Tuple[str, ...] = (
    "malaysia", "kuala lumpur", "selangor", "johor", "johor bahru", "penang",
    "pulau pinang", "sarawak", "sabah", "perak", "kedah", "kelantan",
    "terengganu", "pahang", "melaka", "negeri sembilan", "putrajaya",
    "cyberjaya", "shah alam", "petaling jaya", "subang", "subang jaya",
    "cheras", "ampang", "rawang", "klang", "kajang", "bangi", "puchong",
    "ipoh", "kuantan", "kuching", "kota kinabalu", "miri", "sibu",
    "alor setar", "sungai petani", "kota bharu", "kuala terengganu",
    "seremban", "batu pahat", "muar", "kluang", "ringgit", "myr", "rm",
    "nasi lemak", "teh tarik", "roti canai", "mamak", "nasi kandar",
    "harimau malaya", "jdt", "buletin utama", "astro awani", "bernama",
    "malaysiakini", "sinar harian", "perodua", "proton", "myvi", "bezza",
    "shopee malaysia", "lazada malaysia", "duitnow", "touch n go", "tng",
    "kedai mamak", "pasar malam", "budak 90an", "budak 2000an", "zaman sekolah",
    "kwsp", "lhdn", "jpj", "kkm", "pmx", "madani", "uitm",
)

MALAY_CORE_WORDS: Tuple[str, ...] = (
    "aku", "kau", "engkau", "saya", "awak", "korang", "min", "admin",
    "dia", "beliau", "mereka", "kita", "kami", "geng", "abang", "akak",
    "kak", "adik", "pakcik", "makcik", "ini", "itu", "sini", "situ", "sana",
    "yang", "yg", "dan", "atau", "tetapi", "tapi", "tp", "sebab", "sbb",
    "kerana", "kalau", "kalu", "klu", "jika", "bila", "masa", "waktu",
    "untuk", "utk", "dengan", "dgn", "pada", "kepada", "daripada",
    "dari", "dalam", "dlm", "atas", "bawah", "depan", "belakang", "dekat",
    "dkt", "kat", "macam", "mcm", "seperti", "tentang", "tak",
    "tidak", "takde", "tiada", "bukan", "jangan", "jgn", "belum",
    "dah", "sedang", "tengah", "akan", "nak", "hendak", "mahu", "boleh",
    "blh", "dapat", "dpt", "kena", "mesti", "wajib", "perlu", "patut",
    "harus", "pernah", "sentiasa", "selalu", "jarang", "ada", "jadi",
    "buat", "bagi", "ambil", "ambik", "pergi", "balik", "datang", "sampai",
    "keluar", "masuk", "naik", "turun", "beli", "jual", "bayar", "cari",
    "jumpa", "tengok", "tgk", "lihat", "dengar", "cakap", "kata", "tanya",
    "jawab", "tahu", "tau", "faham", "ingat", "lupa", "rasa", "suka",
    "sayang", "marah", "penat", "letih", "lapar", "kenyang", "haus",
    "ngantuk", "mengantuk", "tidur", "bangun", "kerja", "keje", "cuti",
    "rehat", "main", "layan", "sembang", "lepak", "makan", "minum",
    "masak", "jalan", "hujan", "panas", "sejuk", "hari", "pagi", "petang",
    "malam", "esok", "semalam", "tadi", "sekarang", "skrg", "nanti",
    "minggu", "bulan", "tahun", "orang", "org", "rakyat", "negara",
    "negeri", "kampung", "bandar", "rumah", "kedai", "kereta", "motor",
    "duit", "harga", "murah", "mahal", "bagus", "baik", "elok", "cantik",
    "lawa", "padu", "syok", "sedap", "teruk", "susah", "senang", "mudah",
    "cepat", "lambat", "besar", "kecil", "kecik", "banyak", "byk", "sikit",
    "kurang", "lebih", "penuh", "kosong", "baru", "baharu", "lama",
    "betul", "salah", "memang", "mmg", "sangat", "sgt", "amat", "paling",
    "agak", "cuma", "sahaja", "saja", "jugak", "juga", "pun", "pulak",
    "pula", "weh", "wei", "kot", "alhamdulillah", "insyaallah",
    "assalamualaikum", "terima", "kasih", "best", "nostalgia", "legend",
)

_RE_FOREIGN_SCRIPTS = re.compile(
    r"["
    r"\u0102\u0103\u00C2\u00E2\u0110\u0111\u00CA\u00EA\u00D4\u00F4\u01A0\u01A1\u01AF\u01B0"
    r"\u1EA0-\u1EF9"
    r"\u00C3\u00E3\u00D5\u00F5\u00C7\u00E7\u00D1\u00F1"
    r"\u011E\u011F\u015E\u015F\u0130\u0131"
    r"\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF"
    r"\u0400-\u04FF"
    r"\u0E00-\u0E7F"
    r"\u0600-\u06FF"
    r"]"
)

_RE_ID_REGIONAL_SIGNALS = re.compile(
    r"(?:\.id\b|\b(?:"
    r"indonesia|jakarta|bandung|surabaya|yogyakarta|jogja|medan|makassar|semarang|padang|"
    r"palembang|bali|kalimantan|sulawesi|papua|sumatera|jawa barat|jawa tengah|jawa timur|"
    r"kabupaten|provinsi|pemprov|pemkot|pilkada|bupati|gubernur|dpr ri|kpu ri|"
    r"jokowi|prabowo|anies|ganjar|bmkg|bps|rupiah|wib|wita|wit|warteg|menfess|kuy|"
    r"indomaret|alfamart|ojol|gojek|tokopedia|blibli|bukalapak|kominfo|bumn|pertamina|"
    r"telkomsel|indosat|transjakarta|jabodetabek|tangerang|bekasi|depok|bogor|malang|"
    r"surakarta|denpasar|balikpapan|samarinda|manado|lampung|banten|wkwkwk|anjir|anjay|"
    r"mbak|mas|ongkir|bimtek|opd|gacor|slot|rtp|toto|parlay|situs|jateng|jatim|jabar|"
    r"rp\s?\d"
    r")\b)",
    re.IGNORECASE,
)

_RE_MALAY_CORE = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in MALAY_CORE_WORDS) + r")\b",
    re.IGNORECASE,
)
_RE_MY_LOC_CULTURE = re.compile(
    r"\b(?:" + "|".join(re.escape(w) for w in MALAYSIA_LOCATION_CULTURE_SIGNALS) + r")\b",
    re.IGNORECASE,
)
_SEGMENT_PATTERNS: Dict[str, re.Pattern[str]] = {
    seg: re.compile(r"\b(?:" + "|".join(re.escape(w) for w in kws) + r")\b", re.IGNORECASE)
    for seg, kws in MALAYSIA_SEGMENT_RULES.items()
}

_COMBINED_WORD_MAP: Dict[str, str] = {}
_COMBINED_WORD_MAP.update(INDONESIAN_TO_BM_DICT)
_COMBINED_WORD_MAP.update(GARBLED_WORD_FIX_DICT)

_SORTED_PHRASES: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v)
    for k, v in sorted(AWKWARD_PHRASE_TO_BM_DICT.items(), key=lambda x: len(x[0]), reverse=True)
]
_SORTED_WORDS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v)
    for k, v in sorted(_COMBINED_WORD_MAP.items(), key=lambda x: len(x[0]), reverse=True)
]
_RE_FIRST_PERSON_PRONOUN = re.compile(r"\b(?:aku|saya)\b", re.IGNORECASE)


def _preserve_case(matched: str, replacement: str) -> str:
    if matched.isupper() and len(matched) > 1:
        return replacement.upper()
    if matched[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


def normalize_mojibake_text(text: str) -> str:
    """Membaiki aksara mojibake UTF-8/Windows-1252 biasa dalam medan sinopsis SQLite."""
    if not text:
        return ""
    fixes = {
        "â€™": "'",
        "â€˜": "'",
        "â€œ": '"',
        "â€\x9d": '"',
        "â€": '"',
        "â€“": "-",
        "â€”": "-",
        "â€¦": "...",
        "’": "'",
        "‘": "'",
        "“": '"',
        "”": '"',
        "—": "-",
        "–": "-",
        "…": "...",
    }
    out = text
    for bad, good in fixes.items():
        out = out.replace(bad, good)
    return re.sub(r"\s+", " ", out).strip()


def scrub_indonesian_to_bm(
    text: str,
    replace_first_person: bool = True,
    strip_emojis: bool = True,
    strip_hashtags: bool = True,
) -> str:
    """
    Membersihkan output mentah LLM dan menukar istilah Indonesia atau perkataan rosak
    kepada Bahasa Melayu Malaysia yang semula jadi sambil mengekalkan imbuhan `-ku`.
    """
    if not text:
        return ""

    cleaned = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"```[a-zA-Z]*\s*|```\s*", "", cleaned)
    cleaned = normalize_mojibake_text(cleaned)

    if strip_emojis:
        cleaned = re.sub(
            r"[\U00010000-\U0010ffff\uD800-\uDBFF\uDC00-\uDFFF\u2600-\u26FF\u2700-\u27BF]",
            "",
            cleaned,
        )

    if strip_hashtags:
        cleaned = re.sub(r"#\w+", "", cleaned)

    cleaned = cleaned.strip().strip('"').strip("'")

    for pat, rep in _SORTED_PHRASES:
        cleaned = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), cleaned)

    for pat, rep in _SORTED_WORDS:
        cleaned = pat.sub(lambda m, r=rep: _preserve_case(m.group(0), r), cleaned)

    if replace_first_person:
        cleaned = _RE_FIRST_PERSON_PRONOUN.sub(
            lambda m: _preserve_case(m.group(0), "min"),
            cleaned,
        )

    cleaned = re.sub(r"\s+([,.!?])", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def validate_clean_bm_text(text: str) -> Tuple[bool, str]:
    """
    Mengesahkan teks bersih daripada aksara asing, perkataan pelik/cacat, atau
    pengulangan perkataan melampau sebelum diterima untuk diterbitkan.
    """
    if not text or len(text.strip()) < 20:
        return False, "TERLALU_PENDEK"
    if _RE_FOREIGN_SCRIPTS.search(text):
        return False, "AKSARA_ASING"

    tokens = re.findall(r"[A-Za-z]+", text.lower())
    freq: Dict[str, int] = {}
    for tok in tokens:
        if tok in FORBIDDEN_WEIRD_OR_ID_TOKENS:
            return False, f"PERKATAAN_PELIK:{tok}"
        if len(tok) >= 7 and tok.endswith(("eran", "nyeran", "nyalahin")):
            return False, f"IMBUHAN_PELIK:{tok}"
        if len(tok) > 4:
            freq[tok] = freq.get(tok, 0) + 1
            if freq[tok] > 5:
                return False, f"ULANGAN_BERLEBIHAN:{tok}"

    return True, "OK"


def has_foreign_script_or_language(text: str) -> bool:
    if not text:
        return False
    return bool(_RE_FOREIGN_SCRIPTS.search(text))


def is_non_malaysian_regional_text(text: str) -> bool:
    """Mengesan teks/akaun wilayah atau slanga tegar Indonesia supaya tidak tersalah balas."""
    if not text:
        return False
    low = text.lower()
    if ".my.id" in low:
        return True
    if "malaysia" in low or re.search(r"\.my(?:\b|$)", low):
        return False
    return bool(_RE_ID_REGIONAL_SIGNALS.search(text))


def detect_malaysian_segment(text: str) -> str:
    """Mengesan segmen komuniti Malaysia (Berita, Politik, Sukan, Affiliate, Peniaga, Cerita, dll.)."""
    best_seg = "KOMUNITI_HARIAN_MY"
    best_hits = 0
    for seg, pat in _SEGMENT_PATTERNS.items():
        hits = len({m.group(0).lower() for m in pat.finditer(text)})
        if hits > best_hits:
            best_hits = hits
            best_seg = seg
    return best_seg


def is_genuine_malay_post(text: str, has_images: bool = False) -> bool:
    """Mengesahkan hantaran ditulis dalam Bahasa Melayu Malaysia (atau komuniti MY)."""
    if not text or has_foreign_script_or_language(text):
        return False

    cleaned = re.sub(r"https?://\S+|@[A-Za-z0-9._-]+|#\w+", " ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    min_chars = 6 if has_images else 10
    if len(cleaned) < min_chars:
        return False

    malay_hits: Set[str] = {m.group(0).lower() for m in _RE_MALAY_CORE.finditer(cleaned)}
    has_my_signal = bool(_RE_MY_LOC_CULTURE.search(text)) or (".my" in text.lower())

    if len(malay_hits) >= 2:
        return True
    if len(malay_hits) >= 1 and has_my_signal:
        return True
    if has_my_signal and detect_malaysian_segment(text) != "KOMUNITI_HARIAN_MY":
        return True

    return False


def evaluate_malaysian_priority(
    post_text: str,
    username: str = "",
    bio_text: str = "",
    has_images: bool = False,
) -> Tuple[bool, int, str, str]:
    """
    Menilai sama ada hantaran & penulis layak dibalas dan memberi skor keutamaan Malaysia.
    Memulangkan: (layak_balas, skor_keutamaan, label_pengesahan, segmen_komuniti)
    """
    blob = f"{username} {bio_text} {post_text}".strip()
    if has_foreign_script_or_language(post_text):
        return False, 0, "AKSARA_ASING", "NONE"
    if is_non_malaysian_regional_text(blob):
        return False, 0, "WILAYAH_INDONESIA", "NONE"
    if not is_genuine_malay_post(post_text, has_images=has_images):
        return False, 0, "BUKAN_BM_MY", "NONE"

    malay_hits = len({m.group(0).lower() for m in _RE_MALAY_CORE.finditer(post_text)})
    my_loc_hits = len({m.group(0).lower() for m in _RE_MY_LOC_CULTURE.finditer(blob)})
    segment = detect_malaysian_segment(blob)

    score = 30
    score += min(6, malay_hits) * 8
    score += min(4, my_loc_hits) * 18
    if segment != "KOMUNITI_HARIAN_MY":
        score += 15
    if username.lower().endswith(".my") or "my" in username.lower():
        score += 20

    tag = "MY_VERIFIED" if (my_loc_hits > 0 or ".my" in username.lower()) else "BM_MALAYSIA"
    return True, score, tag, segment
