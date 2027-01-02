import calendar
import difflib
import html
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import feedparser
import requests

# ========================= НАСТРОЙКИ =========================
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
OWNER_IDS = {v.strip() for v in os.environ.get("OWNER_IDS", os.environ.get("OWNER_ID", "")).split(",") if v.strip()}
OWNER_ID = next(iter(OWNER_IDS), "")

# Основная модель — Gemini Helium (обновление поколения Gemini 4).
# Если она временно недоступна для API-ключа, бот автоматически пробует
# Hydrogen, затем Gemini 3.8 Flash и более лёгкую Flash-Lite.
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-helium").strip()
FALLBACK_MODELS = [
    model.strip()
    for model in os.environ.get(
        "GEMINI_FALLBACK_MODELS",
        "gemini-4-hydrogen,gemini-3.8-flash,gemini-3.5-flash-lite",
    ).split(",")
    if model.strip() and model.strip() != GEMINI_MODEL
]

# ========================= ПРАВИЛА И ИСТОЧНИКИ =========================
# Подпись под каждым постом. Текст кликабельный.
FOOTER_TEXT = "ПОДПИСАТЬСЯ: TIMNEWS↩️"
FOOTER_URL = "https://t.me/timnews_roblox"

DATA_DIR = os.environ.get("TIMNEWS_DATA_DIR") or ("/data" if os.path.isdir("/data") else os.getcwd())
os.makedirs(DATA_DIR, exist_ok=True)

def data_path(name):
    return os.path.join(DATA_DIR, name)

# При первом запуске переносим начальные файлы репозитория в постоянную папку хоста.
for _name in ("posted.json", "settings.json", "drafts.json", "bot_state.json"):
    _source = os.path.join(os.getcwd(), _name)
    _target = data_path(_name)
    if not os.path.exists(_target) and os.path.isfile(_source):
        if os.path.abspath(_source) != os.path.abspath(_target):
            shutil.copy2(_source, _target)

STATE_FILE = data_path("posted.json")
SETTINGS_FILE = data_path("settings.json")   # настройки
DRAFTS_FILE = data_path("drafts.json")       # черновики
SCHEDULED_FILE = data_path("scheduled.json") # запланированные публикации
DATA_LOCK = threading.RLock()
MANUAL_SEARCH_LOCK = threading.Lock()
AUTO_INTERVAL_SECONDS = 60 * 60  # обычная публикация раз в час
SEARCH_RETRY_SECONDS = 10 * 60  # если очередь пуста, повторный поиск через 10 минут
IMPORTANT_POST_DELAY_SECONDS = 30 * 60  # важная дополнительная новость через 30 минут
MAX_AGE_HOURS = 72
POSTS_PER_BATCH = 8
QUEUE_MAX_AGE_MIN = 100
PER_FEED = 40
MAX_CANDIDATES = 70

# Новости платформы Roblox для игроков (новые функции, тесты, общие ивенты платформы).
# Чтобы оставить только новости про отдельные игры, поставьте False.
ALLOW_PLATFORM_NEWS = True
# Игра считается популярной, если в топах Roblox у неё не меньше столько игроков онлайн.
MIN_LIVE_PLAYERS = 5000
FILTER_VERSION = 11

# Новости про популярных блогеров Roblox: взломы, награды, уход из индустрии и т.п.
ALLOW_BLOGGER_NEWS = True
# Дописывайте сюда имена блогеров, про которых нужны новости (первые BLOGGER_TOP ищутся отдельно).
BLOGGERS = [
    "Flamingo", "KreekCraft", "LankyBox", "Aphmau", "ItsFunneh", "Linkmon99",
    "Tofuu", "MeganPlays", "Denis Daily", "TanqR",
]
BLOGGER_TOP = 8
BLOGGER_QUERIES = [
    "Roblox YouTuber hacked",
    "Roblox YouTuber quits leaving Roblox",
    "Roblox YouTuber award",
    "Roblox content creator banned",
    "Roblox YouTuber announces",
]

# Заголовки как у обычного браузера: так сайты реже блокируют бота (ошибка 403).
UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.5",
    "Accept-Language": "en-US,en;q=0.9",
}

# Ленты с новостями об играх Roblox (сайты, блокирующие бота, убраны).
GAME_FEEDS = {
    "Try Hard Guides": "https://tryhardguides.com/tag/roblox/feed/",
}
# Поиск свежих новостей по сотням сайтов через Google News.
# Bing News даёт описание, настоящие ссылки и картинки: он основной, Google News запасной.
USE_BING_NEWS = True
BING_NEWS_URL = "https://www.bing.com/news/search"
USE_GOOGLE_NEWS = True
GOOGLE_NEWS_URL = "https://news.google.com/rss/search"
GOOGLE_NEWS_WHEN = "2d"          # за какой период искать
GOOGLE_TOP_GAMES = 12            # по сколько самым популярным играм делать отдельный запрос
GOOGLE_GENERIC_QUERIES = [
    "Roblox most played experiences today top games",
    "Roblox top experiences by visits last 24 hours",
    "Roblox most visited games this week official stats",
    "Roblox game concurrent players record today",
    "Roblox trending experiences Discover chart",
    "Roblox popular games player count update",
    "Roblox game update event new map mode season",
    "Roblox free item event rewards",
    "Roblox new feature update for players",
    "Roblox platform event free items",
    "Roblox popular game major update patch",
    "Roblox experience new map mode season update",
    "Roblox game limited time event rewards",
    "Roblox developer announces game update",
    "Roblox creator news announcement",
    "Roblox moderation ban appeal policy major change",
    "Roblox security scam warning players",
    "site:bloxy.news Roblox update announcement event",
    "site:about.roblox.com/newsroom Roblox update event",
]
# Если у новости нет картинки, берём иконку игры с Roblox.
UNIVERSE_IDS = {}
GAME_IMAGE_CACHE = {}
# Большие игровые сайты. Из них берутся только новости, где названа популярная игра Roblox.
GENERAL_FEEDS = {
    "GameRant": "https://gamerant.com/feed/",
    "TheGamer": "https://www.thegamer.com/feed/",
    "Dexerto": "https://www.dexerto.com/feed/",
    "PC Gamer": "https://www.pcgamer.com/rss/",
    "Polygon": "https://www.polygon.com/rss/index.xml",
    "IGN": "https://feeds.ign.com/ign/news",
    "GameSpot": "https://www.gamespot.com/feeds/news/",
    "Eurogamer": "https://www.eurogamer.net/feed",
    "Insider Gaming": "https://insider-gaming.com/feed/",
    "Pocket Gamer": "https://www.pocketgamer.com/rss/",
    "Cybernews": "https://cybernews.com/feed/",
    "BleepingComputer": "https://www.bleepingcomputer.com/feed/",
    "The Verge": "https://www.theverge.com/rss/index.xml",
    "TechCrunch": "https://techcrunch.com/feed/",
    "Engadget": "https://www.engadget.com/rss.xml",
}
# Ленты платформы (используются только при ALLOW_PLATFORM_NEWS = True).
PLATFORM_FEEDS = {
    "Roblox DevForum — Announcements": "https://devforum.roblox.com/c/updates/announcements/36.rss",
    "Roblox DevForum — Updates": "https://devforum.roblox.com/c/updates/45.rss",
    "Roblox Blog": "https://blog.roblox.com/feed/",
}

# Живые топ-подборки Roblox Discover.
ROBLOX_DISCOVER_URL = "https://apis.roblox.com/explore-api/v1/get-sort-content"
ROBLOX_SORTS = ("top-playing-now", "top-trending")

# Запасной список вечно популярных игр: работает, даже если Discover недоступен.
POPULAR_FALLBACK = [
    "Grow a Garden", "Blox Fruits", "Adopt Me", "Brookhaven", "Murder Mystery 2",
    "Dress to Impress", "Steal a Brainrot", "99 Nights in the Forest", "Fisch",
    "Pet Simulator 99", "Tower Defense Simulator", "Jailbreak", "Blade Ball", "Rivals",
    "Doors", "Arsenal", "Bee Swarm Simulator", "King Legacy", "Anime Vanguards",
    "Sol's RNG", "Forsaken", "Piggy", "Natural Disaster Survival", "Royale High",
    "Welcome to Bloxburg", "Toilet Tower Defense", "Plants vs Brainrots",
    "Escape Tsunami for Brainrots", "Escape Tsunami For Brainrots", "Anime Last Stand",
    "Type Soul", "Pls Donate", "Mm2", "Da Hood", "Slap Battles", "Fruit Battlegrounds",
]
# Слишком общие названия, которые нельзя считать игрой.
GENERIC_NAMES = {
    "update", "new", "event", "game", "games", "roblox", "simulator", "tycoon",
    "obby", "beta", "test", "classic", "home", "play", "world",
}

# Нужны только: обновления популярных игр, бесплатные внутриигровые вещи, ивенты.
NEWS_SIGNAL = re.compile(
    r"\b(updates?|updated|patch(?:es)?|releases?|released|season|"
    r"new (?:maps?|modes?|areas?|worlds?|islands?|bosse?s?|pets?|weapons?|items?|"
    r"features?|class(?:es)?|characters?|skins?|raids?|dungeons?|levels?)|"
    r"adds?|added|rework(?:ed)?|overhaul|expansion|collab(?:oration)?|crossover|"
    r"events?|limited[- ]time|live now|"
    r"free (?:items?|ugc|avatars?|rewards?|pets?|skins?|accessor(?:y|ies)|gear|hats?|cosmetics?)|"
    r"promo codes?|codes?|redeem|"
    r"tournaments?|quests?|challenges?|returns?|launch(?:es|ed)?|introduc(?:es|ed|ing)?|"
    r"most visited|most played|top[- ]?(?:playing|visited|trending)|rankings?|"
    r"visits?|player counts?|concurrent players|peak players|player record|"
    r"maintenance|shutdown|outage)\b",
    re.I,
)
PROMO_LANGUAGE = re.compile(
    r"\b(adventure|explore|become a legend|choose your side|"
    r"discover the world|start your journey)\b",
    re.I,
)
# Не нужно: гайды, списки и коды.
GUIDE_RE = re.compile(
    r"\b(guides?|tier ?lists?|walkthrough|tutorials?|tips?|tricks?|beginners?|"
    r"best [a-z]+|ranked|list of|wiki|explained|reviews?|codes?|redeem|coupons?)\b",
    re.I,
)
HOW_TO_RE = re.compile(r"\bhow to\b", re.I)
FREE_RE = re.compile(r"\bfree\b", re.I)
# Не нужно: мерч, конкурсы, розыгрыши и мероприятия вне игр.
OFFGAME_RE = re.compile(
    r"\b(merch(?:andise)?|giveaways?|sweepstakes|contests?|gift ?cards?|plush(?:ies)?|"
    r"toys?|collectibles?|walmart|target|amazon|convention|conference|rdc|meetup|"
    r"discounts?|sale)\b",
    re.I,
)

# Новости платформы Roblox для игроков: новые функции, тесты, общие ивенты.
PLATFORM_SIGNAL = re.compile(
    r"\b(tests?|testing|rolls? out|rolling out|rollout|now available|available now|"
    r"redesign(?:ed)?|revamp(?:ed)?|new look|new features?|features?|beta|preview|"
    r"working on|in development|coming soon|spotted|leak(?:s|ed)?|sneak peek|teaser|"
    r"insiders?|found in (?:the )?code|datamin\w*|rumou?rs?|reportedly|steam|"
    r"chat|channels?|emoji|emotes?|avatars?|communit(?:y|ies)|friends?|voice|"
    r"great build|platform[- ]wide|free (?:items?|ugc|avatars?|rewards?)|events?|"
    r"lawsuits?|sued|sues|attorney general|investigation|court|bans?|banned|blocks?|blocked|"
    r"safety|parental controls?|age (?:checks?|verification)|moderation|"
    r"scams?|malware|phishing|cheats?|hack(?:s|ed|ers?)?|"
    r"updates?|updated|adds?|added|introduc(?:es|ed|ing)?|launch(?:es|ed)?|unveil(?:s|ed)?)\b",
    re.I,
)
# Не нужно: только финансы и акции (суды, безопасность и утечки теперь можно).
BUSINESS_RE = re.compile(
    r"\b(stock|shares|earnings|revenue|investors?|analysts?|acquisition|layoffs?|price target)\b",
    re.I,
)
DEV_RE = re.compile(
    r"\b(api|sdk|studio|luau|scripting|scripts?|deprecat\w*|plugins?|engine|devforum|"
    r"creator hub|toolbox|datastores?)\b",
    re.I,
)

