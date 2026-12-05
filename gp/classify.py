"""Assign each story one top-level IPTC Media Topic with keyword rules. No language model.

- Keywords are written as plain words or phrases and pass through the same
  tokenizer as headlines (normalization + light stemming), so "الانتخابات"
  and "انتخابات" match the same rule, as do "attack" and "attacks".
- Every article of a story votes: a keyword in the title counts TITLE_WEIGHT,
  in the snippet 1. The topic with the highest total wins.
- A tie for first place goes to the topic earlier in PRIORITY (the more
  specific or urgent one: a drowning in a storm is a disaster before weather).
- A story under MIN_SCORE stays unclassified (iptc_code NULL) and shows in the
  review view `review_unclassified`.
"""
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta

from .cluster import MAX_STORY_HOURS, tokens
from .timeutil import to_iso, utcnow

TITLE_WEIGHT = 2
MIN_SCORE = 2  # at least one title hit, or two snippet hits

PRIORITY = [
    "medtop:03000000", "medtop:16000000", "medtop:02000000", "medtop:15000000", "medtop:07000000",
    "medtop:17000000", "medtop:06000000", "medtop:04000000", "medtop:11000000", "medtop:09000000",
    "medtop:05000000", "medtop:12000000", "medtop:13000000", "medtop:01000000", "medtop:14000000",
    "medtop:08000000", "medtop:10000000",
]

