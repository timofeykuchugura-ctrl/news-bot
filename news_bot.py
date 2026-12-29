import calendar
import difflib
import html
import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import feedparser
import requests

# ========================= НАСТРОЙКИ =========================
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
OWNER_IDS = {v.strip() for v in os.environ.get("OWNER_IDS", os.environ.get("OWNER_ID", "")).split(",") if v.strip()}
OWNER_ID = next(iter(OWNER_IDS), "")

# Модель можно поменять через GitHub Variables: GEMINI_MODEL.
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
FALLBACK_MODELS = [
    model.strip()
    for model in os.environ.get(
        "GEMINI_FALLBACK_MODELS",
        "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-2.5-flash-lite,gemini-2.5-flash",
    ).split(",")
    if model.strip()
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
DATA_LOCK = threading.RLock()
MANUAL_SEARCH_LOCK = threading.Lock()
AUTO_INTERVAL_SECONDS = 60 * 60
MAX_AGE_HOURS = 72
POSTS_PER_BATCH = 3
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
6) значимые изменения модерации, банов и разбанов, безопасность игроков;
7) новости популярных Roblox-блогеров, если событие действительно интересное.

СУДЫ, иски, финансовые отчёты и корпоративные споры НЕ являются обычным приоритетом.
Выбирай их только при крупном событии, которое напрямую влияет на игроков.
Слухи и утечки можно выбирать, только если они интересны игрокам и в публикации
обязательно ясно обозначено, что это слух, утечка или неподтверждённая информация.

НЕ ПОДХОДЯТ: гайды, туториалы, tier-листы, списки кодов, реклама, мерч, розыгрыши,
конкурсы, подарочные карты, инструменты для разработчиков и новости игр не из Roblox.
Предпочитай конкретные события, цифры и факты, а не общие рассуждения."""


# ========================= СОСТОЯНИЕ =========================
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=1)


def load_state():
    state = load_json(STATE_FILE, {})
    if not isinstance(state, dict):
        state = {}
    state.setdefault("links", [])
    state.setdefault("titles", [])
    state.setdefault("headlines", [])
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
    state["headlines"] = state["headlines"][-40:]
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
    if len(common) < 3:
        return False

    overlap = len(common) / min(len(first_set), len(second_set))
    jaccard = len(common) / len(first_set | second_set)
    sequence = difflib.SequenceMatcher(
        None, " ".join(first_tokens), " ".join(second_tokens)
    ).ratio()

    return sequence >= 0.82 or (overlap >= 0.78 and len(common) >= 4) or (jaccard >= 0.56 and len(common) >= 4)


def is_duplicate_story(title, known_titles):
    return any(similar_story_title(title, known) for known in known_titles)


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
    """Официальная иконка игры с Roblox (если известен её universeId)."""
    universe = UNIVERSE_IDS.get(game or "")
    if not universe:
        return None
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
        return url if url and url.startswith("http") else None
    except (requests.RequestException, ValueError, KeyError, IndexError, AttributeError):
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


def is_unwanted(title):
    """Гайды, списки кодов, мерч, конкурсы и мероприятия вне игр."""
    if GUIDE_RE.search(title) or OFFGAME_RE.search(title):
        return True
    if HOW_TO_RE.search(title) and not FREE_RE.search(title):
        return True
    return False


def has_real_news(title, summary):
    """Нужно реальное событие: обновление, бесплатная вещь или ивент, а не реклама."""
    text = f"{title} {summary}"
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
        queries.append(f'Roblox "{name}" update OR event OR free')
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
                summary = title  # у Google News есть только заголовок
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
            if is_unwanted(title):
                stat["гайд/мерч"] += 1
                print(f"[skip] Гайд, коды, мерч или конкурс: {title}")
                continue
            if not platform_story and not has_real_news(title, summary):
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

Выбери от 1 до {count} новостей. В первую очередь ищи топы посещаемости/онлайна,
интересные обновления популярных плейсов, события и новые функции для игроков.
Суды и юридические споры выбирай только если они напрямую и существенно влияют на игроков.
Обычно выбирай ОДНУ самую интересную новость. Две или три — только при крупных событиях.
Если несколько сайтов пишут об одном событии, выбери только один материал.
Не выбирай повторы уже опубликованных новостей. Сравнивай именно события, а не формулировки: если изменились заголовок, источник или слова, но речь о том же событии, НЕ выбирай материал повторно.

{PROMPT_CATEGORIES}
Расположи выбранные новости по важности.

Заголовки:
{listing}

Ответь только JSON такого вида: {{"indices": [0, 2]}}.
Укажи номера выбранных новостей. Не добавляй пояснения."""

    data = gemini_json(prompt)
    selected = []
    for index in data.get("indices", []):
        try:
            index = int(index)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(items) and items[index] not in selected:
            selected.append(items[index])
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
Текст новости — 1–3 коротких предложения, максимум 450 символов.
Названия игр, героев и функций оставляй как в оригинале. Используй только подтверждённые
факты из материала. Не придумывай цифры, статистику, даты, обещания разработчиков
или причины событий. Если информация не подтверждена, прямо назови её слухом/утечкой.
Не делай юридические новости основой канала. Не добавляй ссылки, СМИ и источники в текст.