# Блогеры Roblox: кто это и что с ними случилось.
BLOGGER_WORDS = re.compile(
    r"\b(youtubers?|streamers?|content creators?|influencers?|vloggers?|twitch|youtube channel)\b",
    re.I,
)
BLOGGER_SIGNAL = re.compile(
    r"\b(hack(?:ed|s)?|hackers?|compromised|stolen|banned|terminated|"
    r"retire[sd]?|retirement|quits?|quitting|leaves?|leaving|steps? (?:down|away)|"
    r"farewell|goodbye|last video|awards?|awarded|wins?|won|nominated|milestone|"
    r"million subscribers|reaches|announces?|returns?|comeback|apolog\w+|accused|"
    r"controversy|scandal|lawsuit|collab(?:oration)?)\b",
    re.I,
)

# Картинки, которые не годятся для поста (смайлики, аватарки, иконки).
BAD_IMAGE_RE = re.compile(r"emoji|twemoji|smilies|avatar|gravatar|favicon|logo-?small", re.I)

# Какие новости выбирает Gemini (этот текст вставляется в запрос).
PROMPT_CATEGORIES = """ГЛАВНЫЙ ПРИОРИТЕТ — то, что интересно обычным игрокам Roblox:
1) топы и рейтинги плейсов: самые посещаемые игры, число игроков онлайн, рекорды,
   тренды Roblox Discover и заметные изменения популярности;
2) крупные обновления популярных игр: новые карты, режимы, сезоны, боссы, питомцы,
   предметы, механики и изменения геймплея;
3) события, ивенты, коллаборации, временные активности и бесплатные награды;
4) новые функции Roblox, которые заметно влияют на игроков;
5) важные новости популярных Roblox-игр и их разработчиков;
   для обновлений обязательно извлекай из источника конкретные названия новых питомцев,
   предметов, яиц, карт, режимов, персонажей, наград и активностей;
6) свежие официальные промокоды конкретных Roblox-игр и точные бесплатные награды за них;
   указывай код и что он даёт, только если это прямо подтверждено источником;
7) значимые изменения модерации, банов и разбанов, безопасность игроков;
8) новости популярных Roblox-блогеров, если событие действительно интересное.

СУДЫ, иски, финансовые отчёты и корпоративные споры НЕ являются обычным приоритетом.
Выбирай их только при крупном событии, которое напрямую влияет на игроков.
Слухи и утечки можно выбирать, только если они интересны игрокам и в публикации
обязательно ясно обозначено, что это слух, утечка или неподтверждённая информация.

НЕ ПОДХОДЯТ: обычные гайды, туториалы, tier-листы, старые/необновлённые списки кодов,
реклама, мерч, розыгрыши, конкурсы, подарочные карты, инструменты для разработчиков
и новости игр не из Roblox. Свежие официальные коды с подтверждёнными наградами подходят.
Предпочитай конкретные события, цифры и факты, а не общие рассуждения."""


# ========================= СОСТОЯНИЕ =========================
def load_json(path, default):
    with DATA_LOCK:
        try:
            with open(path, encoding="utf-8") as file:
                data = json.load(file)
            if isinstance(default, (dict, list)) and not isinstance(data, type(default)):
                raise ValueError(
                    f"ожидался {type(default).__name__}, получен {type(data).__name__}"
                )
            return data
        except FileNotFoundError:
            return default
        except (json.JSONDecodeError, ValueError) as error:
            # Keep invalid data for recovery instead of silently losing it.
            backup = f"{path}.corrupt-{int(time.time())}-{uuid.uuid4().hex[:6]}"
            try:
                shutil.copy2(path, backup)
                print(f"Некорректный JSON; исходный файл сохранён: {backup} ({error})")
            except OSError as backup_error:
                print(f"Не удалось сохранить копию файла {path}: {backup_error}")
            return default


def save_json(path, data):
    # Atomic replacement prevents a crash/restart from leaving half-written JSON.
    with DATA_LOCK:
        directory = os.path.dirname(os.path.abspath(path))
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=directory,
                prefix=f".{os.path.basename(path)}.",
                suffix=".tmp",
                delete=False,
            ) as file:
                temporary_path = file.name
                json.dump(data, file, ensure_ascii=False, indent=1)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary_path, path)
        except Exception:
            if temporary_path and os.path.exists(temporary_path):
                try:
                    os.remove(temporary_path)
                except OSError:
                    pass
            raise


def load_state():
    state = load_json(STATE_FILE, {})
    if not isinstance(state, dict):
        state = {}
    state.setdefault("links", [])
    state.setdefault("titles", [])
    state.setdefault("headlines", [])
    state.setdefault("story_texts", [])
    state.setdefault("queue", [])
    state.setdefault("built_at", 0)
    if state.get("filter_version") != FILTER_VERSION:
        state["queue"] = []
        state["filter_version"] = FILTER_VERSION
        state["built_at"] = 0
    return state


def save_state(state):
    state["links"] = state["links"][-600:]
    state["titles"] = state["titles"][-600:]
    state["headlines"] = state["headlines"][-600:]
    state["story_texts"] = state.get("story_texts", [])[-600:]
    state["filter_version"] = FILTER_VERSION
    save_json(STATE_FILE, state)


def norm(value):
    return re.sub(r"\W+", " ", (value or "").lower()).strip()


# Слова, которые не помогают отличить одно событие от другого.
STORY_STOP_WORDS = set("""
    a an the and or but for to of in on at by with from after before over under into
    as is are was were be been being it its this that these those their they them
    he she his her you your we our what when where why how all more new latest
    roblox game games update updates updating news event events patch notes guide
    guides list complete everything next time date release released announces
    announced says said gets get getting now
""".split())

# Организации и юрисдикции, которые помогают не смешивать разные судебные дела.
def story_entities(value):
    text = norm(value)
    found = set()
    if re.search(r"\bftc\b|\bfederal trade commission\b", text):
        found.add("ftc")
    for entity in (
        "texas", "new hampshire", "pennsylvania", "utah", "indiana",
        "california", "kentucky", "kuwait", "wwe", "riot games",
    ):
        if entity in text:
            found.add(entity)
    return found


def story_tokens(value):
    return [
        token for token in norm(value).split()
        if len(token) > 2 and token not in STORY_STOP_WORDS
    ]


def story_legal_event(value):
    text = norm(value)
    filing = bool(re.search(r"\b(sue|sues|sued|suing|file|files|filed|filing)\b", text))
    settlement = bool(re.search(r"\b(settle|settles|settled|settlement|pay|pays|paid)\b", text))
    if filing and not settlement:
        return "filing"
    if settlement and not filing:
        return "settlement"
    return ""


def similar_story_title(first, second):
    """Консервативно распознаёт один сюжет с разными формулировками."""
    first_norm, second_norm = norm(first), norm(second)
    if not first_norm or not second_norm:
        return False
    if first_norm == second_norm:
        return True

    first_entities = story_entities(first)
    second_entities = story_entities(second)
    # Общая проверка названий Roblox-историй: ловит один и тот же
    # сюжет при разных формулировках, не привязываясь к названию одной игры.
    first_tokens_early = set(story_tokens(first))
    second_tokens_early = set(story_tokens(second))
    shared_early = first_tokens_early & second_tokens_early
    if (
        "roblox" in first_norm and "roblox" in second_norm
        and len(shared_early) >= 2
        and len(shared_early) / min(len(first_tokens_early), len(second_tokens_early)) >= 0.40
    ):
        return True
    if first_entities and second_entities and first_entities.isdisjoint(second_entities):
        return False
    first_legal_event = story_legal_event(first)
    second_legal_event = story_legal_event(second)
    if first_legal_event and second_legal_event and first_legal_event != second_legal_event:
        return False

    first_tokens = story_tokens(first)
    second_tokens = story_tokens(second)
    first_set, second_set = set(first_tokens), set(second_tokens)
    if not first_set or not second_set:
        return False

    first_numbers = set(re.findall(r"\b\d+\b", first_norm))
    second_numbers = set(re.findall(r"\b\d+\b", second_norm))
    # Разные номера обновлений и разные недельные сводки — разные публикации.
    if ("update" in first_norm or "patch" in first_norm) and ("update" in second_norm or "patch" in second_norm):
        first_versions = {n for n in first_numbers if len(n) <= 2}
        second_versions = {n for n in second_numbers if len(n) <= 2}
        if first_versions and second_versions and first_versions.isdisjoint(second_versions):
            return False
    if "recap" in first_set and "recap" in second_set and first_numbers != second_numbers:
        return False

    common = first_set & second_set
    overlap = len(common) / min(len(first_set), len(second_set))
    # Короткие названия уникальных игр/событий вроде «Draw a Lie»:
    # два совпавших смысловых слова могут быть достаточны.
    if len(common) >= 3 and overlap >= 0.50 and "roblox" in common:
        return True
    if len(common) >= 2 and overlap >= 0.80 and min(len(first_set), len(second_set)) <= 3:
        return True
    if len(common) < 3:
        return False

    jaccard = len(common) / len(first_set | second_set)
    sequence = difflib.SequenceMatcher(
        None, " ".join(first_tokens), " ".join(second_tokens)
    ).ratio()

    return sequence >= 0.82 or (overlap >= 0.78 and len(common) >= 4) or (jaccard >= 0.56 and len(common) >= 4)


def is_duplicate_story(title, known_titles):
    return any(similar_story_title(title, known) for known in known_titles)


def story_content_tokens(value):
    clean = re.sub(r"https?://\S+", " ", strip_tags(str(value or "")))
    return set(story_tokens(clean))


def similar_story_content(first, second):
    """Ищет повтор события по тексту, даже если заголовки/ссылки отличаются."""
    a, b = story_content_tokens(first), story_content_tokens(second)
    if len(a) < 5 or len(b) < 5:
        return False
    common = a & b
    if len(common) < 4:
        return False
    overlap = len(common) / min(len(a), len(b))
    jaccard = len(common) / len(a | b)
    return overlap >= 0.62 or (len(common) >= 5 and jaccard >= 0.34)


def is_duplicate_entry(entry, known_entries):
    title = str(entry.get("title") or "")
    content = " ".join(str(entry.get(key) or "") for key in ("summary", "story_text", "body"))
    for known in known_entries:
        if isinstance(known, str):
            if title and similar_story_title(title, known):
                return True
            continue
        known_title = str(known.get("title") or known.get("headline") or "")
        if title and known_title and similar_story_title(title, known_title):
            return True
        known_content = " ".join(str(known.get(key) or "") for key in ("story_text", "summary", "body"))
        if content and known_content and similar_story_content(content, known_content):
            return True
        if title and known_content and similar_story_content(title, known_content):
            return True
        if known_title and content and similar_story_content(known_title, content):
            return True
    return False


def strip_tags(value):
    value = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


# ========================= СБОР НОВОСТЕЙ =========================
def entry_time(entry):
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    return datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)


def good_image(url):
    """Отбрасываем смайлики, аватарки и иконки."""
    return bool(url) and url.startswith("http") and not BAD_IMAGE_RE.search(url)


def find_image(entry):
    for key in ("media_content", "media_thumbnail"):
        for media in entry.get(key, []) or []:
            if good_image(media.get("url")):
                return media["url"]

    for link in entry.get("links", []) or []:
        if link.get("type", "").startswith("image") and good_image(link.get("href")):
            return link["href"]

    for enclosure in entry.get("enclosures", []) or []:
        if enclosure.get("type", "").startswith("image") and good_image(enclosure.get("href")):
            return enclosure["href"]

    content = entry.get("summary", "") or ""
    for part in entry.get("content", []) or []:
        content += part.get("value", "")
    for tag in re.findall(r"<img[^>]*>", content):
        if re.search(r"emoji|smilies|avatar", tag, re.I):
            continue
        size = re.search(r'(?:width|height)=["\']?(\d+)', tag)
        if size and int(size.group(1)) < 100:
            continue
        src = re.search(r'src=["\']([^"\']+)', tag)
        if src and good_image(src.group(1)):
            return src.group(1)
    return None


def og_image(url):
    try:
        response = requests.get(url, headers=UA, timeout=15)
        response.raise_for_status()
        match = re.search(
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
            response.text,
        ) or re.search(
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
            response.text,
        )
        found = html.unescape(match.group(1)) if match else None
        return found if good_image(found) else None
    except requests.RequestException:
        return None


