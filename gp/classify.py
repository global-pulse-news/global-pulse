"""Assign each story one top-level IPTC Media Topic with keyword rules. No language model.

- Keywords are written as plain words or phrases and pass through the same
  tokenizer as headlines (normalization + light stemming), so "الانتخابات"
  and "انتخابات" match the same rule, as do "attack" and "attacks".
- Every article of a story votes: a keyword in the title counts TITLE_WEIGHT,
  in the snippet 1. The topic with the highest total wins.
- A tie for first place goes to the topic earlier in PRIORITY (the more
  specific or urgent one: a drowning in a storm is a disaster before weather).
- A few words are matched as written (EXACT), not by stem, where the stem is
  shared with an unrelated word ("الرياضة" and "الرياض" both stem to "رياض").
- A story under MIN_SCORE stays unclassified (iptc_code NULL) and shows in the
  review view `review_unclassified`.
"""
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta

from .cluster import MAX_STORY_HOURS, tokens
from .normalize import normalize_title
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
               "newspaper", "television", "tv", "documentary", "celebrity", "stars",
               "concert", "oscars", "grammy", "cannes", "painting", "sculpture", "gallery", "comedian",
               "podcast", "streaming", "bestseller", "literature", "poet", "poetry", "archaeology",
               "archeology", "statue", "architecture",
               "culture", "cultural", "pop culture", "artefact", "artefacts", "artifact", "artifacts",
               "prehistoric", "antiquities", "reporter", "reporters", "historical epic",
               "blockbuster", "box office", "director", "eurovision", "composer"],
        "ar": ["فن", "فنان", "فنانة", "الموسيقى", "موسيقي", "مغني", "أغنية", "فيلم", "السينما", "ممثل",
               "متحف", "معرض", "مهرجان", "كتاب", "رواية", "روائي", "المسرح", "التراث", "اليونسكو", "الإعلام",
               "صحفي", "صحفيين", "قناة", "تلفزيون", "وثائقي", "آلة العود", "الزليج",
               "حفل موسيقي", "أوسكار", "لوحة", "نحت", "شعر", "شاعر", "أدب", "مسلسل",
               "دراما", "بودكاست", "إذاعة", "آثار", "أثري", "تمثال", "كوميديا", "مخرج", "ممثلة",
               "بمسلسل", "ملحن", "يوروفيجن", "فرعوني", "بمعبد", "ثقافة", "ثقافي", "ثقافية",
               "موسيقار", "مسرحية"],
    },
    "medtop:16000000": {  # conflict, war and peace
        "en": ["war", "military", "troops", "army", "missile", "drone strike", "airstrike", "air strike",
               "shelling", "bombardment", "ceasefire", "truce", "peace talks", "peace deal", "invasion",
               "insurgent", "militia", "rebels", "frontline", "front line", "hostages", "air defences",
               "air defenses", "drones and missiles", "russian attack", "russian strikes", "israeli attacks", "projectile",
               "occupation", "settlers", "armed forces", "nuclear deterrence", "soldiers", "combat",
               "artillery", "bombing", "clashes", "fighting", "siege", "militants", "gunmen", "weapons",
               "ammunition", "warship", "navy", "fighter jet", "fighter jets", "air raid", "air raids",
               "ambush", "terrorist", "terrorism", "nuclear", "nato", "pentagon", "escalation",
               "retaliation", "tank", "tanks", "submarine", "battlefield", "peacekeeping", "disarmament",
               "hostage", "prisoners of war",
               "bomb", "bombs", "drone", "drones", "explosive", "explosives", "shrapnel", "houthi",
               "houthis", "bab al-mandeb", "strait of hormuz", "isis", "friendly fire", "shootdown",
               "mi6", "intelligence chief", "rubble", "munitions"],
        "ar": ["حرب", "الحرب", "عسكري", "عسكرية", "الجيش", "جيش", "قوات", "صاروخ", "صواريخ", "مسيرة", "مسيرات",
               "قصف", "غارة", "غارات", "هدنة", "وقف إطلاق النار", "مفاوضات السلام", "اجتياح", "اشتباكات",
               "مسلحين", "مليشيا", "ميليشيا", "الجبهة", "رهائن", "أسرى", "احتلال", "مستوطنون", "مستوطنين",
               "الدفاعات الجوية", "ضباط", "جنود", "اغتيال", "هجوم روسي", "عملية عسكرية", "تدريب عسكري",
               "اشتباك", "معركة", "معارك", "حصار", "مقاتلين", "مقاتلون", "أسلحة", "سلاح", "ذخيرة",
               "نووي", "نووية", "مدفعية", "دبابات", "مقاتلات", "طائرات حربية", "كمين", "إرهاب", "إرهابي",
               "الناتو", "البنتاغون", "تصعيد", "اقتحام", "مداهمة", "غارة جوية", "مناورات", "حرب أهلية",
               "متمردين", "متمردون",
               "جندي", "ذخائر", "نزاع", "تنظيم الدولة", "داعش", "نيران صديقة", "أف 16", "إف 16",
               "أسقطت", "مقاتلة", "تتأهب", "تأهب", "استنفار", "القوة الدولية", "مضيق هرمز",
               "أنقاض", "إعادة الإعمار", "جثامين", "خط الانسحاب", "حوثي", "الحوثيين",
               "لتنظيم الدولة", "بتنظيم الدولة", "خلية إرهابية", "مقتل قيادي"],
    },
    "medtop:02000000": {  # crime, law and justice
        "en": ["court", "trial", "judge", "jury", "guilty", "convicted", "sentence", "sentenced", "murder",
               "police", "arrested", "arrest", "charged", "prosecutor", "lawsuit", "rapist", "killer",
               "criminal damage", "fraud", "corruption", "spy", "espionage", "denies murder", "testimony",
               "inquiry", "lawyer", "supreme court", "jail", "prison", "speeding", "smuggling",
               "shooting", "stabbing", "suspect", "suspects", "detained", "custody", "verdict", "appeal",
               "indicted", "indictment", "robbery", "theft", "burglary", "drugs", "cocaine", "trafficking",
               "cartel", "gang", "assault", "kidnapped", "kidnapping", "abducted", "ransom", "extradition",
               "fbi", "interpol", "warrant", "bail", "homicide", "manslaughter", "arson", "bribery",
               "money laundering", "ruling", "tribunal", "attorney", "crime", "criminal", "life sentence",
               "poisoning", "poisoned", "investigation", "sextortion", "extortion", "scam", "scams",
               "seized", "pardon", "pardons", "classified documents", "execution", "firing squad"],
        "ar": ["محكمة", "المحكمة", "محاكمة", "قاض", "القضاء", "حكم بالسجن", "السجن", "سجين", "معتقل",
               "اعتقال", "الشرطة", "شرطة", "جريمة", "قتل عمد", "مدان", "إدانة", "النيابة", "فساد", "احتيال",
               "تهريب", "تجسس", "جاسوس", "دعوى", "محامي", "الإفراج",
               "إطلاق نار", "طعن", "مشتبه", "توقيف", "موقوف", "استئناف", "سرقة", "سطو", "مخدرات",
               "عصابة", "خطف", "اختطاف", "فدية", "إنتربول", "مذكرة توقيف", "رشوة", "غسل أموال",
               "ابتزاز", "تزوير", "قضائي", "قضائية", "جنائي", "جنائية", "متهم", "اتهام", "مؤبد",
               "إعدام", "وزارة العدل",
               "لإعدام", "رميا بالرصاص", "بسجن", "الوثائق السرية", "محقق", "تحقيقات", "يعفو",
               "عفو رئاسي", "إتاوات", "تسمم", "حكم قضائي"],
    },
    "medtop:03000000": {  # disaster, accident and emergency incident
        "en": ["earthquake", "flood", "floods", "flooding", "wildfire", "landslide", "tsunami", "hurricane",
               "cyclone", "typhoon", "crash", "accident", "drowned", "drowns", "explosion", "fire", "collapse",
               "rescue", "missing", "feared dead", "shipwreck", "migrant boat", "derailed", "evacuated",
               "volcano", "eruption", "avalanche", "mudslide", "sinkhole", "tornado", "blizzard", "blaze",
               "plane crash", "train crash", "collision", "capsized", "evacuation", "evacuate",
               "emergency", "disaster", "catastrophe", "fatalities", "blackout", "power outage"],
        "ar": ["زلزال", "فيضان", "فيضانات", "سيول", "حريق", "حرائق", "انهيار", "تحطم", "حادث", "حادث سير",
               "غرق", "غرقى", "انفجار", "إنقاذ", "مفقودين", "خطأ عرضي", "كارثة", "إعصار", "عاصفة", "انزلاق",
               "بركان", "انزلاق أرضي", "انهيار أرضي", "تسونامي", "إجلاء", "طوارئ", "تحطم طائرة",
               "تصادم", "انقلاب حافلة", "انقطاع الكهرباء", "فرق الإنقاذ", "الدفاع المدني", "مصرع",
               "لقوا حتفهم", "لقي حتفه"],
    },
    "medtop:04000000": {  # economy, business and finance
        "en": ["economy", "economic", "market", "markets", "stocks", "shares", "investors", "inflation",
               "interest rate", "budget", "gdp", "recession", "trade", "tariff", "tariffs", "sanctions",
               "company", "companies", "firm", "firms", "deal", "prices", "petrol prices", "oil", "bank",
               "billion", "blockade", "exports", "imports", "revenue", "profit", "ceo", "electricity",
               "business", "finance", "financial", "currency", "dollar", "euro", "gold", "crypto", "bitcoin",
               "central bank", "federal reserve", "imf", "world bank", "debt", "loan", "loans", "tax",
               "taxes", "mortgage", "housing", "airline", "airlines", "aviation", "shipping", "supply chain",
               "factory", "manufacturing", "retail", "consumer", "merger", "acquisition", "billionaire",
               "startup", "price war", "trade war", "energy", "fuel", "gas", "cost of living", "bankruptcy", "bankrupt",
               "wall street", "earnings", "deficit", "surplus", "investment", "credit", "oil prices",
               "ecb", "davos", "wef", "world economic forum", "banknotes", "property", "real estate"],
        "ar": ["اقتصاد", "الاقتصاد", "اقتصادي", "اقتصادية", "السوق", "أسواق", "الأسهم", "البورصة", "التضخم",
               "الفائدة", "الميزانية", "الموازنة", "تجارة", "التجارة", "رسوم جمركية", "عقوبات", "شركة", "شركات",
               "صفقة", "أسعار", "النفط", "الغاز", "البنك", "مليار", "مليون دولار", "الاستثمار", "صادرات",
               "واردات", "الطاقة", "البنية التحتية للطاقة", "السيارات", "راتب",
               "مالي", "مالية", "عملة", "دولار", "يورو", "الذهب", "عملات رقمية", "بيتكوين",
               "البنك المركزي", "صندوق النقد", "البنك الدولي", "ديون", "قرض", "قروض", "ضرائب", "ضريبة",
               "عقارات", "طيران", "ملاحة", "مصنع", "صناعة", "استحواذ", "اندماج", "ملياردير", "وقود",
               "بنزين", "كهرباء", "أرباح", "خسائر", "عجز", "فائض", "بنوك", "مصارف", "تمويل", "إفلاس",
               "تضخم", "غلاء", "مستثمرين",
               "نقدي", "نقدية", "عملات", "التملك", "تملك", "إصدارات نقدية", "دافوس"],
    },
    "medtop:05000000": {  # education
        "en": ["school", "schools", "pupils", "students", "university", "universities", "ofsted", "teachers",
               "exam", "exams", "education", "curriculum",
               "college", "colleges", "campus", "tuition", "scholarship", "professor", "academic",
               "classroom", "literacy", "graduation", "kindergarten", "headteacher"],
        "ar": ["مدرسة", "مدارس", "طلاب", "تلاميذ", "جامعة", "الجامعات", "التعليم", "المعلمين", "امتحانات",
               "كلية", "كليات", "أكاديمي", "أكاديمية", "منحة دراسية", "تخرج", "مناهج", "تعليمي",
               "تعليمية", "روضة", "بكالوريا", "ثانوية عامة"],
    },
    "medtop:06000000": {  # environment
        "en": ["climate", "climate change", "emissions", "carbon", "pollution", "drought", "biodiversity",
               "deforestation", "el nino", "global warming", "conservation", "wildlife",
               "environment", "environmental", "renewable", "solar", "wind power", "fossil fuels",
               "greenhouse", "glacier", "glaciers", "iceberg", "coral", "endangered", "mass extinction", "face extinction",
               "species", "forest", "forests", "rainforest", "recycling", "plastic", "net zero", "ecosystem",
               "smog", "water shortage", "water crisis", "water scarcity", "taps run dry"],
        "ar": ["المناخ", "التغير المناخي", "تغير المناخ", "الانبعاثات", "الكربون", "التلوث", "الجفاف",
               "التصحر", "النينيو", "الاحتباس الحراري", "البيئة",
               "بيئي", "بيئية", "طاقة متجددة", "طاقة شمسية", "وقود أحفوري", "انقراض", "غابات",
               "غابة", "إعادة تدوير", "بلاستيك", "قمة المناخ", "تنوع بيولوجي", "تلوث الهواء",
               "أزمة مياه", "شح المياه"],
    },
    "medtop:07000000": {  # health
        "en": ["health", "hospital", "hospitals", "flu", "virus", "outbreak", "vaccine", "disease", "patients",
               "nhs", "doctors", "measles", "cancer", "pandemic", "symptoms",
               "medical", "medicine", "clinic", "nurse", "nurses", "surgery", "mental health", "therapy",
               "treatment", "covid", "mpox", "bird flu", "cholera", "ebola", "malaria", "polio",
               "obesity", "diabetes", "dementia", "alzheimer", "heart disease", "stroke", "pregnancy",
               "maternal", "nutrition", "smoking", "vaping", "fda", "pharmaceutical", "clinical trial",
               "vaccination", "vaccines", "infection", "bacteria", "antibiotic",
               "intensive care", "icu", "safety fears"],
        "ar": ["الصحة", "صحي", "مستشفى", "المستشفيات", "إنفلونزا", "فيروس", "وباء", "تفشي", "لقاح", "مرض",
               "مرضى", "الحصبة", "الكوليرا", "السرطان", "أطباء", "العطش",
               "طب", "طبي", "طبية", "دواء", "أدوية", "علاج", "جراحة", "عملية جراحية", "ممرضين",
               "صحة نفسية", "منظمة الصحة", "كورونا", "سكري", "السكري", "تغذية", "تدخين", "تطعيم",
               "عيادة", "رعاية صحية", "عدوى", "بكتيريا", "مضادات حيوية", "أزمة صحية", "سوء التغذية",
               "العناية المركزة", "العناية الفائقة"],
    },
    "medtop:08000000": {  # human interest
        "en": ["relatives", "family", "grieves", "survivor",
               "viral", "heartwarming", "miracle", "reunited", "reunion", "pet", "pets"],
        "ar": ["قصة إنسانية", "تروي", "عائلة",
               "ملهمة", "معجزة", "عمل خيري"],
    },
    "medtop:09000000": {  # labor
        "en": ["workers", "labour", "labor", "union", "unions", "walkout", "wages", "jobs", "unemployment",
               "layoffs", "farm workers",
               "workers strike", "rail strike", "teachers strike", "nurses strike", "picket",
               "minimum wage", "workplace", "employment", "jobless", "recruitment", "hiring",
               "pension", "pensions", "retirement", "remote work", "redundancies", "trade union"],
        "ar": ["عمال", "العمال", "نقابة", "إضراب", "الأجور", "البطالة", "وظائف", "تسريح", "عرض العمل",
               "إضراب عمالي", "حد أدنى للأجور", "سوق العمل", "توظيف", "تقاعد", "معاشات", "نقابات",
               "ساعات العمل"],
    },
    "medtop:10000000": {  # lifestyle and leisure
        "en": ["travel", "tourism", "fashion", "recipe", "restaurant", "holiday", "wellbeing",
               "hotel", "hotels", "resort", "cruise", "vacation", "tourist", "tourists", "cuisine",
               "chef", "dining", "luxury", "fitness", "wellness", "video game", "gaming",
               "dior", "couture", "runway", "catwalk"],
        "ar": ["سياحة", "السفر", "أزياء", "مطبخ", "عطلة",
               "فندق", "فنادق", "منتجع", "سياح", "سائح", "وصفات", "طاهي", "مطعم", "مطاعم",
               "موضة", "ألعاب فيديو", "رفاهية", "ولائم"],
    },
    "medtop:11000000": {  # politics and government
        "en": ["election", "elections", "electoral", "vote", "voters", "ballots", "parliament", "lawmakers",
               "mps", "senate", "congress", "government", "minister", "president", "prime minister",
               "coalition", "party", "opposition", "democrats", "republicans", "far-right", "far right",
               "policy", "legislation", "bill", "un chief", "diplomatic", "summit", "embassy", "leader", "leadership",
               "diplomacy", "diplomat", "diplomats", "ambassador", "envoy", "foreign minister",
               "secretary of state", "white house", "kremlin", "downing street", "european union", "eu",
               "united nations", "security council", "cabinet", "senator", "governor", "mayor",
               "chancellor", "monarch", "referendum", "coup", "protest", "protests", "protesters",
               "demonstration", "demonstrators", "regime", "treaty", "accord", "negotiations",
               "administration", "conservative", "conservatives", "tory", "tories", "liberal",
               "nationalist", "populist", "impeachment", "constitution", "constitutional", "veto",
               "foreign policy", "geopolitics", "sovereignty", "annexation",
               "politician", "politicians", "politics", "political", "elected", "pm", "dialogue",
               "independence", "leaflets", "royal commission", "arab spring", "arab springs"],
        "ar": ["انتخابات", "الانتخابات", "انتخابية", "الرئاسة", "رئاسية", "البرلمان", "نواب", "الكونغرس",
               "مجلس الشيوخ", "الحكومة", "حكومة", "وزير", "الرئيس", "رئيس الوزراء", "ائتلاف", "حزب", "المعارضة",
               "اليمين", "قانون", "مشروع قانون", "دبلوماسي", "قمة", "السفارة", "الاعتراف بفلسطين", "المرشح", "مفاوضات",
               "سياسي", "سياسية", "السياسة", "الخارجية", "وزير الخارجية", "البيت الأبيض", "الكرملين",
               "الاتحاد الأوروبي", "الأمم المتحدة", "مجلس الأمن", "مبعوث", "سفير", "اتفاقية", "معاهدة",
               "تظاهرات", "مظاهرات", "احتجاجات", "متظاهرين", "متظاهرون", "انقلاب", "استفتاء", "دستور",
               "دستوري", "فيتو", "سيادة", "برلماني", "حكومي", "حكومية", "مستشار", "عمدة", "حاكم",
               "مجلس النواب", "دبلوماسية", "وزراء",
               "منتدى الدوحة", "قادة", "زعيم", "زعماء", "أمير", "ولي العهد", "تطبيع", "تفاهمات",
               "الرباعية", "العلاقات الثنائية", "تعزيز العلاقات", "حل سلمي", "غوتيريش", "منشورات",
               "الصحراء", "حوار",
               "الناخبون", "اقتراع", "عهدة ثانية", "عهدة ثالثة", "عهدة رئاسية", "الكونجرس",
               "وساطة", "لوساطة", "بوساطة", "تصريح أمني", "منصب حكومي", "الأمن القومي"],
    },
    "medtop:12000000": {  # religion
        "en": ["church", "churches", "mosque", "islam", "muslims", "christian", "jewish", "pope", "imam",
               "scholar", "preacher", "religious",
               "vatican", "catholic", "protestant", "orthodox", "bishop", "cardinal", "priest",
               "rabbi", "synagogue", "temple", "hindu", "buddhist", "ramadan", "eid", "hajj",
               "pilgrimage", "christmas", "easter", "cleric", "clergy",
               "hanukkah", "chanukah", "menorah"],
        "ar": ["كنيسة", "كنيستين", "كنائس", "مسجد", "الإسلام", "مسلمو", "المسلمين", "مسيحي", "البابا",
               "داعية", "شيخ", "ديني", "الأقصى",
               "الفاتيكان", "كاثوليكي", "أرثوذكس", "كاهن", "قسيس", "حاخام", "كنيس", "معبد",
               "هندوسي", "بوذي", "رمضان", "عيد الفطر", "عيد الأضحى", "الحج", "العمرة", "حجاج",
               "عيد الميلاد", "دينية", "مفتي", "الأزهر", "دار الإفتاء", "رجل دين",
               "حانوكا", "شمعدان", "يهودي", "يهود"],
    },
    "medtop:13000000": {  # science and technology
        "en": ["ai", "artificial intelligence", "technology", "tech", "cyber", "cybersecurity",
               "cyber security", "quantum", "encryption", "chip", "chips", "software", "space", "satellite",
               "research", "scientists", "study", "data",
               "smartphone", "smartphones", "iphone", "android", "app", "apps", "internet", "digital",
               "algorithm", "robot", "robots", "robotics", "nasa", "rocket", "moon", "mars", "asteroid",
               "telescope", "astronomy", "astronaut", "astronauts", "orbit", "spacecraft", "fossil",
               "fossils", "dna", "genetics", "physics", "biology", "hacker", "hackers", "hacking",
               "ransomware", "data breach", "social media", "tiktok", "openai", "chatgpt",
               "semiconductor", "semiconductors", "electric vehicle", "autonomous",
               "technological", "meta", "tesla", "spacex"],
        "ar": ["الذكاء الاصطناعي", "التكنولوجيا", "تكنولوجيا", "تقنية", "سيبراني", "الأمن السيبراني",
               "رقائق", "الفضاء", "الأقمار الاصطناعية", "علماء", "دراسة", "بحث علمي",
               "هاتف ذكي", "هواتف ذكية", "تطبيق", "تطبيقات", "إنترنت", "رقمي", "رقمية", "خوارزمية",
               "روبوت", "روبوتات", "ناسا", "القمر", "المريخ", "كويكب", "تلسكوب", "فلك", "رائد فضاء",
               "مركبة فضائية", "حفريات", "جينات", "فيزياء", "قرصنة", "اختراق إلكتروني",
               "تواصل اجتماعي", "تيك توك", "برمجيات", "حاسوب", "أشباه الموصلات", "سيارات كهربائية", "ابتكار",
               "تسلا", "سبيس إكس", "ميتا",
               "إنفيديا", "أساور تتبع", "تتبع نشاط", "ساعة ذكية"],
    },
    "medtop:14000000": {  # society
        "en": ["migrants", "migrant", "migration", "refugees", "asylum", "poverty", "homeless", "displaced",
               "discrimination", "racism", "marginalised", "rights", "human rights", "children", "women",
               "charity", "welfare", "inequality", "housing crisis", "gender", "minority", "minorities",
               "indigenous", "census", "population", "birth rate", "demographics", "elderly",
               "disability", "disabled", "activist", "activists", "ngo", "amnesty", "humanitarian",
               "famine", "hunger",
               "equality", "queer", "lgbt", "lgbtq", "food kitchens", "food aid", "homelessness"],
        "ar": ["المهاجرين", "مهاجرين", "الهجرة", "اللاجئين", "لاجئين", "النازحين", "النزوح", "مخيمات",
               "الفقر", "التمييز", "حقوق", "حقوق الإنسان", "الأطفال", "المرأة", "مواطنة", "إنسانية",
               "مساعدات إنسانية", "إغاثة", "أزمة إنسانية", "مجاعة", "جوع", "سكان", "تعداد سكاني",
               "أقليات", "أقلية", "ناشط", "ناشطين", "ناشطة", "منظمة حقوقية", "العفو الدولية",
               "مجتمع", "ذوي الإعاقة", "لجوء", "طالبو لجوء", "لاجئ", "نازح",
               "التشرد", "تشرد", "مشرد", "المساواة",
               "فجوة الأجيال"],
    },
    "medtop:15000000": {  # sport
        "en": ["football", "soccer", "rugby", "cricket", "tennis", "formula 1", "f1", "olympics", "world cup",
               "league", "premier league", "champions league", "match", "coach", "var", "six nations",
               "test match", "test series", "test cricket", "first test", "second test",
               "third test", "t20", "odi", "ashes", "wicket", "wickets", "players", "taekwondo", "sport", "racing", "man utd", "fifa", "uefa",
               "tournament", "championship", "championships", "gold medal", "silver medal", "bronze medal", "medal table",
               "olympic medal", "medallist", "medalist", "marathon", "athletics",
               "swimming", "basketball", "nba", "nfl", "nhl", "mlb", "golf", "boxing", "ufc", "cycling",
               "motorsport", "striker", "goalkeeper", "stadium", "referee", "penalty", "red card",
               "wimbledon", "grand slam", "paralympics", "cup final", "semi-final", "quarter-final",
               "bundesliga", "la liga", "ligue 1", "europa league", "grand prix",
               "boxer", "boxers", "caf", "afcon", "hat-trick", "manchester united",
               "own goal", "winning goal", "late goal", "equaliser", "equalizer", "goalless",
               "stoppage time"],
        "ar": ["كرة القدم", "مباراة", "كأس العالم", "المنتخب", "لاعب", "لاعبين", "مدرب", "بطولة",
               "الأولمبية", "فيفا", "هدف",
               "نهائي", "نصف نهائي", "ربع نهائي", "ميدالية", "كرة السلة", "التنس", "الملاكمة",
               "ألعاب القوى", "السباحة", "حارس مرمى", "مهاجم", "ملعب", "ركلة جزاء",
               "بطاقة حمراء", "دوري أبطال", "كأس الأمم", "كأس آسيا", "كأس إفريقيا", "تصفيات",
               "أولمبياد", "مباريات", "نادي", "أندية",
               "جوائز كاف", "فورمولا", "بفورمولا", "التجارب الحرة", "هدفا", "أهداف", "هز شباك", "رونالدو",
               "ملاكم", "سباق السيارات", "سباق الدراجات", "سباق الخيل",
               "سباق الهجن", "الليغا", "الليجا", "مراوغة", "ركلتي جزاء"],
    },
    "medtop:17000000": {  # weather
        "en": ["weather", "storm", "winter storm", "snow", "heatwave", "heat wave", "rain", "temperatures",
               "forecast", "met office",
               "rainfall", "heavy rain", "downpour", "winds", "gale", "frost", "freezing", "fog",
               "thunderstorm", "lightning", "hail", "monsoon", "cold snap", "weather warning",
               "snowfall", "snowstorm"],
        "ar": ["الطقس", "عاصفة", "ثلوج", "أمطار", "موجة حر", "درجات الحرارة", "الأرصاد", "منخفض جوي", "شتاء",
               "أمطار غزيرة", "رياح", "صقيع", "ضباب", "رعد", "برق", "موجة برد", "موجة صقيع",
               "تحذير جوي", "حالة الطقس", "تقلبات جوية", "تساقط الثلوج"],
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


# Words and phrases matched as written (normalized, but not stemmed and with no
# stop words removed), for two cases the stemmed rules above get wrong:
# - the stem is shared with an unrelated word: "الرياضة" and "الرياض" (Riyadh)
#   both stem to "رياض"; "الدوري" (the league) and "الدورة"/"دور" (edition,
#   role) to "دور"; "انتقالات" (transfers) and "الانتقالية" (transitional) to
#   "انتقال".
# - a phrase loses a stop word and turns into one common word: "sent off"
#   would become "sent", "on air" would become "air".
EXACT = {
    "medtop:01000000": {"en": ["on air"], "ar": ["مهرجان كان"]},
    "medtop:08000000": {"ar": ["لم شمل", "لم الشمل"]},
    "medtop:15000000": {
        "en": ["sent off", "serie a"],
        "ar": ["الدوري", "دوري", "بالدوري", "والدوري", "للدوري", "الدوريات",
               "رياضة", "الرياضة", "بالرياضة", "والرياضة", "للرياضة",
               "رياضي", "رياضية", "الرياضي", "الرياضية", "رياضيين", "الرياضيين",
               "انتقالات", "الانتقالات", "سوق الانتقالات", "الكاف",
               "سباقات", "السباقات"],
    },
}


def _compile_exact():
    rules = {}
    for code, by_lang in EXACT.items():
        for lang, words in by_lang.items():
            for w in words:
                rules.setdefault(lang, []).append((code, tuple(normalize_title(w, lang).split())))
    return rules


EXACT_RULES = _compile_exact()


# Phrases whose words must not count one by one: a "price war" is not a war, and
# a union that "made a sport of" disruptions, or a concert in a "sports arena",
# is not sport. Single-word keywords are checked against the text without these
# phrases; longer keywords (such as "price war" itself) see the full text.
FIGURATIVE = {"en": [tuple(tokens(p, "en")) for p in ("price war", "trade war", "made a sport of", "sports arena")]}


def _drop_figurative(toks: list[str], lang: str) -> list[str]:
    drop = set()
    for phrase in FIGURATIVE.get(lang, []):
        k = len(phrase)
        for i in range(len(toks) - k + 1):
            if tuple(toks[i:i + k]) == phrase:
                drop.update(range(i, i + k))
    return [t for i, t in enumerate(toks) if i not in drop]


def _contains(words: list[str], kw: tuple) -> bool:
    k = len(kw)
    return any(tuple(words[i:i + k]) == kw for i in range(len(words) - k + 1))


def _hits(text: str, lang: str) -> dict[str, int]:
    """Count each topic once per text, however many of its keywords appear."""
    toks = tokens(text, lang)
    plain = _drop_figurative(toks, lang)
    surface = normalize_title(text, lang).split()
    found = set()
    for code, kw in RULES.get(lang, []):
        if code not in found and _contains(plain if len(kw) == 1 else toks, kw):
            found.add(code)
    for code, kw in EXACT_RULES.get(lang, []):
        if code not in found and _contains(surface, kw):
            found.add(code)
    return {c: 1 for c in found}


def score_story(articles: list[sqlite3.Row]) -> dict[str, int]:
    scores = defaultdict(int)
    for a in articles:
        for code in _hits(a["title"], a["lang"]):
            scores[code] += TITLE_WEIGHT
        if a["snippet"]:
            for code in _hits(a["snippet"], a["lang"]):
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