В КОНЦЕ КАЖДОЙ НОВОСТИ добавь короткий вопрос к подписчикам и три варианта ответа.
Формулировки вопроса и ответов каждый раз подбирай заново под конкретную новость,
не копируй один шаблон дословно. Используй в ответах ровно эти эмодзи:
😊 — положительная реакция/согласие;
😔 — отрицательная реакция/несогласие, но без грубости и дизлайка;
😴 — нейтрально/неинтересно/не знаю.
Не используй 👍, 👎 или другие эмодзи вместо этих трёх.
Формат body:
[короткий текст новости]

❓ [естественный вопрос по теме]

😊 [вариант положительного ответа]
😔 [вариант отрицательного ответа]
😴 [нейтральный вариант]

Новости:
{chr(10).join(blocks)}

Ответь только JSON: {{"posts": [{{"headline": "заголовок до 90 символов", "body": "текст новости"}}]}}.
Верни ровно {len(items)} элементов в том же порядке."""

    posts = gemini_json(prompt).get("posts", [])
    if len(posts) != len(items):
        raise ValueError("Количество переписанных новостей не совпало с количеством выбранных")
    return posts


def rewrite_one(item):
    prompt = f"""Перепиши новость для русскоязычного Telegram-канала TIMNEWS про Roblox.
Пиши коротко, живо и понятно игрокам. Заголовок интересный, но без кликбейта.
Текст — 1–3 коротких предложения, максимум 450 символов.
Используй только факты из материала: не придумывай статистику, даты, обещания или детали.
Неподтверждённое обязательно обозначай как слух/утечку. Не делай суды основной темой.
В конце обязательно добавь вопрос по конкретной новости и три разные по смыслу реакции.
Формулировки каждый раз меняй под содержание новости.
Эмодзи ответов строго: 😊 положительная реакция, 😔 отрицательная без грубости,
😴 нейтральная/не знаю. Не используй 👍 или 👎.
Формат body:
[1–3 предложения новости]

❓ [вопрос по теме]
😊 [положительный ответ]
😔 [отрицательный ответ]
😴 [нейтральный ответ]
Не добавляй ссылки, названия СМИ или упоминания источника.

Игра: {item.get('game') or item.get('tag') or 'Roblox (платформа)'}
Заголовок: {item['title']}
Текст: {item['summary']}