def spread(items, limit):
    """Распределяет материалы между источниками, чтобы одна лента не заняла всё."""
    if len(items) <= limit:
        return items

    by_source = {}
    for item in items:
        by_source.setdefault(item["source"], []).append(item)

    result = []
    index = 0
    while len(result) < limit:
        added = False
        for source_items in by_source.values():
            if index < len(source_items) and len(result) < limit:
                result.append(source_items[index])
                added = True
        if not added:
            break
        index += 1
    return result


def clean_game_name(raw):
    """Убирает пометки вроде [UPDATE] и эмодзи, оставляя само название игры."""
    raw = re.sub(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}", " ", raw or "")
    name = norm(raw)
    return name if len(name) >= 4 and name not in GENERIC_NAMES else ""


def fetch_live_games():
    """Названия и онлайн игр из живых топ-подборок Roblox Discover."""
    live = {}
    session_id = str(uuid.uuid4())

    def walk(value):
        if isinstance(value, dict):
            name = value.get("name") or value.get("title") or value.get("gameName")
            players = None
            for key in ("playerCount", "playing", "playersCount"):
                if isinstance(value.get(key), (int, float)):
                    players = value[key]
                    break
            if isinstance(name, str) and players is not None and players >= MIN_LIVE_PLAYERS:
                clean = clean_game_name(name)
                if clean:
                    live[clean] = max(int(players), live.get(clean, 0))
                    universe = value.get("universeId")
                    if isinstance(universe, (int, str)) and str(universe).isdigit():
                        UNIVERSE_IDS[clean] = str(universe)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    for sort_id in ROBLOX_SORTS:
        try:
            response = requests.get(
                ROBLOX_DISCOVER_URL,
                params={
                    "sessionId": session_id,
                    "sortId": sort_id,
                    "device": "computer",
                    "country": "all",
                },
                headers=UA,
                timeout=20,
            )
            response.raise_for_status()
            walk(response.json())
            print(f"[Roblox] Загружена подборка {sort_id}")
        except (requests.RequestException, ValueError) as error:
            print(f"[Roblox] Не удалось загрузить {sort_id}: {error}")
    return live


def get_popular_games():
    """Живой топ Roblox плюс запасной список. Бот работает, даже если Discover недоступен."""
    popular = {}
    for raw in POPULAR_FALLBACK:
        clean = clean_game_name(raw)
        if clean:
            popular[clean] = MIN_LIVE_PLAYERS
    live = fetch_live_games()
    for clean, players in live.items():
        popular[clean] = max(players, popular.get(clean, 0))
    print(f"[Roblox] Популярных игр в фильтре: {len(popular)} (из живого топа: {len(live)})")
    return popular


def find_popular_game(title, summary, popular):
    """Возвращает самую популярную игру из списка, которую упоминает новость."""
    text = f" {norm(title + ' ' + summary)} "
    mentions_roblox = "roblox" in text
    best, best_players = None, -1
    for name, players in popular.items():
        if f" {name} " not in text:
            continue
        # Названия из одного слова (Doors, Rivals) считаем только если упомянут Roblox.
        if " " not in name and not mentions_roblox:
            continue
        if players > best_players:
            best, best_players = name, players
    return best


def game_icon(game):
    """Официальный скриншот или иконка игры из Roblox."""
    key = norm(game or "")
    if not key:
        return None
    if key in GAME_IMAGE_CACHE:
        return GAME_IMAGE_CACHE[key]

    universe = UNIVERSE_IDS.get(key)
    if not universe:
        try:
            response = requests.get(
                "https://games.roblox.com/v1/games/list",
                params={"model.keyword": game, "model.maxRows": 10, "model.startRows": 0},
                headers=UA,
                timeout=15,
            )
            response.raise_for_status()
            for candidate in response.json().get("games", []):
                if norm(candidate.get("name", "")) == key and candidate.get("universeId"):
                    universe = str(candidate["universeId"])
                    UNIVERSE_IDS[key] = universe
                    break
        except (requests.RequestException, ValueError, TypeError, AttributeError):
            universe = None

    if not universe:
        GAME_IMAGE_CACHE[key] = None
        return None

    # Сначала берём официальный скриншот/превью самой игры.
    try:
        response = requests.get(
            "https://thumbnails.roblox.com/v1/games/multiget/thumbnails",
            params={
                "universeIds": universe,
                "countPerGame": 4,
                "size": "768x432",
                "format": "Png",
                "isCircular": "false",
            },
            headers=UA,
            timeout=15,
        )
        response.raise_for_status()
        for game_data in response.json().get("data", []):
            for thumbnail in game_data.get("thumbnails", []):
                url = thumbnail.get("imageUrl")
                if good_image(url):
                    GAME_IMAGE_CACHE[key] = url
                    return url
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        pass

    # Если скриншот недоступен, используем официальную иконку Roblox.
    try:
        response = requests.get(
            "https://thumbnails.roblox.com/v1/games/icons",
            params={
                "universeIds": universe,
                "returnPolicy": "PlaceHolder",
                "size": "512x512",
                "format": "Png",
                "isCircular": "false",
            },
            headers=UA,
            timeout=15,
        )
        response.raise_for_status()
        data = response.json().get("data") or []
        url = data[0].get("imageUrl") if data else None
        result = url if good_image(url) else None
        GAME_IMAGE_CACHE[key] = result
        return result
    except (requests.RequestException, ValueError, KeyError, IndexError, AttributeError):
        GAME_IMAGE_CACHE[key] = None
        return None


def resolve_image(item):
    """Картинка новости: из ленты, со страницы статьи или иконка игры."""
    if item.get("image"):
        return item["image"]
    image = None
    if item.get("source") != "Google News":  # у ссылок Google News своей картинки нет
        image = og_image(item["link"])
    if not image:
        image = game_icon(item.get("game"))
    item["image"] = image
    return image


def is_blogger_story(title, summary):
    """Новости про блогеров Roblox: взломы, награды, уход из индустрии, громкие заявления."""
    text = f"{title} {summary}"
    low = f" {norm(text)} "
    if "roblox" not in low:
        return False
    if BUSINESS_RE.search(title) or DEV_RE.search(title):
        return False
    named = any(f" {norm(name)} " in low for name in BLOGGERS)
    return (named or bool(BLOGGER_WORDS.search(text))) and bool(BLOGGER_SIGNAL.search(text))


def is_platform_story(title, summary, platform_source=False):
    """Новости платформы для игроков: новые функции, тесты, общие ивенты."""
    text = f"{title} {summary}"
    if not platform_source and "roblox" not in norm(text):
        return False
    if BUSINESS_RE.search(title) or DEV_RE.search(title):
        return False
    return bool(PLATFORM_SIGNAL.search(text))


def is_game_code_news(title, summary="", game=""):
    """Свежие коды конкретной игры — отдельный допустимый тип новости."""
    text = f"{title} {summary}"
    game_name = norm(game or title)
    is_dress_to_impress = "dress to impress" in game_name
    has_code = bool(re.search(r"\b(codes?|redeem|promo codes?)\b", text, re.I))
    has_freshness = bool(re.search(
        r"\b(new|latest|updated|working|active|added|released|January|February|"
        r"March|April|May|June|July|August|September|October|November|December|202[6-9])\b",
        text, re.I,
    ))
    has_reward = bool(re.search(
        r"\b(free|reward|rewards|items?|clothes|outfits?|accessor(?:y|ies)|"
        r"cosmetics?|diamonds?|cash|currency)\b", text, re.I,
    ))
    return is_dress_to_impress and has_code and has_freshness and has_reward


def is_unwanted(title, game="", summary=""):
    """Гайды, устаревшие списки кодов, мерч и конкурсы; свежие коды игры разрешены."""
    if is_game_code_news(title, summary, game):
        return False
    if GUIDE_RE.search(title) or OFFGAME_RE.search(title):
        return True
    if HOW_TO_RE.search(title) and not FREE_RE.search(title):
        return True
    return False


def has_real_news(title, summary, game=""):
    """Нужно реальное событие: обновление, бесплатная вещь, подтверждённый код или ивент."""
    text = f"{title} {summary}"
    if is_game_code_news(title, summary, game):
        return True
    if not NEWS_SIGNAL.search(text):
        return False
    if PROMO_LANGUAGE.search(text) and not NEWS_SIGNAL.search(title):
        return False
    return True


def unwrap_link(link):
    """Bing даёт ссылку-обёртку; настоящий адрес лежит в параметре url."""
    match = re.search(r"[?&]url=([^&]+)", link or "")
    return unquote(match.group(1)) if match else link


def article_text(url):
    """Достаёт описание и абзацы статьи, чтобы новость можно было пересказать."""
    try:
        response = requests.get(url, headers=UA, timeout=15)
        response.raise_for_status()
    except requests.RequestException:
        return ""
    page = response.text
    parts = []
    description = re.search(
        r'<meta[^>]+(?:property|name)=["\'](?:og:description|description)["\'][^>]+content=["\']([^"\']+)',
        page,
        re.I,
    )
    if description:
        parts.append(html.unescape(description.group(1)))
    for paragraph in re.findall(r"<p[^>]*>(.*?)</p>", page, re.S | re.I):
        text = strip_tags(paragraph)
        if len(text) > 60:
            parts.append(text)
    return " ".join(parts)[:2500]


def google_queries(popular):
    queries = list(GOOGLE_GENERIC_QUERIES)
    top = sorted(popular.items(), key=lambda kv: kv[1], reverse=True)[:GOOGLE_TOP_GAMES]
    for name, _players in top:
        queries.append(
            f'Roblox "{name}" update OR event OR new items OR pets OR rewards'
        )
    # Более точечные запросы ищут содержимое обновлений, а не только факт их выхода.
    queries.extend([
        'Roblox "Adopt Me" new pets items eggs update event',
        'Roblox "Dress to Impress" new codes free items rewards updated',
    ])
    if ALLOW_BLOGGER_NEWS:
        queries += BLOGGER_QUERIES
        queries += [f'"{name}" Roblox YouTuber' for name in BLOGGERS[:BLOGGER_TOP]]
    return queries


def read_entries(name, requests_to_make):
    """Читает одну или несколько лент. Возвращает список записей."""
    entries, seen = [], set()
    last_response = None
    for url, params in requests_to_make:
        try:
            response = requests.get(url, params=params, headers=UA, timeout=20)
            response.raise_for_status()
            last_response = response
            feed = feedparser.parse(response.content)
        except Exception as error:
            print(f"[skip] {name}: {error}")
            continue
        for entry in feed.entries[:PER_FEED]:
            key = entry.get("link")
            if key and key not in seen:
                seen.add(key)
                entries.append(entry)
    if not entries and last_response is not None:
        kind = last_response.headers.get("content-type", "?")
        print(f"[warn] {name}: лента пустая или сайт отдал заглушку (тип: {kind})")
    return entries