KEYWORDS = {
    "medtop:01000000": {  # arts, culture, entertainment and media
        "en": ["music", "musician", "singer", "album", "film", "movie", "cinema", "actor", "actress", "art",
               "artist", "museum", "exhibition", "festival", "book", "novel", "author", "theatre", "opera",
               "heritage", "unesco", "media", "channel", "broadcaster", "journalist", "journalists",
               "newspaper", "television", "tv", "documentary", "celebrity", "on air"],
        "ar": ["فن", "فنان", "فنانة", "الموسيقى", "موسيقي", "مغني", "أغنية", "فيلم", "السينما", "ممثل",
               "متحف", "معرض", "مهرجان", "كتاب", "رواية", "روائي", "المسرح", "التراث", "اليونسكو", "الإعلام",
               "صحفي", "صحفيين", "قناة", "تلفزيون", "وثائقي", "العود", "الزليج"],
    },
    "medtop:16000000": {  # conflict, war and peace
        "en": ["war", "military", "troops", "army", "missile", "drone strike", "airstrike", "air strike",
               "shelling", "bombardment", "ceasefire", "truce", "peace talks", "peace deal", "invasion",
               "insurgent", "militia", "rebels", "frontline", "front line", "hostages", "air defences",
               "air defenses", "drones and missiles", "russian attack", "russian strikes", "israeli attacks", "projectile",
               "occupation", "settlers", "armed forces", "nuclear deterrence", "soldiers", "combat"],
        "ar": ["حرب", "الحرب", "عسكري", "عسكرية", "الجيش", "جيش", "قوات", "صاروخ", "صواريخ", "مسيرة", "مسيرات",
               "قصف", "غارة", "غارات", "هدنة", "وقف إطلاق النار", "مفاوضات السلام", "اجتياح", "اشتباكات",
               "مسلحين", "مليشيا", "ميليشيا", "الجبهة", "رهائن", "أسرى", "احتلال", "مستوطنون", "مستوطنين",
               "الدفاعات الجوية", "ضباط", "جنود", "اغتيال", "هجوم روسي", "عملية عسكرية", "تدريب عسكري"],
    },
    "medtop:02000000": {  # crime, law and justice
        "en": ["court", "trial", "judge", "jury", "guilty", "convicted", "sentence", "sentenced", "murder",
               "police", "arrested", "arrest", "charged", "prosecutor", "lawsuit", "rapist", "killer",
               "criminal damage", "fraud", "corruption", "spy", "espionage", "denies murder", "testimony",
               "inquiry", "lawyer", "supreme court", "jail", "prison", "speeding", "smuggling"],
        "ar": ["محكمة", "المحكمة", "محاكمة", "قاض", "القضاء", "حكم بالسجن", "السجن", "سجين", "معتقل",
               "اعتقال", "الشرطة", "شرطة", "جريمة", "قتل عمد", "مدان", "إدانة", "النيابة", "فساد", "احتيال",
               "تهريب", "تجسس", "جاسوس", "دعوى", "محامي", "الإفراج عن"],
    },
    "medtop:03000000": {  # disaster, accident and emergency incident
        "en": ["earthquake", "flood", "floods", "flooding", "wildfire", "landslide", "tsunami", "hurricane",
               "cyclone", "typhoon", "crash", "accident", "drowned", "drowns", "explosion", "fire", "collapse",
               "rescue", "missing after", "feared dead", "shipwreck", "migrant boat", "derailed", "evacuated"],
        "ar": ["زلزال", "فيضان", "فيضانات", "سيول", "حريق", "حرائق", "انهيار", "تحطم", "حادث", "حادث سير",
               "غرق", "غرقى", "انفجار", "إنقاذ", "مفقودين", "خطأ عرضي", "كارثة", "إعصار", "عاصفة", "انزلاق"],
    },
    "medtop:04000000": {  # economy, business and finance
        "en": ["economy", "economic", "market", "markets", "stocks", "shares", "investors", "inflation",
               "interest rate", "budget", "gdp", "recession", "trade", "tariff", "tariffs", "sanctions",
               "company", "companies", "firm", "firms", "deal", "prices", "petrol prices", "oil", "bank",
               "billion", "$", "£", "blockade", "exports", "imports", "revenue", "profit", "ceo", "electricity"],
        "ar": ["اقتصاد", "الاقتصاد", "اقتصادي", "اقتصادية", "السوق", "أسواق", "الأسهم", "البورصة", "التضخم",
               "الفائدة", "الميزانية", "الموازنة", "تجارة", "التجارة", "رسوم جمركية", "عقوبات", "شركة", "شركات",
               "صفقة", "أسعار", "النفط", "الغاز", "البنك", "مليار", "مليون دولار", "الاستثمار", "صادرات",
               "واردات", "الطاقة", "البنية التحتية للطاقة", "السيارات", "راتب"],
    },
    "medtop:05000000": {  # education
        "en": ["school", "schools", "pupils", "students", "university", "universities", "ofsted", "teachers",
               "exam", "exams", "education", "curriculum"],
        "ar": ["مدرسة", "مدارس", "طلاب", "تلاميذ", "جامعة", "الجامعات", "التعليم", "المعلمين", "امتحانات"],
    },
    "medtop:06000000": {  # environment
        "en": ["climate", "climate change", "emissions", "carbon", "pollution", "drought", "biodiversity",
               "deforestation", "el nino", "global warming", "conservation", "wildlife"],
        "ar": ["المناخ", "التغير المناخي", "تغير المناخ", "الانبعاثات", "الكربون", "التلوث", "الجفاف",
               "التصحر", "النينيو", "الاحتباس الحراري", "البيئة"],
    },
    "medtop:07000000": {  # health
        "en": ["health", "hospital", "hospitals", "flu", "virus", "outbreak", "vaccine", "disease", "patients",
               "nhs", "doctors", "measles", "cancer", "pandemic", "symptoms"],
        "ar": ["الصحة", "صحي", "مستشفى", "المستشفيات", "إنفلونزا", "فيروس", "وباء", "تفشي", "لقاح", "مرض",
               "مرضى", "الحصبة", "الكوليرا", "السرطان", "أطباء", "العطش"],
    },
    "medtop:08000000": {  # human interest
        "en": ["relatives", "family say", "grieves", "survivor"],
        "ar": ["قصة إنسانية", "تروي", "عائلة"],
    },
    "medtop:09000000": {  # labor
        "en": ["workers", "labour", "labor", "union", "unions", "walkout", "wages", "jobs", "unemployment",
               "layoffs", "farm workers"],
        "ar": ["عمال", "العمال", "نقابة", "إضراب", "الأجور", "البطالة", "وظائف", "تسريح", "عرض العمل"],
    },
    "medtop:10000000": {  # lifestyle and leisure
        "en": ["travel", "tourism", "fashion", "recipe", "restaurant", "holiday", "wellbeing"],
        "ar": ["سياحة", "السفر", "أزياء", "مطبخ", "عطلة"],
    },
    "medtop:11000000": {  # politics and government
        "en": ["election", "elections", "electoral", "vote", "voters", "ballots", "parliament", "lawmakers",
               "mps", "senate", "congress", "government", "minister", "president", "prime minister",
               "coalition", "party", "opposition", "democrats", "republicans", "far-right", "far right",
               "policy", "legislation", "bill", "un chief", "diplomatic", "summit", "embassy", "leader", "leadership"],
        "ar": ["انتخابات", "الانتخابات", "انتخابية", "الرئاسة", "رئاسية", "البرلمان", "نواب", "الكونغرس",
               "مجلس الشيوخ", "الحكومة", "حكومة", "وزير", "الرئيس", "رئيس الوزراء", "ائتلاف", "حزب", "المعارضة",
               "اليمين", "قانون", "مشروع قانون", "دبلوماسي", "قمة", "السفارة", "الاعتراف بفلسطين", "المرشح", "مفاوضات"],
    },
    "medtop:12000000": {  # religion
        "en": ["church", "churches", "mosque", "islam", "muslims", "christian", "jewish", "pope", "imam",
               "scholar", "preacher", "religious"],
        "ar": ["كنيسة", "كنيستين", "كنائس", "مسجد", "الإسلام", "مسلمو", "المسلمين", "مسيحي", "البابا",
               "إمام", "داعية", "شيخ", "ديني", "الأقصى"],
    },
    "medtop:13000000": {  # science and technology
        "en": ["ai", "artificial intelligence", "technology", "tech", "cyber", "cybersecurity",
               "cyber security", "quantum", "encryption", "chip", "chips", "software", "space", "satellite",
               "research", "scientists", "study", "data"],
        "ar": ["الذكاء الاصطناعي", "التكنولوجيا", "تكنولوجيا", "تقنية", "سيبراني", "الأمن السيبراني",
               "رقائق", "الفضاء", "الأقمار الاصطناعية", "علماء", "دراسة", "بحث علمي"],
    },
    "medtop:14000000": {  # society
        "en": ["migrants", "migrant", "migration", "refugees", "asylum", "poverty", "homeless", "displaced",
               "discrimination", "racism", "marginalised", "rights", "human rights", "children", "women"],
        "ar": ["المهاجرين", "مهاجرين", "الهجرة", "اللاجئين", "لاجئين", "النازحين", "النزوح", "مخيمات",
               "الفقر", "التمييز", "حقوق", "حقوق الإنسان", "الأطفال", "المرأة", "مواطنة", "إنسانية"],
    },
    "medtop:15000000": {  # sport
        "en": ["football", "soccer", "rugby", "cricket", "tennis", "formula 1", "f1", "olympics", "world cup",
               "league", "premier league", "champions league", "match", "coach", "goal", "var", "six nations",
               "tests", "players", "taekwondo", "sport", "racing", "man utd", "fifa", "uefa"],
        "ar": ["كرة القدم", "مباراة", "الدوري", "كأس العالم", "المنتخب", "لاعب", "لاعبين", "مدرب", "بطولة",
               "الأولمبية", "رياضة", "الرياضة", "فيفا", "هدف"],
    },
    "medtop:17000000": {  # weather
        "en": ["weather", "storm", "winter storm", "snow", "heatwave", "heat wave", "rain", "temperatures",
               "forecast", "met office"],
        "ar": ["الطقس", "عاصفة", "ثلوج", "أمطار", "موجة حر", "درجات الحرارة", "الأرصاد", "منخفض جوي", "شتاء"],
    },
}