Ответь только JSON: {{"headline": "короткий заголовок до 90 символов", "body": "текст новости"}}."""
    return gemini_json(prompt)


# ========================= TELEGRAM =========================
def tg(method, **kwargs):
    response = requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}",
        data=kwargs,
        timeout=60,
    )
    if not response.ok:
        print(f"Telegram error ({method}): {response.text}")
    return response


def render_text(post):
    headline = html.escape(str(post["headline"]).strip())
    body = html.escape(str(post["body"]).strip())
    footer = (
        f'<a href="{html.escape(FOOTER_URL, quote=True)}">'
        f"{html.escape(FOOTER_TEXT)}</a>"
    )
    text = f"<b>{headline}</b>"
    if body:
        text += f"\n\n{body}"
    return text + f"\n\n{footer}"


def send_post(chat_id, item, post, keyboard=None):
    """Отправляет пост в чат. Возвращает (успех, id сообщения, было ли фото)."""
    text = render_text(post)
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
        if item.get("source") != "Google News" and len(item.get("summary", "")) < 400:
            extra = article_text(item["link"])
            if extra:
                item["summary"] = (item.get("summary", "") + " " + extra)[:2500]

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


def auto_main(state):
    if state["queue"] and time.time() - state["built_at"] > QUEUE_MAX_AGE_MIN * 60:
        print("Очередь устарела, собираю заново")
        state["queue"] = []

    if not state["queue"]:
        try:
            if not build_queue(state):
                print("Публиковать нечего")
                return
        except Exception as error:
            print(f"Ошибка подготовки новостей: {error}")
            sys.exit(1)

    first = True
    while state["queue"]:
        if not first:
            time.sleep(30)  # пауза между постами одной подборки
        first = False

        item = state["queue"][0]
        post = {"headline": item["headline"], "body": item["body"]}

        if not publish(item, post):
            sys.exit("Не удалось опубликовать новость в Telegram")

        state["queue"].pop(0)
        state["links"].append(item["link"])
        state["titles"].append(norm(item["title"]))
        state["headlines"].append(post["headline"].strip())
        save_state(state)
        print("Опубликовано:", post["headline"])

    print("Готово")


# ========================= РЕЖИМ «ПРОВЕРКА»: сначала черновики вам =========================
def draft_keyboard(draft_id):
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Опубликовать", "callback_data": f"ok:{draft_id}"},
                {"text": "❌ Удалить", "callback_data": f"no:{draft_id}"},
            ],
            [{"text": "✏️ Изменить", "callback_data": f"ed:{draft_id}"}],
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


def review_main(state, settings):
    drafts = load_json(DRAFTS_FILE, [])
    timeout = int(settings.get("timeout_min") or 0)

    # Авто-публикация черновиков, которые вы не успели проверить.
    if timeout > 0 and drafts:
        keep = []
        for draft in drafts:
            if time.time() - draft.get("created", 0) > timeout * 60 and publish(draft, draft):
                print("Опубликовано автоматически:", draft["headline"])
                mark_preview(draft, "✅ Опубликовано автоматически")
            else:
                keep.append(draft)
        drafts = keep
        save_json(DRAFTS_FILE, drafts)

    if drafts:
        print("Жду вашего решения по черновикам:", len(drafts))
        return

    if not OWNER_ID:
        sys.exit("Режим проверки включён, но не задан секрет OWNER_ID")

    entries = make_entries(state)
    if not entries:
        return
    tg(
        "sendMessage",
        chat_id=OWNER_ID,
        text=f"🆕 Новые черновики: {len(entries)}. Проверьте и нажмите кнопку под каждым.",
    )
    for index, entry in enumerate(entries):
        draft = {
            "id": f"d{int(time.time())}_{index}",
            "headline": entry["headline"],
            "body": entry["body"],
            "image": resolve_image(entry),
            "game": entry.get("game", ""),
            "link": entry["link"],
            "source": entry["source"],
            "title": entry["title"],
            "created": time.time(),
        }
        ok, message_id, has_photo = send_post(OWNER_ID, draft, draft, draft_keyboard(draft["id"]))
        draft["preview"] = (
            {"chat": OWNER_ID, "msg_id": message_id, "photo": has_photo} if ok else None
        )
        drafts.append(draft)
        state["links"].append(draft["link"])
        state["titles"].append(norm(draft["title"]))
        state["headlines"].append(draft["headline"].strip())
    save_state(state)
    save_json(DRAFTS_FILE, drafts)
    print("Черновиков отправлено вам:", len(drafts))


# ========================= TELEGRAM ADMIN SERVICE =========================
BOT_STATE_FILE = data_path("bot_state.json")


def is_owner(user_id):
    return str(user_id) in OWNER_IDS


def admin_menu():
    return {"keyboard": [
        [{"text": "📰 Новости"}, {"text": "➕ Предложить новость"}],
        [{"text": "⚙️ Настройки"}, {"text": "🗂 Черновики"}],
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
    return data


def bot_state_save(data):
    save_json(BOT_STATE_FILE, data)


def send_admin_menu(chat_id, text="Пульт TIMNEWS готов."):
    tg("sendMessage", chat_id=chat_id, text=text, reply_markup=json.dumps(admin_menu()))


def callback_answer(callback_id, text):
    tg("answerCallbackQuery", callback_query_id=callback_id, text=text)


def send_draft_preview(chat_id, draft):
    ok, msg_id, photo = send_post(chat_id, draft, draft, draft_keyboard(draft["id"]))
    if ok:
        draft["preview"] = {"chat": chat_id, "msg_id": msg_id, "photo": photo}
    return ok


def make_proposal_draft(chat_id, user_id, session):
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
    if send_draft_preview(chat_id, draft):
        drafts = load_json(DRAFTS_FILE, [])
        drafts.append(draft)
        save_json(DRAFTS_FILE, drafts)
        tg("sendMessage", chat_id=chat_id, text="Черновик готов. Проверь его и нажми кнопку под постом.")


def manual_search_worker(chat_id, user_id):
    """Ищет новости вручную и отправляет их администратору только как черновики."""
    if not MANUAL_SEARCH_LOCK.acquire(blocking=False):
        tg("sendMessage", chat_id=chat_id, text="Поиск уже выполняется. Дождись его завершения.")
        return

    try:
        tg("sendMessage", chat_id=chat_id, text="🔎 Ищу свежие новости Roblox. Это может занять несколько минут.")
        with DATA_LOCK:
            state_data = load_state()
            entries = make_entries(state_data)
            if not entries:
                tg("sendMessage", chat_id=chat_id, text="Подходящих новых новостей не найдено.")
                return

            drafts = load_json(DRAFTS_FILE, [])
            created = 0
            for index, entry in enumerate(entries):
                draft = {
                    "id": "m" + uuid.uuid4().hex[:10],
                    "headline": entry["headline"],
                    "body": entry["body"],
                    "image": resolve_image(entry),
                    "game": entry.get("game", ""),
                    "link": entry.get("link", ""),
                    "source": entry.get("source", ""),
                    "title": entry.get("title", ""),
                    "created": time.time(),
                    "submitted_by": str(user_id),
                }
                if send_draft_preview(chat_id, draft):
                    drafts.append(draft)
                    if draft.get("link"):
                        state_data["links"].append(draft["link"])
                    if draft.get("title"):
                        state_data["titles"].append(norm(draft["title"]))
                    state_data["headlines"].append(draft["headline"])
                    created += 1

            save_state(state_data)
            save_json(DRAFTS_FILE, drafts)
            tg("sendMessage", chat_id=chat_id,
               text=f"Готово! Подготовлено черновиков: {created}. Публикация будет только после твоего подтверждения.")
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
    elif text in ("Отмена", "/cancel"):
        state["sessions"].pop(user_id, None)
        send_admin_menu(chat_id, "Действие отменено.")
    elif text in ("➕ Предложить новость", "/suggest"):
        state["sessions"][user_id] = {"mode": "proposal", "texts": [], "photo": None}
        tg("sendMessage", chat_id=chat_id,
           text="Пришли текст новости или ссылку с описанием. Можно добавить фото. Когда закончишь, нажми «Готово».",
           reply_markup=json.dumps(session_menu()))
    elif text == "📰 Новости":
        tg("sendMessage", chat_id=chat_id, text="Раздел новостей TIMNEWS. Можно запустить поиск вручную.", reply_markup=json.dumps({"inline_keyboard": [[{"text": "🔄 Найти новости сейчас", "callback_data": "search_now"}]]}))
    elif text == "⚙️ Настройки":
        settings = load_json(SETTINGS_FILE, {})
        mode = "проверка перед публикацией" if settings.get("mode") == "review" else "автоматическая публикация"
        send_admin_menu(chat_id, "Текущий режим: " + mode + ".")
    elif text == "🗂 Черновики":
        drafts = load_json(DRAFTS_FILE, [])
        tg("sendMessage", chat_id=chat_id, text=f"Черновиков: {len(drafts)}")
        for draft in drafts[-10:]:
            send_draft_preview(chat_id, draft)
        save_json(DRAFTS_FILE, drafts)
    elif session.get("mode") == "edit":
        lines = text.splitlines()
        headline = lines[0].strip() if lines else ""
        body = "\n".join(lines[1:]).strip()
        if not headline or not body:
            tg("sendMessage", chat_id=chat_id, text="Отправь минимум две части: первая строка — заголовок, ниже — текст. Для отмены нажми «Отмена».")
            return
        drafts = load_json(DRAFTS_FILE, [])
        found = False
        for draft in drafts:
            if draft.get("id") != session.get("draft_id"):
                continue
            draft["headline"] = headline[:90]
            draft["body"] = body[:600]
            preview = draft.get("preview") or {}
            if preview.get("msg_id"):
                field = "caption" if preview.get("photo") else "text"
                method = "editMessageCaption" if preview.get("photo") else "editMessageText"
                result = tg(
                    method,
                    chat_id=preview.get("chat", chat_id),
                    message_id=preview["msg_id"],
                    **{field: render_text(draft)},
                    parse_mode="HTML",
                    reply_markup=json.dumps(draft_keyboard(draft["id"])),
                )
                if not result.ok:
                    tg("sendMessage", chat_id=chat_id, text="Не удалось обновить предпросмотр. Черновик не изменён.")
                    return
            else:
                if not send_draft_preview(chat_id, draft):
                    tg("sendMessage", chat_id=chat_id, text="Не удалось обновить предпросмотр. Черновик не изменён.")
                    return
            found = True
            break
        if found:
            save_json(DRAFTS_FILE, drafts)
            state["sessions"].pop(user_id, None)
            tg("sendMessage", chat_id=chat_id, text="Черновик обновлён. Проверь заголовок и текст, затем нажми «Опубликовать».")
        else:
            state["sessions"].pop(user_id, None)
            tg("sendMessage", chat_id=chat_id, text="Черновик не найден. Открой «Черновики» и попробуй снова.")
    elif session.get("mode") == "proposal":
        if text.lower() in ("готово", "✅ готово", "/done"):
            state["sessions"].pop(user_id, None)
            make_proposal_draft(chat_id, user_id, session)
            send_admin_menu(chat_id, "Панель управления.")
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


def process_admin_callback(callback, state):
    user_id = str(callback.get("from", {}).get("id", ""))
    callback_id = callback.get("id")
    callback_chat = (callback.get("message") or {}).get("chat") or {}
    if not is_owner(user_id) or callback_chat.get("type") != "private":
        callback_answer(callback_id, "Нет доступа")
        return
    action, _, draft_id = callback.get("data", "").partition(":")
    if action == "search_now":
        callback_answer(callback_id, "Запускаю поиск новостей")
        threading.Thread(target=manual_search_worker, args=(callback_chat.get("id"), user_id), name="timnews-manual-search", daemon=True).start()
        return
    if action == "noop":
        callback_answer(callback_id, "Уже обработано")
        return
    drafts = load_json(DRAFTS_FILE, [])
    draft = next((d for d in drafts if d.get("id") == draft_id), None)
    if not draft:
        callback_answer(callback_id, "Черновик не найден")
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
            save_state(state_data)
            save_json(DRAFTS_FILE, [d for d in drafts if d.get("id") != draft_id])
            callback_answer(callback_id, "Опубликовано!")
        else:
            callback_answer(callback_id, "Ошибка публикации")
    elif action == "no":
        mark_preview(draft, "🗑 Удалено")
        save_json(DRAFTS_FILE, [d for d in drafts if d.get("id") != draft_id])
        callback_answer(callback_id, "Удалено")
    elif action == "ed":
        state["sessions"][user_id] = {"mode": "edit", "draft_id": draft_id}
        callback_answer(callback_id, "Жду новый текст")
        tg("sendMessage", chat_id=callback["message"]["chat"]["id"],
           text="Пришли новый пост: первая строка — заголовок, ниже — текст. Для отмены нажми «Отмена».",
           reply_markup=json.dumps({"keyboard": [[{"text": "Отмена"}]], "resize_keyboard": True}))
    else:
        callback_answer(callback_id, "Неизвестная команда")


def scheduled_news_loop():
    """Запускает автоматический поиск на том же хранилище, что и Telegram-пульт."""
    while True:
        try:
            with DATA_LOCK:
                state_data = load_state()
                settings = load_json(SETTINGS_FILE, {})
                if settings.get("mode") == "review":
                    review_main(state_data, settings)
                else:
                    auto_main(state_data)
        except BaseException as error:
            # Ошибка одного цикла не должна останавливать Telegram-пульт.
            print("News cycle error:", error)
        time.sleep(AUTO_INTERVAL_SECONDS)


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
                state["offset"] = update["update_id"] + 1
                try:
                    with DATA_LOCK:
                        if "message" in update:
                            process_admin_message(update["message"], state)
                        elif "callback_query" in update:
                            process_admin_callback(update["callback_query"], state)
                        bot_state_save(state)
                except Exception as error:
                    print("Update handling error:", error)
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
    settings = load_json(SETTINGS_FILE, {})
    if settings.get("mode") == "review":
        review_main(state, settings)
    else:
        auto_main(state)


if __name__ == "__main__":
    main()