def collect(state):
    seen_links = set(state["links"])
    seen_titles = set(state["titles"])
    cutoff = datetime.now(timezone.utc) - timedelta(hours=MAX_AGE_HOURS)
    collected = []
    batch_titles = set()

    popular = get_popular_games()
    sources = [(n, [(u, None)]) for n, u in GAME_FEEDS.items()]
    sources += [(n, [(u, None)]) for n, u in GENERAL_FEEDS.items()]
    if ALLOW_PLATFORM_NEWS:
        sources += [(n, [(u, None)]) for n, u in PLATFORM_FEEDS.items()]
    if USE_BING_NEWS:
        bing_calls = [
            (BING_NEWS_URL, {"q": q, "format": "rss", "setlang": "en-US", "mkt": "en-US", "qft": 'sortbydate="1"'})
            for q in google_queries(popular)
        ]
        sources.append(("Bing News", bing_calls))
    if USE_GOOGLE_NEWS:
        calls = [
            (GOOGLE_NEWS_URL, {"q": f"{q} when:{GOOGLE_NEWS_WHEN}", "hl": "en-US", "gl": "US", "ceid": "US:en"})
            for q in google_queries(popular)
        ]
        sources.append(("Google News", calls))

    for name, requests_to_make in sources:
        platform_news = name in PLATFORM_FEEDS
        is_google = name == "Google News"
        entries = read_entries(name, requests_to_make)
        if not entries:
            continue

        count = 0
        stat = {"старые": 0, "уже были": 0, "не про игру": 0, "гайд/мерч": 0, "не новость": 0}
        for entry in entries:
            link = unwrap_link(entry.get("link"))
            title = strip_tags(entry.get("title", ""))
            if is_google:
                # Google добавляет к заголовку « - название сайта»
                match = re.match(r"^(.*\S) - [^-]{2,40}$", title)
                if match:
                    title = match.group(1).strip()
            if not link or not title:
                continue
            if (link in seen_links or is_duplicate_story(title, seen_titles)
                    or is_duplicate_story(title, batch_titles)):
                stat["уже были"] += 1
                print(f"[skip] Повтор сюжета: {title}")
                continue

            published = entry_time(entry)
            if published and published < cutoff:
                stat["старые"] += 1
                continue

            if is_google:
                summary = strip_tags(entry.get("summary", "")) or title
                summary = summary[:2500]
            else:
                summary = strip_tags(entry.get("summary", ""))
                for part in entry.get("content", []) or []:
                    summary += " " + strip_tags(part.get("value", ""))
                summary = summary[:2500]

            game = find_popular_game(title, summary, popular)
            platform_story = False
            tag = ""
            if not game or platform_news:
                if ALLOW_BLOGGER_NEWS and is_blogger_story(title, summary):
                    platform_story = True
                    tag = "блогер Roblox"
                elif ALLOW_PLATFORM_NEWS and is_platform_story(title, summary, platform_news):
                    platform_story = True
                    tag = "платформа Roblox"
                elif not game:
                    stat["не про игру"] += 1
                    continue  # не про популярную игру и не новость платформы
            if is_unwanted(title, game, summary):
                stat["гайд/мерч"] += 1
                print(f"[skip] Гайд, устаревшие коды, мерч или конкурс: {title}")
                continue
            if not platform_story and not has_real_news(title, summary, game):
                stat["не новость"] += 1
                print(f"[skip] Не похоже на новость: {title}")
                continue

            batch_titles.add(norm(title))
            collected.append({
                "source": name,
                "title": title,
                "summary": summary,
                "link": link,
                "image": None if is_google else (find_image(entry) or (entry.get("news_image") if good_image(entry.get("news_image")) else None)),
                "game": game or "",
                "tag": tag,
            })
            count += 1

        details = ", ".join(f"{k} {v}" for k, v in stat.items() if v)
        print(f"[ok] {name}: подходит {count} из {len(entries)} ({details or 'ничего не отсеяно'})")

    return spread(collected, MAX_CANDIDATES)


# ========================= GEMINI =========================
def gemini_json(prompt):
    models = [GEMINI_MODEL] + [m for m in FALLBACK_MODELS if m != GEMINI_MODEL]
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.4,
        },
    }
    last_error = "нет ответа"

    for model in models:
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )

        for attempt in range(3):
            try:
                response = requests.post(
                    url,
                    json=payload,
                    headers={"x-goog-api-key": GEMINI_API_KEY},
                    timeout=90,
                )
            except requests.RequestException as error:
                last_error = f"{model}: ошибка соединения: {error}"
                if attempt < 2:
                    time.sleep(10 * (attempt + 1))
                    continue
                break

            if response.status_code == 429:
                last_error = f"{model}: превышен лимит (429)"
                if attempt < 2:
                    time.sleep(15 * (attempt + 1))
                    continue
                break

            if response.status_code in (500, 502, 503, 504):
                last_error = f"{model}: временная ошибка сервера ({response.status_code})"
                if attempt < 2:
                    time.sleep(10 * (attempt + 1))
                    continue
                break

            if response.status_code == 404:
                last_error = f"{model}: модель не найдена (404)"
                break

            try:
                response.raise_for_status()
                result = response.json()
                answer = result["candidates"][0]["content"]["parts"][0]["text"]
                answer = re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip(), flags=re.I)
                return json.loads(answer)
            except (requests.RequestException, KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
                last_error = f"{model}: не удалось обработать ответ: {error}"
                break

        print(f"Переключаюсь на следующую модель. Причина: {last_error}")

    raise RuntimeError(f"Gemini не смог обработать запрос. Последняя ошибка: {last_error}")


def choose_many(items, state, count):
    listing = "\n".join(
        f"{index}. [{item.get('game') or item.get('tag') or 'платформа Roblox'}] {item['title']} — "
        f"{item.get('summary', '')[:400]}"
        for index, item in enumerate(items)
    )
    recent = "\n".join(
        f"- {headline}" for headline in state["headlines"][-25:]
    ) or "(пока ничего)"

    prompt = f"""Ты главный редактор русскоязычного Telegram-канала про Roblox для игроков.
Ниже заголовки новостей. В квадратных скобках указана игра или «платформа Roblox».
Недавно уже опубликовано:
{recent}

Выбери до {count} подходящих новостей и расположи их по интересности и важности.
Самую интересную поставь первой. Для игровых обновлений предпочитай материалы,
в которых перечислены конкретные новые предметы, питомцы, яйца, карты или активности.
Свежие официальные коды с описанием награды тоже подходят. Не отбрасывай материал только потому, что он не самый
интересный: если это реальная новость про Roblox или популярную игру Roblox, её можно
сохранить в очередь для проверки администратором.
Суды и юридические споры выбирай только если они напрямую и существенно влияют на игроков.
Если несколько сайтов пишут об одном событии, выбери только один материал.
Не выбирай повторы уже опубликованных новостей или уже сохранённых черновиков.
Сравнивай события, а не только заголовки: другой пересказ того же события — повтор.

Отдельно укажи urgent_indices: только действительно срочные и исключительно важные новости,
которые нельзя разумно ждать до следующего часового слота. Обычная интересная новость
не должна попадать в urgent_indices. Такая новость может быть опубликована дополнительно
через 30 минут после предыдущей публикации.

{PROMPT_CATEGORIES}

Заголовки:
{listing}

Ответь только JSON такого вида:
{{"indices": [0, 2, 1], "urgent_indices": [2]}}.
Укажи номера выбранных новостей в порядке публикации. Не добавляй пояснения."""

    data = gemini_json(prompt)
    urgent_indices = set()
    for value in data.get("urgent_indices", []):
        try:
            urgent_indices.add(int(value))
        except (TypeError, ValueError):
            continue
    selected = []
    for value in data.get("indices", []):
        try:
            index = int(value)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(items) and all(existing.get("link") != items[index].get("link") for existing in selected):
            item = dict(items[index])
            item["urgent"] = index in urgent_indices
            selected.append(item)
    return selected[:count]


def rewrite_many(items):
    blocks = []
    for index, item in enumerate(items):
        blocks.append(
            f"[{index}] Игра: {item.get('game') or item.get('tag') or 'Roblox (платформа)'}\n"
            f"Заголовок: {item['title']}\nТекст: {item['summary']}"
        )

    prompt = f"""Перепиши новости для русскоязычного Telegram-канала TIMNEWS про Roblox.
Пиши коротко, живо и понятно обычным игрокам. Заголовок должен цеплять, но не преувеличивать.
Текст новости — 1–4 коротких предложения, максимум 650 символов.
Названия игр, питомцев, предметов, кодов, героев и функций оставляй как в оригинале.
Если источник перечисляет новые предметы/питомцев/активности, обязательно назови их,
а не ограничивайся фразой «вышло обновление». Для промокодов укажи сам код и награду.
Используй только подтверждённые факты из материала. Не придумывай цифры, статистику, даты, обещания разработчиков
или причины событий. Если информация не подтверждена, прямо назови её слухом/утечкой.
Не делай юридические новости основой канала. Не добавляй ссылки, СМИ и источники в текст.

В КОНЦЕ КАЖДОЙ НОВОСТИ добавь короткий вопрос к подписчикам и три варианта ответа.
Формулировки вопроса и ответов каждый раз подбирай заново под конкретную новость,
не копируй один шаблон дословно. Используй в ответах ровно эти эмодзи:
👍 — положительная реакция/согласие;
😔 — отрицательная реакция / не согласен;
😴 — нейтральная реакция / неинтересно.
Не используй 👎 или другие эмодзи вместо этих трёх.
Формат body:
[короткий текст новости]

❓ [естественный вопрос по теме]

👍 [вариант положительного ответа]
😔 [отрицательный вариант ответа]
😴 [нейтральный вариант]

Новости:
{chr(10).join(blocks)}

Перед headline выбери ОДИН тематический эмодзи для новости: он должен точно подходить к её содержанию, не быть случайным или декоративным. Верни его отдельным полем headline_emoji (только один эмодзи). Не вставляй эмодзи в сам headline.
Ответь только JSON: {{"posts": [{{"headline_emoji": "тематический эмодзи", "headline": "заголовок до 90 символов", "body": "текст новости"}}]}}.
Верни ровно {len(items)} элементов в том же порядке."""

    posts = gemini_json(prompt).get("posts", [])
    if len(posts) != len(items):
        raise ValueError("Количество переписанных новостей не совпало с количеством выбранных")
    return posts


def rewrite_one(item, instruction=""):
    instruction = (instruction or "").strip()
    prompt = f"""Перепиши новость для русскоязычного Telegram-канала TIMNEWS про Roblox.
Пиши коротко, живо и понятно игрокам. Заголовок интересный, но без кликбейта.
Текст — 1–4 коротких предложения, максимум 650 символов.
Если материал описывает обновление, назови конкретные новые предметы, питомцев, карты
или активности. Если это промокод, укажи код и подтверждённую награду.
Используй только факты из материала: не придумывай статистику, даты, обещания или детали.
Неподтверждённое обязательно обозначай как слух/утечку. Не делай суды основной темой.
В конце обязательно добавь вопрос по конкретной новости и три разные по смыслу реакции.
Формулировки каждый раз меняй под содержание новости.
Эмодзи ответов строго: 👍 положительная реакция, 😔 отрицательная реакция / не согласен,
😴 нейтральная реакция / неинтересно. Не используй 👎.
Формат body:
[1–3 предложения новости]

❓ [вопрос по теме]
👍 [положительный ответ]
😔 [отрицательный вариант]
😴 [нейтральный ответ]
Не добавляй ссылки, названия СМИ или упоминания источника.
Пожелание администратора к перефразированию: {instruction or 'нет; сохрани исходный стиль и смысл'}.
Если пожелание есть, выполни его, не меняя факты.

Игра: {item.get('game') or item.get('tag') or 'Roblox (платформа)'}
Заголовок: {item['title']}
Текст: {item.get('body') or item['summary']}

Выбери ОДИН тематический эмодзи, который подходит именно к этой новости. Верни его отдельным полем headline_emoji; не вставляй эмодзи в headline.
Ответь только JSON: {{"headline_emoji": "тематический эмодзи", "headline": "короткий заголовок до 90 символов", "body": "текст новости"}}."""
    return gemini_json(prompt)


# ========================= TELEGRAM =========================
def tg(method, **kwargs):
    # Keep a slow Telegram API call from freezing the admin service for a minute.
    response = requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}",
        data=kwargs,
        timeout=(3.05, 8),
    )
    if not response.ok and "message is not modified" not in response.text.lower():
        print(f"Telegram error ({method}): {response.text}")
    return response