def _compile():
    rules = {}
    for code, by_lang in KEYWORDS.items():
        for lang, words in by_lang.items():
            for w in words:
                toks = tuple(tokens(w, lang))
                if toks:
                    rules.setdefault(lang, []).append((code, toks))
    return rules


RULES = _compile()


def _hits(toks: list[str], lang: str) -> dict[str, int]:
    """Count each topic once per text, however many of its keywords appear."""
    found = set()
    n = len(toks)
    for code, kw in RULES.get(lang, []):
        k = len(kw)
        if code in found:
            continue
        if any(tuple(toks[i:i + k]) == kw for i in range(n - k + 1)):
            found.add(code)
    return {c: 1 for c in found}


def score_story(articles: list[sqlite3.Row]) -> dict[str, int]:
    scores = defaultdict(int)
    for a in articles:
        for code in _hits(tokens(a["title"], a["lang"]), a["lang"]):
            scores[code] += TITLE_WEIGHT
        if a["snippet"]:
            for code in _hits(tokens(a["snippet"], a["lang"]), a["lang"]):
                scores[code] += 1
    return dict(scores)


def choose(scores: dict[str, int]) -> str | None:
    if not scores:
        return None
    top_code, top = min(scores.items(), key=lambda kv: (-kv[1], PRIORITY.index(kv[0])))
    return top_code if top >= MIN_SCORE else None


def classify(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, int]:
    """Classify stories that can still grow, and any that never got a code.
    A closed story that already has a code keeps it."""
    now = now or utcnow()
    since = to_iso(now - timedelta(hours=MAX_STORY_HOURS + 24))
    stats = {"classified": 0, "unclassified": 0}
    stories = conn.execute("SELECT id FROM stories WHERE last_seen >= ? OR iptc_code IS NULL", (since,)).fetchall()
    for s in stories:
        arts = conn.execute("SELECT title, snippet, lang FROM articles WHERE story_id = ?", (s["id"],)).fetchall()
        if not arts:
            continue  # articles already deleted: keep the code it had
        code = choose(score_story(arts))
        conn.execute("UPDATE stories SET iptc_code = ? WHERE id = ?", (code, s["id"]))
        stats["classified" if code else "unclassified"] += 1
    conn.commit()
    return stats