def render_text(post, include_meta=False):
    headline = html.escape(str(post["headline"]).strip())
    # Keep poll reactions consistent in every post, including admin proposals and old drafts.
    body_text = (
        str(post["body"]).strip()
        .replace("😊", "👍")
        .replace("🤔", "😔")
        .replace("😐", "😴")
    )
    body = html.escape(body_text)
    footer = (
        f'<a href="{html.escape(FOOTER_URL, quote=True)}">'
        f"{html.escape(FOOTER_TEXT)}</a>"
    )
    headline_emoji = html.escape(str(post.get("headline_emoji") or "📰").strip().split()[0])
    text = f"{headline_emoji} <b>{headline}</b>"
    if body:
        text += f"\n\n{body}"
    if include_meta:
        game = html.escape(str(post.get("game") or "Roblox"))
        created = post.get("created") or time.time()
        added = datetime.fromtimestamp(created, ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y · %H:%M")
        text = f"🎮 {game} · добавлена {added}\n\n" + text
    return text + f"\n\n{footer}"


def send_post(chat_id, item, post, keyboard=None, admin=False):
    """Отправляет пост в чат. Возвращает (успех, id сообщения, было ли фото)."""
    text = render_text(post, include_meta=admin)
    image = item.get("image")
    extra = {"reply_markup": json.dumps(keyboard)} if keyboard else {}
    if image and len(text) <= 1024:
        response = tg("sendPhoto", chat_id=chat_id, photo=image, caption=text, parse_mode="HTML", **extra)
        if response.ok:
            return True, response.json()["result"]["message_id"], True
        print("Фото не отправилось, пробую текстом")
    response = tg(
        "sendMessage",
        chat_id=chat_id,
        text=text,
        parse_mode="HTML",
        disable_web_page_preview="true",
        **extra,
    )
    if response.ok:
        return True, response.json()["result"]["message_id"], False
    return False, None, False


def publish(item, post):
    """Публикует пост в канал. Источник новости намеренно не указывается."""
    image = resolve_image(item)
    if image and len(render_text(post)) > 1024:
        # Текст не помещается в подпись к фото: фото отдельно, потом текст.
        tg("sendPhoto", chat_id=CHANNEL_ID, photo=image)
        without_image = dict(item)
        without_image["image"] = None
        return send_post(CHANNEL_ID, without_image, post)[0]
    return send_post(CHANNEL_ID, item, post)[0]


# ========================= ПОДГОТОВКА ПОСТОВ =========================
def make_entries(state):
    items = collect(state)
    if not items:
        print("Новых подходящих новостей нет")
        return []

    chosen = choose_many(items, state, POSTS_PER_BATCH)
    if not chosen:
        print("Gemini не выбрал новости из найденных материалов")
        return []

    for item in chosen:
        # Читаем первоисточник, чтобы извлечь конкретные названия новинок и наград.
        if len(item.get("summary", "")) < 700:
            extra = article_text(item["link"])
            if extra:
                item["summary"] = (item.get("summary", "") + " " + extra)[:3500]

    try:
        posts = rewrite_many(chosen)
    except Exception as error:
        print(f"Не удалось переписать подборку одним запросом: {error}")
        posts = []
        for item in chosen:
            try:
                posts.append(rewrite_one(item))
            except Exception as one_error:
                print(f"Не удалось переписать новость '{item['title']}': {one_error}")
                posts.append(None)

    entries = []
    for item, post in zip(chosen, posts):
        if not post:
            continue
        headline = str(post.get("headline", "")).strip()
        body = str(post.get("body", "")).strip()
        if not headline or not body:
            print(f"[skip] Пустая публикация: {item['title']}")
            continue
        entry = dict(item)
        entry["headline_emoji"] = str(post.get("headline_emoji") or "📰").strip().split()[0]
        entry["headline"] = headline
        entry["body"] = body
        entries.append(entry)
        print(f"Подготовлено: [{item.get('game', '')}] {item['title']}")
    return entries


# ========================= РЕЖИМ «АВТО»: публикуем сразу =========================
def build_queue(state):
    entries = make_entries(state)
    if not entries:
        return False
    state["queue"] = entries
    state["built_at"] = time.time()
    save_state(state)
    print(f"Подготовлено новостей: {len(entries)}")
    return True


def refresh_drafts_dashboard(bot_state, chat_id=None, force_new=False):
    """Обновляет сводку очереди; по запросу отправляет новое видимое сообщение."""
    target = str(chat_id or OWNER_ID or "")
    if not target:
        return
    drafts = load_json(DRAFTS_FILE, [])
    next_at = float(bot_state.get("next_publish_at") or 0)
    lines = [f"🗂 Черновики: {len(drafts)}"]
    if not bot_state.get("auto_publish_enabled", True):
        lines.append("⏸️ Автопубликация выключена — поиск продолжается, новые новости сохраняются в черновики.")
    elif next_at:
        local_time = datetime.fromtimestamp(next_at, ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y в %H:%M")
        lines.append(f"🕒 Следующая публикация: {local_time}")
    if drafts:
        lines.extend(["", "Очередь публикации:"])
        for index, draft in enumerate(drafts[:20], 1):
            game = draft.get("game") or "Roblox"
            headline = str(draft.get("headline") or "Без заголовка").replace("\n", " ")
            if len(headline) > 85:
                headline = headline[:82] + "..."
            lines.append(f"{index}. {game} — {headline}")
        if len(drafts) > 20:
            lines.append(f"...и ещё {len(drafts) - 20}")
    else:
        lines.append("📭 Черновик пустой — новых новостей пока нет.")
    message_text = "\n".join(lines)
    dashboard = bot_state.get("drafts_dashboard") or {}
    if not force_new and dashboard.get("chat_id") == target and dashboard.get("message_id"):
        response = tg("editMessageText", chat_id=target, message_id=dashboard["message_id"],
                      text=message_text, disable_web_page_preview="true")
        if response.ok or "message is not modified" in response.text.lower():
            return
    response = tg("sendMessage", chat_id=target, text=message_text, disable_web_page_preview="true")
    if response.ok:
        bot_state["drafts_dashboard"] = {
            "chat_id": target,
            "message_id": response.json()["result"]["message_id"],
        }


def queue_add_entries(entries, state, bot_state, notify=True, chat_id=None):
    """Добавляет найденные новости в постоянную очередь черновиков."""
    drafts = load_json(DRAFTS_FILE, [])
    # Проверяем и опубликованную историю, и текущую очередь.
    # Добавление в черновики не считается публикацией: удалённая новость
    # сможет снова попасть в подборку, если источник всё ещё её предлагает.
    existing_links = {
        str(value) for value in (state.get("links", []) +
        [d.get("link") for d in drafts]) if value
    }
    scheduled = load_scheduled()
    known_entries = list(state.get("story_texts", []))
    known_entries += [{"title": value} for value in state.get("titles", [])]
    known_entries += drafts + scheduled
    existing_titles = list(state.get("titles", [])) + list(state.get("headlines", [])) + [
        str(d.get("title") or "") for d in drafts if d.get("title")
    ]
    added = 0
    for entry in entries:
        link = str(entry.get("link") or "")
        title = str(entry.get("title") or "")
        if ((link and link in existing_links)
                or (title and is_duplicate_story(title, existing_titles))
                or is_duplicate_entry(entry, known_entries)):
            print(f"[duplicate] Пропущен повтор новости: {title[:120]}")
            continue
        draft = {
            "id": "d" + uuid.uuid4().hex[:10],
            "headline_emoji": entry.get("headline_emoji") or "📰",
            "headline": entry["headline"],
            "body": entry["body"],
            "image": resolve_image(entry),
            "game": entry.get("game", ""),
            "link": link,
            "source": entry.get("source", ""),
            "title": title,
            "story_text": str(entry.get("summary") or entry.get("story_text") or "")[:5000],
            "created": time.time(),
            "urgent": bool(entry.get("urgent")),
        }
        target_chat = chat_id or OWNER_ID
        if notify and target_chat:
            send_draft_preview(target_chat, draft)
        drafts.append(draft)
        if link:
            existing_links.add(link)
        if title:
            existing_titles.append(title)
        known_entries.append(draft)
        added += 1
    save_json(DRAFTS_FILE, drafts)
    if added:
        print("В очередь добавлено новостей:", added)
    refresh_drafts_dashboard(bot_state)
    return added


def queue_main(state, bot_state):
    """Ищет новости постоянно; автопубликация зависит от сохранённого режима."""
    auto_enabled = bool(bot_state.get("auto_publish_enabled", True))
    if auto_enabled:
        process_due_scheduled(state)
    now = time.time()
    next_publish = float(bot_state.get("next_publish_at") or 0)
    if bot_state.get("schedule_version") != 2:
        # Однократная миграция старого расписания: не публикуем сразу
        # после обновления, сначала собираем черновики.
        next_publish = now + AUTO_INTERVAL_SECONDS
        bot_state["next_publish_at"] = next_publish
        bot_state["next_search_at"] = now
        bot_state["urgent_publish_at"] = 0
        bot_state["schedule_version"] = 2
    elif not next_publish:
        next_publish = now + AUTO_INTERVAL_SECONDS
        bot_state["next_publish_at"] = next_publish
    if not bot_state.get("next_search_at"):
        bot_state["next_search_at"] = now
    urgent_at = float(bot_state.get("urgent_publish_at") or 0)
    due_normal = auto_enabled and now >= next_publish
    due_urgent = auto_enabled and bool(urgent_at and now >= urgent_at)
    drafts = load_json(DRAFTS_FILE, [])
    # При первом запуске после обновления заменяем старые кнопки и добавляем
    # метаданные к уже существующим сообщениям черновиков.
    if not bot_state.get("draft_previews_migrated"):
        for saved_draft in drafts:
            if saved_draft.get("preview"):
                try:
                    update_draft_preview(saved_draft)
                except Exception as error:
                    print("Не удалось обновить старый предпросмотр:", error)
        save_json(DRAFTS_FILE, drafts)
        bot_state["draft_previews_migrated"] = True

    # В обычном режиме ищем в слоты публикации и когда очередь пуста.
    # В режиме черновиков продолжаем поиск каждые 10 минут, даже если очередь не пуста.
    should_search = (
        due_normal or due_urgent
        or ((not auto_enabled or not drafts)
            and now >= float(bot_state.get("next_search_at") or 0))
    )
    if should_search:
        try:
            entries = make_entries(state)
            queue_add_entries(entries, state, bot_state, notify=True)
        except Exception as error:
            print("Ошибка поиска и подготовки новостей:", error)
        bot_state["last_search_at"] = now
        bot_state["next_search_at"] = now + SEARCH_RETRY_SECONDS
        drafts = load_json(DRAFTS_FILE, [])

    if not due_normal and not due_urgent:
        if should_search and not drafts:
            # Пока часовой слот ещё не наступил, меняем только время поиска.
            bot_state["next_search_at"] = now + SEARCH_RETRY_SECONDS
            refresh_drafts_dashboard(bot_state)
        return

    selected_index = 0
    if due_urgent:
        urgent_index = next((i for i, draft in enumerate(drafts) if draft.get("urgent")), None)
        if urgent_index is not None:
            selected_index = urgent_index
        elif not due_normal:
            bot_state["urgent_publish_at"] = 0
            refresh_drafts_dashboard(bot_state)
            return

    if not drafts:
        bot_state["urgent_publish_at"] = 0
        # Если подошёл слот, но новостей нет, отложим слот на 10 минут.
        # При обычном стартовом поиске часовой график не сдвигаем.
        if due_normal or due_urgent:
            bot_state["next_publish_at"] = now + SEARCH_RETRY_SECONDS
        bot_state["next_search_at"] = now + SEARCH_RETRY_SECONDS
        refresh_drafts_dashboard(bot_state)
        print("Новостей пока нет. Повторный поиск через 10 минут.")
        return

    draft = drafts[selected_index]
    if not publish(draft, draft):
        bot_state["next_publish_at"] = now + SEARCH_RETRY_SECONDS
        if due_urgent:
            bot_state["urgent_publish_at"] = now + SEARCH_RETRY_SECONDS
        refresh_drafts_dashboard(bot_state)
        return

    mark_preview(draft, "✅ Опубликовано автоматически")
    drafts.pop(selected_index)
    save_json(DRAFTS_FILE, drafts)
    if draft.get("link"):
        state["links"].append(draft["link"])
    if draft.get("title"):
        state["titles"].append(norm(draft["title"]))
    state["headlines"].append(str(draft.get("headline", "")).strip())
    state.setdefault("story_texts", []).append({
        "title": draft.get("title", ""),
        "headline": draft.get("headline", ""),
        "story_text": draft.get("story_text") or draft.get("body", ""),
    })
    save_state(state)

    if due_normal:
        bot_state["next_publish_at"] = now + AUTO_INTERVAL_SECONDS
    if due_urgent:
        bot_state["urgent_publish_at"] = 0

    if not drafts:
        # После публикации последнего черновика следующий слот остаётся часовым.
        bot_state["next_publish_at"] = now + AUTO_INTERVAL_SECONDS
        bot_state["next_search_at"] = now + SEARCH_RETRY_SECONDS
    else:
        bot_state["next_search_at"] = bot_state["next_publish_at"]
        if any(d.get("urgent") for d in drafts) and not bot_state.get("urgent_publish_at"):
            bot_state["urgent_publish_at"] = now + IMPORTANT_POST_DELAY_SECONDS

    print("Опубликовано автоматически:", draft.get("headline"))
    refresh_drafts_dashboard(bot_state)


# ========================= ОЧЕРЕДЬ ЧЕРНОВИКОВ =========================



# ========================= ЗАПЛАНИРОВАННЫЕ ПУБЛИКАЦИИ =========================
LOCAL_TZ = ZoneInfo("Europe/Berlin")
SCHEDULE_PRESETS = [
    ("Через 1 минуту", 60, "1m"), ("Через 30 минут", 1800, "30m"),
    ("Через 1 час", 3600, "1h"), ("Через 2 часа", 7200, "2h"),
    ("Через 5 часов", 18000, "5h"), ("Через 10 часов", 36000, "10h"),
]


def load_scheduled():
    items = load_json(SCHEDULED_FILE, [])
    return items if isinstance(items, list) else []


def schedule_keyboard(draft_id):
    rows = [[{"text": label, "callback_data": f"delay:{code}:{draft_id}"}]
            for label, _seconds, code in SCHEDULE_PRESETS]
    rows.append([{"text": "📅 Выбрать дату и время", "callback_data": f"custom:{draft_id}"}])
    rows.append([{"text": "Отмена", "callback_data": "noop"}])
    return {"inline_keyboard": rows}


def schedule_draft(draft_id, publish_at, chat_id, state):
    drafts = load_json(DRAFTS_FILE, [])
    index = next((i for i, item in enumerate(drafts) if item.get("id") == draft_id), None)
    if index is None:
        return False
    draft = dict(drafts.pop(index))
    draft["scheduled_at"] = float(publish_at)
    draft["scheduled_chat"] = chat_id
    scheduled = [item for item in load_scheduled() if item.get("id") != draft_id]
    scheduled.append(draft)
    save_json(SCHEDULED_FILE, sorted(scheduled, key=lambda item: float(item.get("scheduled_at") or 0)))
    save_json(DRAFTS_FILE, drafts)
    mark_preview(draft, "🕒 Запланировано")
    refresh_drafts_dashboard(state, chat_id)
    local_time = datetime.fromtimestamp(publish_at, LOCAL_TZ).strftime("%d.%m.%Y в %H:%M")
    tg("sendMessage", chat_id=chat_id, text=f"🕒 Публикация запланирована на {local_time}.")
    return True


def show_scheduled_posts(chat_id):
    scheduled = sorted(load_scheduled(), key=lambda item: float(item.get("scheduled_at") or 0))
    if not scheduled:
        tg("sendMessage", chat_id=chat_id, text="🕒 Запланированных публикаций пока нет.")
        return
    tg("sendMessage", chat_id=chat_id, text=f"🕒 Запланировано публикаций: {len(scheduled)}")
    for item in scheduled:
        when = datetime.fromtimestamp(float(item.get("scheduled_at") or 0), LOCAL_TZ).strftime("%d.%m.%Y в %H:%M")
        headline = html.escape(str(item.get("headline") or "Без заголовка"))
        keyboard = {"inline_keyboard": [
            [{"text": "✅ Опубликовать сейчас", "callback_data": f"spublish:{item['id']}"}],
            [{"text": "🕓 Изменить время", "callback_data": f"schange:{item['id']}"},
             {"text": "❌ Отменить", "callback_data": f"scancel:{item['id']}"}],
        ]}
        tg("sendMessage", chat_id=chat_id, text=f"<b>{headline}</b>\n🗓 {when}",
           parse_mode="HTML", reply_markup=json.dumps(keyboard))


def parse_local_schedule(value):
    try:
        local_dt = datetime.strptime(value.strip(), "%d.%m.%Y %H:%M").replace(tzinfo=LOCAL_TZ)
    except ValueError:
        return None
    timestamp = local_dt.timestamp()
    return timestamp if timestamp > time.time() + 30 else None


def record_published(draft, state_data=None):
    state_data = state_data if state_data is not None else load_state()
    if draft.get("link"):
        state_data["links"].append(draft["link"])
    if draft.get("title"):
        state_data["titles"].append(norm(draft["title"]))
    state_data["headlines"].append(str(draft.get("headline") or ""))
    state_data.setdefault("story_texts", []).append({
        "title": draft.get("title", ""),
        "headline": draft.get("headline", ""),
        "story_text": draft.get("story_text") or draft.get("body", ""),
    })
    save_state(state_data)


def process_due_scheduled(state_data=None, allow_publish=True):
    if not allow_publish:
        return
    scheduled = load_scheduled()
    if not scheduled:
        return
    now = time.time()
    changed = False
    for item in list(scheduled):
        if float(item.get("scheduled_at") or 0) > now:
            continue
        if publish(item, item):
            mark_preview(item, "✅ Опубликовано по расписанию")
            record_published(item, state_data)
            scheduled.remove(item)
            changed = True
            print("Опубликовано по расписанию:", item.get("headline"))
        else:
            item["scheduled_at"] = now + 60
            changed = True
            print("Ошибка запланированной публикации; повтор через минуту.")
    if changed:
        save_json(SCHEDULED_FILE, sorted(scheduled, key=lambda item: float(item.get("scheduled_at") or 0)))


def process_scheduled_callback(action, draft_id, callback_id, chat_id, state, user_id):
    scheduled = load_scheduled()
    item = next((entry for entry in scheduled if entry.get("id") == draft_id), None)
    if not item:
        callback_answer(callback_id, "Запланированная публикация не найдена")
        tg("sendMessage", chat_id=chat_id, text="Эта запланированная публикация уже не найдена.")
        return
    if action == "scancel":
        scheduled.remove(item)
        save_json(SCHEDULED_FILE, scheduled)
        mark_preview(item, "↩️ Возвращено в черновики")
        drafts = load_json(DRAFTS_FILE, [])
        restored = {key: value for key, value in item.items()
                    if key not in ("scheduled_at", "scheduled_chat")}
        drafts.append(restored)
        save_json(DRAFTS_FILE, drafts)
        update_draft_preview(restored)
        save_json(DRAFTS_FILE, drafts)
        callback_answer(callback_id, "Возвращено в черновики")
        refresh_drafts_dashboard(state, chat_id)
    elif action == "spublish":
        if publish(item, item):
            mark_preview(item, "✅ Опубликовано вручную")
            record_published(item)
            scheduled.remove(item)
            save_json(SCHEDULED_FILE, scheduled)
            callback_answer(callback_id, "Опубликовано!")
            tg("sendMessage", chat_id=chat_id, text="✅ Запланированная новость опубликована.")
        else:
            callback_answer(callback_id, "Ошибка публикации")
            tg("sendMessage", chat_id=chat_id, text="Не удалось опубликовать новость. Черновик оставлен в расписании.")
    elif action == "schange":
        state["sessions"][user_id] = {"mode": "schedule_custom", "draft_id": draft_id, "scheduled": True}
        callback_answer(callback_id, "Жду дату и время")
        tg("sendMessage", chat_id=chat_id,
           text="Пришли новую дату и время по немецкому времени в формате ДД.ММ.ГГГГ ЧЧ:ММ. Например: 31.12.2026 18:30")


def draft_keyboard(draft_id):
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Опубликовать сейчас", "callback_data": f"ok:{draft_id}"},
                {"text": "❌ Удалить", "callback_data": f"no:{draft_id}"},
            ],
            [{"text": "🔄 Перефразировать", "callback_data": f"rw:{draft_id}"}],
            [{"text": "🕒 Запланировать", "callback_data": f"plan:{draft_id}"}],
            [
                {"text": "⬆️ В начало", "callback_data": f"top:{draft_id}"},
                {"text": "⬆️ Выше", "callback_data": f"up:{draft_id}"},
                {"text": "⬇️ Ниже", "callback_data": f"down:{draft_id}"},
            ],
        ]
    }


def mark_preview(draft, label):
    preview = draft.get("preview")
    if not preview or not preview.get("msg_id"):
        return
    keyboard = {"inline_keyboard": [[{"text": label, "callback_data": "noop"}]]}
    tg(
        "editMessageReplyMarkup",
        chat_id=preview["chat"],
        message_id=preview["msg_id"],
        reply_markup=json.dumps(keyboard),
    )


# ========================= TELEGRAM ADMIN SERVICE =========================
BOT_STATE_FILE = data_path("bot_state.json")


def is_owner(user_id):
    return str(user_id) in OWNER_IDS


def settings_keyboard():
    return {"keyboard": [
        [{"text": "▶️ Включить"}, {"text": "⏸️ Отключить"}],
        [{"text": "❌ Отмена"}],
    ], "resize_keyboard": True}


def admin_menu():
    return {"keyboard": [
        [{"text": "📰 Новости"}, {"text": "➕ Предложить новость"}],
        [{"text": "⚙️ Настройки"}, {"text": "🗂 Черновики"}],
        [{"text": "🕒 Запланировано"}],
    ], "resize_keyboard": True}


def session_menu():
    return {"keyboard": [
        [{"text": "✅ Готово"}, {"text": "Отмена"}],
    ], "resize_keyboard": True}


def bot_state_load():
    data = load_json(BOT_STATE_FILE, {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("offset", 0)
    data.setdefault("sessions", {})
    data.setdefault("next_publish_at", 0)
    data.setdefault("urgent_publish_at", 0)
    data.setdefault("next_search_at", 0)
    data.setdefault("auto_publish_enabled", True)
    data.setdefault("drafts_dashboard", None)
    return data


def bot_state_save(data):
    save_json(BOT_STATE_FILE, data)


def send_admin_menu(chat_id, text="Пульт TIMNEWS готов."):
    tg("sendMessage", chat_id=chat_id, text=text, reply_markup=json.dumps(admin_menu()))


_ANSWERED_CALLBACK_IDS = set()


def callback_answer(callback_id, text):
    """Отвечает Telegram на callback сразу и не пытается ответить повторно."""
    if not callback_id or callback_id in _ANSWERED_CALLBACK_IDS:
        return
    _ANSWERED_CALLBACK_IDS.add(callback_id)
    if len(_ANSWERED_CALLBACK_IDS) > 2000:
        _ANSWERED_CALLBACK_IDS.clear()
        _ANSWERED_CALLBACK_IDS.add(callback_id)
    tg("answerCallbackQuery", callback_query_id=callback_id, text=text)


def send_draft_preview(chat_id, draft):
    ok, msg_id, photo = send_post(chat_id, draft, draft, draft_keyboard(draft["id"]), admin=True)
    if ok:
        draft["preview"] = {"chat": chat_id, "msg_id": msg_id, "photo": photo}
    return ok


def update_draft_preview(draft):
    preview = draft.get("preview") or {}
    if not preview.get("msg_id"):
        return send_draft_preview(OWNER_ID, draft)
    field = "caption" if preview.get("photo") else "text"
    method = "editMessageCaption" if preview.get("photo") else "editMessageText"
    response = tg(
        method,
        chat_id=preview.get("chat", OWNER_ID),
        message_id=preview["msg_id"],
        **{field: render_text(draft, include_meta=True)},
        parse_mode="HTML",
        reply_markup=json.dumps(draft_keyboard(draft["id"])),
    )
    if response.ok or "message is not modified" in response.text.lower():
        return True
    return send_draft_preview(preview.get("chat", OWNER_ID), draft)


def make_proposal_draft(chat_id, user_id, session, bot_state):
    raw = "\n".join(session.get("texts", [])).strip()
    if not raw:
        tg("sendMessage", chat_id=chat_id, text="Сначала пришли текст или ссылку на новость.")
        return
    item = {"title": raw[:300], "summary": raw[:2500], "link": "",
            "source": "Предложение администратора", "game": "", "image": session.get("photo")}
    try:
        rewritten = rewrite_one(item)
        headline = str(rewritten.get("headline", "")).strip()
        body = str(rewritten.get("body", "")).strip()
        if not headline or not body:
            raise ValueError("Пустой ответ Gemini")
    except Exception as error:
        print("Proposal rewrite error:", error)
        tg("sendMessage", chat_id=chat_id, text="Не удалось обработать новость. Попробуй позже.")
        return
    draft = {"id": "u" + uuid.uuid4().hex[:10], "headline": headline, "body": body,
             "image": session.get("photo"), "game": "", "link": "",
             "source": "Предложение администратора", "title": raw[:300],
             "created": time.time(), "submitted_by": str(user_id)}
    drafts = load_json(DRAFTS_FILE, [])
    drafts.append(draft)
    save_json(DRAFTS_FILE, drafts)
    send_draft_preview(chat_id, draft)
    save_json(DRAFTS_FILE, drafts)
    refresh_drafts_dashboard(bot_state, chat_id)
    tg("sendMessage", chat_id=chat_id, text="✅ Черновик готов и добавлен в очередь.")


def proposal_worker(chat_id, user_id, session, bot_state):
    """Обрабатывает предложение отдельно, чтобы не останавливать приём кнопок."""
    try:
        make_proposal_draft(chat_id, user_id, session, bot_state)
    except Exception as error:
        print("Proposal worker error:", error)
        tg("sendMessage", chat_id=chat_id,
           text="Не удалось обработать предложение. Попробуй ещё раз позже.")


def rewrite_draft_worker(chat_id, draft_id, instruction):
    """Перефразирует черновик в фоне, не блокируя приём следующих нажатий."""
    try:
        drafts = load_json(DRAFTS_FILE, [])
        draft = next((item for item in drafts if item.get("id") == draft_id), None)
        if not draft:
            tg("sendMessage", chat_id=chat_id, text="Черновик не найден.")
            return
        rewritten = rewrite_one(draft, instruction)
        headline = str(rewritten.get("headline") or "").strip()
        body = str(rewritten.get("body") or "").strip()
        if not headline or not body:
            raise ValueError("Пустой ответ Gemini")
        draft["headline_emoji"] = str(
            rewritten.get("headline_emoji") or draft.get("headline_emoji") or "📰"
        ).strip().split()[0]
        draft["headline"] = headline[:90]
        draft["body"] = body[:900]
        if not update_draft_preview(draft):
            raise RuntimeError("Не удалось обновить сообщение с черновиком")
        save_json(DRAFTS_FILE, drafts)
        tg("sendMessage", chat_id=chat_id, text="Готово! Новая версия сохранена в черновике.")
        refresh_drafts_dashboard(bot_state_load(), chat_id)
    except Exception as error:
        print("Draft rewrite error:", error)
        tg("sendMessage", chat_id=chat_id,
           text="Не удалось перефразировать новость. Попробуй ещё раз позже.")


def drafts_queue_worker(chat_id):
    """Показывает карточки очереди и её нумерованный список."""
    try:
        drafts = load_json(DRAFTS_FILE, [])
        bot_state = bot_state_load()
        if not drafts:
            tg("sendMessage", chat_id=chat_id,
               text="📭 Черновик пустой. Новых подготовленных новостей пока нет.")
        else:
            numbered = ["🔢 Выбор черновика по номеру:"]
            numbered.extend(
                f"{index}. {str(draft.get('headline') or 'Без заголовка')[:100]}"
                for index, draft in enumerate(drafts, 1)
            )
            numbered.append("\nОтправь номер, например 2, чтобы отдельно открыть нужную карточку.")
            tg("sendMessage", chat_id=chat_id, text="\n".join(numbered))
        refresh_drafts_dashboard(bot_state, chat_id)
        for draft in drafts:
            if not send_draft_preview(chat_id, draft):
                tg("sendMessage", chat_id=chat_id,
                   text=f"⚠️ Не удалось показать карточку черновика: {draft.get('headline', 'Без заголовка')}")
        # Merge preview message IDs into the latest queue snapshot. This avoids
        # restoring a draft that another worker published or deleted meanwhile.
        preview_by_id = {
            item.get("id"): item.get("preview")
            for item in drafts if item.get("id") and item.get("preview")
        }
        latest_drafts = load_json(DRAFTS_FILE, [])
        for saved_draft in latest_drafts:
            if saved_draft.get("id") in preview_by_id:
                saved_draft["preview"] = preview_by_id[saved_draft["id"]]
        save_json(DRAFTS_FILE, latest_drafts)
        # Do not save this worker's stale bot_state snapshot: the polling loop
        # may already have advanced the Telegram update offset.
    except Exception as error:
        print("Draft queue display error:", error)
        tg("sendMessage", chat_id=chat_id,
           text="Не удалось загрузить черновики. Попробуй открыть раздел ещё раз.")


def draft_select_worker(chat_id, number):
    """Отправляет полную интерактивную карточку выбранного черновика."""
    try:
        drafts = load_json(DRAFTS_FILE, [])
        if number < 1 or number > len(drafts):
            tg("sendMessage", chat_id=chat_id,
               text=f"Черновика №{number} нет в очереди. Открой «🗂 Черновики» и проверь список.")
            return
        draft = drafts[number - 1]
        if not send_draft_preview(chat_id, draft):
            tg("sendMessage", chat_id=chat_id,
               text="Не удалось открыть карточку. Попробуй ещё раз.")
            return
        latest_drafts = load_json(DRAFTS_FILE, [])
        preview = draft.get("preview")
        for saved_draft in latest_drafts:
            if saved_draft.get("id") == draft.get("id") and preview:
                saved_draft["preview"] = preview
                break
        save_json(DRAFTS_FILE, latest_drafts)
    except Exception as error:
        print("Draft selection error:", error)
        tg("sendMessage", chat_id=chat_id,
           text="Не удалось открыть выбранный черновик. Попробуй ещё раз.")


def scheduled_list_worker(chat_id):
    try:
        show_scheduled_posts(chat_id)
    except Exception as error:
        print("Scheduled list display error:", error)
        tg("sendMessage", chat_id=chat_id,
           text="Не удалось загрузить запланированные публикации. Попробуй ещё раз.")


def dashboard_refresh_worker(chat_id):
    try:
        refresh_drafts_dashboard(bot_state_load(), chat_id)
    except Exception as error:
        print("Dashboard refresh error:", error)


def publish_callback_worker(callback, state):
    """Публикует новость в фоне после немедленного ответа на нажатие."""
    chat_id = ((callback.get("message") or {}).get("chat") or {}).get("id")
    action = (callback.get("data") or "").partition(":")[0]
    try:
        _process_admin_callback(callback, state)
        if action == "ok":
            tg("sendMessage", chat_id=chat_id, text="✅ Новость опубликована.")
    except Exception as error:
        print("Admin publish worker error:", error)
        tg("sendMessage", chat_id=chat_id,
           text="Не удалось выполнить публикацию. Черновик сохранён, попробуй ещё раз.")


def manual_search_worker(chat_id, user_id):
    """Ручной поиск добавляет результаты в общую очередь, не публикуя их сразу."""
    if not MANUAL_SEARCH_LOCK.acquire(blocking=False):
        tg("sendMessage", chat_id=chat_id, text="Поиск уже выполняется. Дождись его завершения.")
        return
    try:
        tg("sendMessage", chat_id=chat_id, text="🔎 Ищу свежие новости Roblox. Это может занять несколько минут.")
        # Не держим общий файловый lock во время сетевого поиска и Gemini:
        # иначе меню и кнопки администратора зависают на несколько минут.
        state_data = load_state()
        bot_state = bot_state_load()
        entries = make_entries(state_data)
        added = queue_add_entries(entries, state_data, bot_state, notify=True, chat_id=chat_id)
        bot_state_save(bot_state)
        if added:
            tg("sendMessage", chat_id=chat_id, text=f"✅ Поиск завершён. В черновики добавлено новостей: {added}.")
        else:
            tg("sendMessage", chat_id=chat_id, text="📭 Поиск завершён. Подходящих новых новостей нет — черновик пустой.")
    except Exception as error:
        print("Manual search error:", error)
        tg("sendMessage", chat_id=chat_id, text="Во время ручного поиска произошла ошибка. Посмотри журнал FadeHost.")
    finally:
        MANUAL_SEARCH_LOCK.release()


def process_admin_message(message, state):
    user_id = str(message.get("from", {}).get("id", ""))
    chat = message.get("chat", {})
    chat_id = chat.get("id")
    if not chat_id or chat.get("type") != "private":
        return
    text = (message.get("text") or message.get("caption") or "").strip()
    if not is_owner(user_id):
        if text.startswith("/start"):
            tg("sendMessage", chat_id=chat_id, text="Привет! Это бот новостей TIMNEWS.")
        return
    session = state["sessions"].get(user_id, {})
    if text.startswith("/start") or text == "/menu":
        state["sessions"].pop(user_id, None)
        send_admin_menu(chat_id)
        threading.Thread(
            target=dashboard_refresh_worker, args=(chat_id,),
            name="timnews-dashboard-refresh", daemon=True,
        ).start()
    elif text in ("Отмена", "❌ Отмена", "/cancel"):
        state["sessions"].pop(user_id, None)
        send_admin_menu(chat_id, "Действие отменено.")
    elif text == "▶️ Включить":
        already_enabled = bool(state.get("auto_publish_enabled", True))
        state["auto_publish_enabled"] = True
        if not already_enabled:
            state["next_publish_at"] = time.time() + AUTO_INTERVAL_SECONDS
            state["urgent_publish_at"] = 0
            state["next_search_at"] = time.time()
        bot_state_save(state)
        tg("sendMessage", chat_id=chat_id,
           text=("✅ TIMNEWS работает автоматически.\n\n"
                 "Расписание: одна публикация примерно раз в час. Если найдена действительно "
                 "срочная новость, дополнительная публикация — через 30 минут."),
           reply_markup=json.dumps(admin_menu()))
    elif text == "⏸️ Отключить":
        state["auto_publish_enabled"] = False
        state["urgent_publish_at"] = 0
        bot_state_save(state)
        tg("sendMessage", chat_id=chat_id,
           text=("⏸️ Автоматическая публикация выключена.\n\n"
                 "TIMNEWS продолжает искать новости и присылать их в черновики. "
                 "Публикаций в канал не будет."),
           reply_markup=json.dumps(admin_menu()))
    elif text in ("➕ Предложить новость", "/suggest"):
        state["sessions"][user_id] = {"mode": "proposal", "texts": [], "photo": None}
        tg("sendMessage", chat_id=chat_id,
           text="Пришли текст новости или ссылку с описанием. Можно добавить фото. Когда закончишь, нажми «Готово».",
           reply_markup=json.dumps(session_menu()))
    elif text == "📰 Новости":
        tg("sendMessage", chat_id=chat_id,
           text=("Раздел новостей TIMNEWS. Бот ищет обновления игр и конкретные новинки: "
                 "питомцев, предметы, события, награды и свежие промокоды. "
                 "Поиск можно запустить вручную."),
           reply_markup=json.dumps({"inline_keyboard": [[
               {"text": "🔄 Найти новости сейчас", "callback_data": "search_now"}
           ]]}))
    elif text == "⚙️ Настройки":
        bot_state = bot_state_load()
        enabled = bot_state.get("auto_publish_enabled", True)
        status = (
            "✅ Автоматическая публикация включена.\n\n"
            "Расписание: одна публикация примерно раз в час. Если найдена действительно "
            "срочная новость, дополнительная публикация — через 30 минут."
            if enabled else
            "⏸️ Автоматическая публикация выключена.\n\n"
            "Бот продолжает искать новости и сохранять их в черновики. "
            "В канал автоматически ничего не публикуется."
        )
        tg("sendMessage", chat_id=chat_id, text="⚙️ Режим работы TIMNEWS\n\n" + status,
           reply_markup=json.dumps(settings_keyboard()))
    elif text == "🗂 Черновики":
        state["sessions"][user_id] = {"mode": "draft_select"}
        threading.Thread(
            target=drafts_queue_worker, args=(chat_id,),
            name="timnews-drafts-display", daemon=True,
        ).start()
    elif text == "🕒 Запланировано":
        threading.Thread(
            target=scheduled_list_worker, args=(chat_id,),
            name="timnews-scheduled-display", daemon=True,
        ).start()
    elif session.get("mode") == "draft_select":
        if not text.isdigit():
            tg("sendMessage", chat_id=chat_id,
               text="Отправь номер черновика цифрами, например 2. Чтобы выйти, нажми «Отмена».")
            return
        number = int(text)
        if number < 1:
            tg("sendMessage", chat_id=chat_id,
               text="Номер должен быть больше нуля. Отправь номер черновика ещё раз.")
            return
        threading.Thread(
            target=draft_select_worker, args=(chat_id, number),
            name="timnews-draft-select", daemon=True,
        ).start()
    elif session.get("mode") == "schedule_custom":
        scheduled_at = parse_local_schedule(text)
        if not scheduled_at:
            tg("sendMessage", chat_id=chat_id, text="Укажи будущую дату в формате ДД.ММ.ГГГГ ЧЧ:ММ, например 31.12.2026 18:30.")
            return
        draft_id = session.get("draft_id")
        if session.get("scheduled"):
            items = load_scheduled()
            item = next((entry for entry in items if entry.get("id") == draft_id), None)
            if not item:
                state["sessions"].pop(user_id, None)
                tg("sendMessage", chat_id=chat_id, text="Запланированная публикация не найдена.")
                return
            item["scheduled_at"] = scheduled_at
            save_json(SCHEDULED_FILE, sorted(items, key=lambda entry: float(entry.get("scheduled_at") or 0)))
            state["sessions"].pop(user_id, None)
            tg("sendMessage", chat_id=chat_id, text="Время публикации изменено.")
            show_scheduled_posts(chat_id)
        elif schedule_draft(draft_id, scheduled_at, chat_id, state):
            state["sessions"].pop(user_id, None)
        else:
            tg("sendMessage", chat_id=chat_id, text="Черновик не найден.")
    elif session.get("mode") == "rewrite":
        instruction = text.strip()
        if not instruction:
            tg("sendMessage", chat_id=chat_id,
               text="Напиши, как изменить новость: например, «сделай короче» или «добавь интригу».")
            return
        draft_id = session.get("draft_id")
        drafts = load_json(DRAFTS_FILE, [])
        if not any(item.get("id") == draft_id for item in drafts):
            state["sessions"].pop(user_id, None)
            tg("sendMessage", chat_id=chat_id, text="Черновик не найден.")
            return
        state["sessions"].pop(user_id, None)
        tg("sendMessage", chat_id=chat_id,
           text="⏳ Перефразирую новость. Остальные кнопки продолжают работать.")
        threading.Thread(
            target=rewrite_draft_worker, args=(chat_id, draft_id, instruction),
            name="timnews-draft-rewrite", daemon=True,
        ).start()
    elif session.get("mode") == "proposal":
        if text.lower() in ("готово", "✅ готово", "/done"):
            if not session.get("texts"):
                tg("sendMessage", chat_id=chat_id,
                   text="Сначала пришли текст новости или ссылку. Фото можно добавить вместе с текстом. Предложение пока не отправлено.")
                return
            state["sessions"].pop(user_id, None)
            tg("sendMessage", chat_id=chat_id,
               text="⏳ Принято! Обрабатываю предложение, проверяю материал и готовлю черновик. Это может занять немного времени.",
               reply_markup=json.dumps(admin_menu()))
            threading.Thread(
                target=proposal_worker,
                args=(chat_id, user_id, session, dict(state)),
                name="timnews-proposal",
                daemon=True,
            ).start()
            return
        photos = message.get("photo") or []
        if photos:
            session["photo"] = photos[-1].get("file_id")
        if text:
            session.setdefault("texts", []).append(text)
        state["sessions"][user_id] = session
        tg("sendMessage", chat_id=chat_id, text="Принято. Отправь ещё материалы или нажми «Готово».")
    elif text:
        send_admin_menu(chat_id, "Выбери действие в меню.")


def _process_admin_callback(callback, state):
    user_id = str(callback.get("from", {}).get("id", ""))
    callback_id = callback.get("id")
    callback_chat = (callback.get("message") or {}).get("chat") or {}
    if not is_owner(user_id) or callback_chat.get("type") != "private":
        callback_answer(callback_id, "Нет доступа")
        return
    # Каждый обработчик ниже сам отвечает конкретным результатом действия.
    # Не отправляем общий ответ заранее: он блокирует более полезное уведомление.
    action, _, draft_id = callback.get("data", "").partition(":")
    if action == "mode_on":
        already_enabled = bool(state.get("auto_publish_enabled", True))
        state["auto_publish_enabled"] = True
        if not already_enabled:
            state["next_publish_at"] = time.time() + AUTO_INTERVAL_SECONDS
            state["urgent_publish_at"] = 0
            state["next_search_at"] = time.time()
        callback_answer(callback_id, "Автопубликация включена")
        tg("sendMessage", chat_id=callback_chat.get("id"),
           text=("✅ TIMNEWS работает автоматически.\n\n"
                 "Расписание: одна публикация примерно раз в час. Если найдена действительно "
                 "срочная новость, дополнительная публикация — через 30 минут."),
           reply_markup=json.dumps(admin_menu()))
        return
    if action == "mode_off":
        state["auto_publish_enabled"] = False
        state["urgent_publish_at"] = 0
        callback_answer(callback_id, "Автопубликация выключена")
        tg("sendMessage", chat_id=callback_chat.get("id"),
           text=("⏸️ Автоматическая публикация выключена.\n\n"
                 "TIMNEWS продолжает искать новости и присылать их в черновики. "
                 "Публикаций в канал не будет."),
           reply_markup=json.dumps(admin_menu()))
        return
    if action == "mode_cancel":
        callback_answer(callback_id, "Настройки закрыты")
        tg("sendMessage", chat_id=callback_chat.get("id"),
           text="❌ Настройки закрыты. Режим работы не изменён.",
           reply_markup=json.dumps(admin_menu()))
        return
    if action == "search_now":
        callback_answer(callback_id, "Запускаю поиск новостей")
        threading.Thread(target=manual_search_worker, args=(callback_chat.get("id"), user_id), name="timnews-manual-search", daemon=True).start()
        return
    if action == "noop":
        callback_answer(callback_id, "Действие отменено")
        return
    if action in ("scancel", "spublish", "schange"):
        process_scheduled_callback(action, draft_id, callback_id, callback_chat.get("id"), state, user_id)
        return
    if action == "plan":
        drafts = load_json(DRAFTS_FILE, [])
        if not any(item.get("id") == draft_id for item in drafts):
            callback_answer(callback_id, "Черновик не найден")
            tg("sendMessage", chat_id=callback_chat.get("id"), text="Этот черновик уже не найден. Обнови раздел «Черновики».")
            return
        callback_answer(callback_id, "Выбери время")
        tg("sendMessage", chat_id=callback_chat.get("id"), text="Когда опубликовать новость?",
           reply_markup=json.dumps(schedule_keyboard(draft_id)))
        return
    if action == "custom":
        state["sessions"][user_id] = {"mode": "schedule_custom", "draft_id": draft_id}
        callback_answer(callback_id, "Жду дату и время")
        tg("sendMessage", chat_id=callback_chat.get("id"),
           text="Пришли дату и время по немецкому времени в формате ДД.ММ.ГГГГ ЧЧ:ММ. Например: 31.12.2026 18:30")
        return
    if action == "delay":
        parts = callback.get("data", "").split(":")
        preset = next((entry for entry in SCHEDULE_PRESETS if len(parts) == 3 and entry[2] == parts[1]), None)
        draft_id = parts[2] if len(parts) == 3 else ""
        if not preset or not schedule_draft(draft_id, time.time() + preset[1], callback_chat.get("id"), state):
            callback_answer(callback_id, "Не удалось запланировать")
            tg("sendMessage", chat_id=callback_chat.get("id"), text="Не удалось запланировать публикацию. Проверь, что черновик ещё существует.")
            return
        callback_answer(callback_id, "Запланировано")
        return

    drafts = load_json(DRAFTS_FILE, [])
    draft_index = next((i for i, item in enumerate(drafts) if item.get("id") == draft_id), None)
    if draft_index is None:
        callback_answer(callback_id, "Черновик не найден")
        tg("sendMessage", chat_id=callback_chat.get("id"), text="Этот черновик уже не найден. Обнови раздел «Черновики».")
        return
    draft = drafts[draft_index]

    if action in ("top", "up", "down"):
        moved = False
        if action == "top":
            if draft_index > 0:
                drafts.insert(0, drafts.pop(draft_index))
                moved = True
            else:
                callback_answer(callback_id, "Новость уже в начале списка")
        elif action == "up":
            if draft_index > 0:
                drafts[draft_index - 1], drafts[draft_index] = drafts[draft_index], drafts[draft_index - 1]
                moved = True
            else:
                callback_answer(callback_id, "Новость уже первая")
        elif action == "down":
            if draft_index < len(drafts) - 1:
                drafts[draft_index + 1], drafts[draft_index] = drafts[draft_index], drafts[draft_index + 1]
                moved = True
            else:
                callback_answer(callback_id, "Новость уже последняя")
        if moved:
            save_json(DRAFTS_FILE, drafts)
            callback_answer(callback_id, "Порядок очереди обновлён")
            refresh_drafts_dashboard(state, callback_chat.get("id"))
        return

    if action in ("rw", "ed"):
        state["sessions"][user_id] = {"mode": "rewrite", "draft_id": draft_id}
        callback_answer(callback_id, "Жду пожелание")
        tg("sendMessage", chat_id=callback_chat.get("id"),
           text="Как перефразировать новость? Например: «сделай короче», «добавь интригу», «больше эмодзи».")
        return

    if action == "ok":
        if publish(draft, draft):
            mark_preview(draft, "✅ Опубликовано")
            state_data = load_state()
            if draft.get("link"):
                state_data["links"].append(draft["link"])
            if draft.get("title"):
                state_data["titles"].append(norm(draft["title"]))
            state_data["headlines"].append(draft.get("headline", ""))
            state_data.setdefault("story_texts", []).append({
                "title": draft.get("title", ""),
                "headline": draft.get("headline", ""),
                "story_text": draft.get("story_text") or draft.get("body", ""),
            })
            save_state(state_data)
            save_json(DRAFTS_FILE, [item for item in drafts if item.get("id") != draft_id])
            callback_answer(callback_id, "Опубликовано!")
            refresh_drafts_dashboard(state, callback_chat.get("id"))
        else:
            callback_answer(callback_id, "Ошибка публикации")
            tg("sendMessage", chat_id=callback_chat.get("id"), text="Не удалось опубликовать новость. Черновик сохранён, попробуй ещё раз позже.")
    elif action == "no":
        mark_preview(draft, "🗑 Удалено")
        # История state остаётся: удалённая новость не будет предложена повторно.
        save_json(DRAFTS_FILE, [item for item in drafts if item.get("id") != draft_id])
        callback_answer(callback_id, "Удалено")
        refresh_drafts_dashboard(state, callback_chat.get("id"))
    else:
        callback_answer(callback_id, "Неизвестная команда")
        tg("sendMessage", chat_id=callback_chat.get("id"), text="Неизвестное действие. Открой раздел «Черновики» заново.")


def process_admin_callback(callback, state):
    """Быстро подтверждает нажатие; публикацию выполняет в отдельном потоке."""
    callback_id = callback.get("id")
    action = (callback.get("data") or "").partition(":")[0]
    if action in ("ok", "spublish"):
        callback_answer(callback_id, "Публикую новость…")
        threading.Thread(
            target=publish_callback_worker, args=(callback, dict(state)),
            name="timnews-admin-publish", daemon=True,
        ).start()
        return
    try:
        _process_admin_callback(callback, state)
    except Exception as error:
        print("Admin button error:", error)
        callback_answer(callback_id, "Не удалось выполнить действие. Попробуй ещё раз.")
        chat_id = ((callback.get("message") or {}).get("chat") or {}).get("id")
        if chat_id:
            tg("sendMessage", chat_id=chat_id,
               text="Не удалось выполнить действие. Попробуй ещё раз.")

def scheduled_news_loop():
    """Проверяет сохранённое расписание; рестарт не сбрасывает очередь и время."""
    while True:
        try:
            # queue_main performs network requests and Gemini calls; never hold
            # DATA_LOCK here, or the admin polling loop cannot process buttons.
            state_data = load_state()
            bot_state = bot_state_load()
            queue_main(state_data, bot_state)
            bot_state_save(bot_state)
        except BaseException as error:
            print("News cycle error:", error)
        time.sleep(30)


def service_main():
    if not OWNER_IDS:
        raise RuntimeError("Не задан OWNER_IDS")
    worker = threading.Thread(target=scheduled_news_loop, name="timnews-news-loop", daemon=True)
    worker.start()
    state = bot_state_load()
    try:
        tg("deleteWebhook", drop_pending_updates="false")
    except Exception as error:
        print("Webhook cleanup warning:", error)
    print("TIMNEWS admin service started")
    while True:
        try:
            response = requests.get(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates",
                params={"offset": state["offset"], "timeout": 25,
                        "allowed_updates": json.dumps(["message", "callback_query"])},
                timeout=35,
            )
            response.raise_for_status()
            payload = response.json()
            if not payload.get("ok"):
                raise RuntimeError("Telegram getUpdates error")
            for update in payload.get("result", []):
                try:
                    # Не держим DATA_LOCK во время обработки сообщения:
                    # предложение/перефразирование может ждать Gemini до 90 секунд.
                    state = bot_state_load()
                    state["offset"] = update["update_id"] + 1
                    if "message" in update:
                        process_admin_message(update["message"], state)
                    elif "callback_query" in update:
                        process_admin_callback(update["callback_query"], state)
                    bot_state_save(state)
                except Exception as error:
                    print("Update handling error:", error)
                    state = bot_state_load()
                    state["offset"] = update["update_id"] + 1
                    bot_state_save(state)
        except KeyboardInterrupt:
            break
        except Exception as error:
            print("Telegram service error:", error)
            time.sleep(5)


# ========================= ЗАПУСК =========================
def main():
    if "--service" in sys.argv:
        service_main()
        return
    state = load_state()
    bot_state = bot_state_load()
    queue_main(state, bot_state)
    bot_state_save(bot_state)


if __name__ == "__main__":
    main()