import asyncio
import html
import json
import os
import re
import time
import traceback
from datetime import datetime
from typing import Any
from urllib.parse import quote

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder


# ============================================================
# 1. SOZLAMALAR
# ============================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "8737335182:AAHV8jqQnZUO-KjdHzP5gF3i1sAf3PtnqY4").strip()

# Birinchi admin paroli
DEFAULT_ADMIN_PASSWORD = "454545"

# Ma'lumotlar bot.py joylashgan papkada saqlanadi.
DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "anime_data.json")


# ============================================================
# 2. BOT VA DISPATCHER
# ============================================================

# Ixtiyoriy: Telegram bloklangan tarmoqda proxy orqali ulanish.
# Masalan: PROXY_URL=http://127.0.0.1:8080  yoki  socks5://127.0.0.1:1080
PROXY_URL = os.getenv("PROXY_URL", "").strip()


def make_session() -> AiohttpSession:
    kwargs: dict[str, Any] = {"timeout": 60}
    if PROXY_URL:
        kwargs["proxy"] = PROXY_URL
    return AiohttpSession(**kwargs)


bot = (
    Bot(
        token=BOT_TOKEN,
        session=make_session(),
        # protect_content=True: botdagi xabar/video/rasmlarni ulashib (forward), saqlab bo'lmaydi
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, protect_content=True),
    )
    if BOT_TOKEN
    else None
)

dp = Dispatcher()


# ============================================================
# 3. MA'LUMOTLAR
# ============================================================

ANIME_DATABASE: dict[str, dict[str, Any]] = {}
ADMIN_PASSWORD = DEFAULT_ADMIN_PASSWORD

# Parolni to'g'ri kiritgan foydalanuvchilar
ADMIN_USERS: set[int] = set()

# Postlar yuboriladigan kanal (@username yoki -100... ID)
POST_CHANNEL: str = ""
POST_CHANNEL_LINK: str = ""  # kanalga olib boradigan havola (https://t.me/...)

# Premium sozlamalari: tariflar (1-3 ta), chegirma (%), admin linki
PREMIUM: dict[str, Any] = {"plans": [], "discount": 0, "admin_link": ""}

# "Admin bilan bog'lanish" bosilganda admin chatida avtomatik yoziladigan xabar
CONTACT_PREFILL = "Salom! Menga premium kerak."

# Premium olgan foydalanuvchilar: {user_id: tugash vaqti (unix), 0 = muddatsiz}
PREMIUM_USERS: dict[str, int] = {}

# Bot username (deep link uchun), birinchi so'rovda olinadi
_BOT_USERNAME: str = ""


def load_data() -> None:
    """Saqlangan anime va admin parolini yuklaydi."""
    global ANIME_DATABASE, ADMIN_PASSWORD, POST_CHANNEL, PREMIUM_USERS, POST_CHANNEL_LINK

    if not os.path.exists(DATA_FILE):
        ANIME_DATABASE = {}
        ADMIN_PASSWORD = DEFAULT_ADMIN_PASSWORD
        return

    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        ADMIN_PASSWORD = str(
            data.get("admin_password", DEFAULT_ADMIN_PASSWORD)
        )
        ANIME_DATABASE = data.get("anime", {})
        POST_CHANNEL = str(data.get("post_channel", "") or "")
        POST_CHANNEL_LINK = str(data.get("post_channel_link", "") or "")

        premium = data.get("premium")
        if isinstance(premium, dict):
            plans = []
            for plan in premium.get("plans", [])[:3]:
                try:
                    plans.append(
                        {"title": str(plan["title"])[:30], "price": int(plan["price"])}
                    )
                except (KeyError, ValueError, TypeError):
                    continue
            try:
                discount = max(0, min(99, int(premium.get("discount", 0))))
            except (ValueError, TypeError):
                discount = 0
            PREMIUM.update(
                {
                    "plans": plans,
                    "discount": discount,
                    "admin_link": str(premium.get("admin_link", "") or ""),
                }
            )

        users = data.get("premium_users")
        PREMIUM_USERS = {}
        if isinstance(users, dict):
            for uid, exp in users.items():
                try:
                    PREMIUM_USERS[str(int(uid))] = int(exp)
                except (ValueError, TypeError):
                    continue

        if not isinstance(ANIME_DATABASE, dict):
            ANIME_DATABASE = {}

        for _key, _anime in ANIME_DATABASE.items():
            if _key != "__subscription_channels__" and isinstance(_anime, dict):
                get_seasons(_anime)

    except (json.JSONDecodeError, OSError, TypeError):
        ANIME_DATABASE = {}
        ADMIN_PASSWORD = DEFAULT_ADMIN_PASSWORD


def save_data() -> None:
    """Anime ma'lumotlarini bot.py turgan papkaga saqlaydi."""
    data = {
        "admin_password": ADMIN_PASSWORD,
        "anime": ANIME_DATABASE,
        "post_channel": POST_CHANNEL,
        "post_channel_link": POST_CHANNEL_LINK,
        "premium": PREMIUM,
        "premium_users": PREMIUM_USERS,
    }

    temp_file = DATA_FILE + ".tmp"

    try:
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        os.replace(temp_file, DATA_FILE)

    except OSError as e:
        print(f"Ma'lumotlarni saqlashda xato: {e}")


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_USERS


def is_premium_user(user_id: int) -> bool:
    """Admin yoki muddati tugamagan premium foydalanuvchi."""
    if is_admin(user_id):
        return True
    exp = PREMIUM_USERS.get(str(user_id))
    if exp is None:
        return False
    return exp == 0 or exp > time.time()


def premium_until_text(user_id: int) -> str:
    exp = PREMIUM_USERS.get(str(user_id), 0)
    return "muddatsiz" if exp == 0 else datetime.fromtimestamp(exp).strftime("%d.%m.%Y") + " gacha"


def is_premium_anime(anime: Any) -> bool:
    return isinstance(anime, dict) and bool(anime.get("premium"))


def premium_locked_text(anime: dict[str, Any]) -> str:
    return (
        f"💎 <b>{html.escape(str(anime.get('name', 'Anime')))}</b> — premium anime.\n\n"
        "🔒 Siz premium sotib olmagansiz."
    )


def premium_locked_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💎 Premium sotib olish", callback_data="menu_premium")]
        ]
    )


async def deny_premium_callback(callback: CallbackQuery, anime: dict[str, Any]) -> None:
    await callback.answer("🔒 Siz premium sotib olmagansiz.", show_alert=True)
    await callback.message.answer(
        premium_locked_text(anime), reply_markup=premium_locked_keyboard()
    )


def get_anime(anime_id: str):
    return ANIME_DATABASE.get(str(anime_id))


# ---------- FASLLAR ----------
# Anime tuzilishi: {"name", "photo", "seasons": {"1": {"1": file_id, ...}, "2": {...}}}
# Eski ma'lumotlardagi "episodes" avtomatik 1-faslga ko'chiriladi.

def get_seasons(anime: dict[str, Any]) -> dict[str, dict[str, str]]:
    seasons = anime.get("seasons")
    if not isinstance(seasons, dict):
        seasons = {}
        anime["seasons"] = seasons

    legacy = anime.pop("episodes", None)
    if isinstance(legacy, dict) and legacy:
        first = seasons.setdefault("1", {})
        for key, value in legacy.items():
            first.setdefault(key, value)

    if not seasons:
        seasons["1"] = {}
    return seasons


def _num_key(value: Any) -> int:
    try:
        return int(value)
    except (ValueError, TypeError):
        return 999999


# Fasl kaliti: "1" = 1-fasl (1-bo'lim), "1.2" = 1-fasl 2-bo'lim, "2" = 2-fasl ...
def parse_key(key: Any) -> tuple[int, int]:
    season_text, _, part_text = str(key).partition(".")
    try:
        season = int(season_text)
    except ValueError:
        return (999999, 1)
    try:
        part = int(part_text) if part_text else 1
    except ValueError:
        part = 1
    return (season, max(part, 1))


def make_key(season: int, part: int = 1) -> str:
    return str(season) if part <= 1 else f"{season}.{part}"


def season_numbers(anime: dict[str, Any]) -> list[int]:
    return sorted({parse_key(k)[0] for k in get_seasons(anime)})


def sorted_seasons(anime: dict[str, Any]) -> list[tuple[str, dict[str, str]]]:
    return sorted(get_seasons(anime).items(), key=lambda item: parse_key(item[0]))


def season_label(anime: dict[str, Any], key: Any) -> str:
    """'1-fasl' yoki (fasl ichida bir nechta bo'lim bo'lsa) '1-fasl 2-bo‘lim'."""
    season, part = parse_key(key)
    keys = set(get_seasons(anime)) | {str(key)}
    same_season = [k for k in keys if parse_key(k)[0] == season]
    if len(same_season) > 1:
        return f"{season}-fasl {part}-bo‘lim"
    return f"{season}-fasl"


def episode_count(anime: dict[str, Any]) -> int:
    return sum(len(eps) for eps in get_seasons(anime).values())


def all_episode_ids(anime: dict[str, Any]) -> list[str]:
    return [
        f"{season}:{ep}"
        for season, eps in get_seasons(anime).items()
        for ep in eps
    ]


SUBSCRIPTION_KEY = "__subscription_channels__"


def is_subscription_channel_key(key: str) -> bool:
    return str(key) == SUBSCRIPTION_KEY


def get_channels() -> list[dict[str, Any]]:
    channels = ANIME_DATABASE.get(SUBSCRIPTION_KEY, [])
    return channels if isinstance(channels, list) else []


def save_channels(channels: list[dict[str, Any]]) -> None:
    ANIME_DATABASE[SUBSCRIPTION_KEY] = channels
    save_data()


def normalize_channel_input(value: str) -> str:
    value = value.strip()
    if value.startswith("https://t.me/"):
        tail = value[len("https://t.me/"):].strip("/")
        if tail.startswith("+") or tail.startswith("joinchat/"):
            return value
        return "@" + tail.split("/")[0].lstrip("@")
    if value.startswith("t.me/"):
        tail = value[len("t.me/"):].strip("/")
        if tail.startswith("+") or tail.startswith("joinchat/"):
            return "https://" + value
        return "@" + tail.split("/")[0].lstrip("@")
    return value


def channel_join_link(channel: dict[str, Any]) -> str | None:
    if channel.get("invite_link"):
        return str(channel["invite_link"])
    username = channel.get("username")
    if username:
        return "https://t.me/" + str(username).lstrip("@")
    return None


def subscription_keyboard(payload: str = "") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for channel in get_channels():
        link = channel_join_link(channel)
        title = str(channel.get("title") or channel.get("username") or channel.get("chat_id"))
        if link:
            builder.row(InlineKeyboardButton(text=f"📢 {title[:35]}", url=link))
    builder.row(InlineKeyboardButton(
        text="✅ Obunani tekshirish",
        callback_data="check_subscription" + (f":{payload}" if payload else "")
    ))
    return builder.as_markup()


async def user_is_subscribed(user_id: int) -> tuple[bool, list[str]]:
    missing = []
    for channel in get_channels():
        chat_id = channel.get("chat_id")
        title = str(channel.get("title") or channel.get("username") or chat_id)
        try:
            member = await bot.get_chat_member(chat_id=int(chat_id), user_id=user_id)
            if member.status in {"left", "kicked"}:
                missing.append(title)
        except Exception as e:
            print(f"Subscription check error [{chat_id}]: {e}")
            missing.append(title)
    return not missing, missing


async def require_subscription(message: Message, payload: str = "") -> bool:
    if is_admin(message.from_user.id) or not get_channels():
        return True
    ok, missing = await user_is_subscribed(message.from_user.id)
    if ok:
        return True
    await message.answer(
        "🔒 <b>Botdan foydalanish uchun kanalga obuna bo‘ling.</b>\n\n"
        "📢 Quyidagi kanal(lar)ga obuna bo‘ling va "
        "<b>✅ Obunani tekshirish</b> tugmasini bosing.",
        reply_markup=subscription_keyboard(payload),
    )
    return False


async def require_subscription_callback(callback: CallbackQuery) -> bool:
    if is_admin(callback.from_user.id) or not get_channels():
        return True
    ok, _ = await user_is_subscribed(callback.from_user.id)
    if ok:
        return True
    await callback.answer("❌ Avval kanalga obuna bo‘ling.", show_alert=True)
    await callback.message.answer(
        "🔒 <b>Avval majburiy kanal(lar)ga obuna bo‘ling.</b>",
        reply_markup=subscription_keyboard(),
    )
    return False


# ============================================================
# 3.1 DEEP LINK: KANAL POSTIDAGI "YUKLAB OLISH" TUGMASI
# ============================================================

DEEPLINK_PREFIX = "anime_"
VALID_PAYLOAD_RE = re.compile(r"^[A-Za-z0-9_-]{1,50}$")


async def get_bot_username() -> str:
    global _BOT_USERNAME
    if not _BOT_USERNAME:
        me = await bot.get_me()
        _BOT_USERNAME = me.username or ""
    return _BOT_USERNAME


async def anime_deeplink(anime_id: str) -> str:
    username = await get_bot_username()
    return f"https://t.me/{username}?start={DEEPLINK_PREFIX}{anime_id}"


def esc(value: Any) -> str:
    return html.escape(str(value), quote=False)


def anime_meta_lines(anime: dict[str, Any]) -> str:
    """Davlat, til, yil, janr, ovoz bergan (kiritilgan bo'lsa) — bot sahifasi uchun."""
    fields = [
        ("🌍 Davlati", anime.get("country")),
        ("🇺🇿 Tili", anime.get("language")),
        ("📅 Yili", anime.get("year")),
        ("📚 Janri", anime.get("genre")),
        ("🎙 Ovoz bergan", anime.get("voice")),
    ]
    lines = ""
    for label, value in fields:
        value = str(value or "").strip()
        if value:
            lines += f"{label}: <b>{esc(value)}</b>\n"
    return lines


def anime_post_caption(anime: dict[str, Any]) -> str:
    """Kanal posti matni (Nomi / Qismi / Davlati / Tili / Yili / Janri / Qidirishlar soni)."""
    name = str(anime.get("name", "Nomsiz"))
    uploaded = episode_count(anime)
    try:
        total = int(anime.get("total_episodes") or 0)
    except (ValueError, TypeError):
        total = 0
    seasons = len(season_numbers(anime))

    lines = [f"▸ 🎬 <b>Nomi:</b> {esc(name)}", ""]
    lines.append(f"🎥 <b>Qismi:</b> {uploaded}/{total}" if total else f"🎥 <b>Qismi:</b> {uploaded}")
    if seasons > 1:
        lines.append(f"🗂 <b>Fasllar:</b> {seasons}")

    for icon, label, key in [
        ("🌍", "Davlati", "country"),
        ("🇺🇿", "Tili", "language"),
        ("📅", "Yili", "year"),
        ("📚", "Janri", "genre"),
        ("🎙", "Ovoz bergan", "voice"),
    ]:
        value = str(anime.get(key, "") or "").strip()
        if value:
            lines.append(f"{icon} <b>{label}:</b> {esc(value)}")

    lines.append("")
    lines.append(f"🔍 <b>Qidirishlar soni:</b> {int(anime.get('searches', 0) or 0)}")
    return "\n".join(lines)


async def build_channel_post(anime_id: str) -> tuple[str, InlineKeyboardMarkup]:
    anime = get_anime(anime_id) or {}
    link = await anime_deeplink(anime_id)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="• Yuklab Olish •", url=link)]
        ]
    )
    return anime_post_caption(anime), keyboard


async def send_channel_post(chat_id: Any, anime_id: str) -> None:
    anime = get_anime(anime_id) or {}
    caption, keyboard = await build_channel_post(anime_id)
    photo = anime.get("photo")
    if photo:
        sent = await bot.send_photo(
            chat_id=chat_id, photo=photo, caption=caption, reply_markup=keyboard,
            protect_content=False,  # kanal posti ulashilsin
        )
    else:
        sent = await bot.send_message(
            chat_id=chat_id, text=caption, reply_markup=keyboard,
            protect_content=False,
        )
    # "Yuklanganlar" ro'yxatida shu postga olib borish uchun
    if isinstance(anime, dict):
        anime["channel_post_id"] = sent.message_id
        save_data()


async def get_channel_link() -> str:
    """Admin qo'ygan kanalga havola (public: t.me/username, aks holda invite link)."""
    global POST_CHANNEL_LINK
    if POST_CHANNEL_LINK:
        return POST_CHANNEL_LINK
    if not POST_CHANNEL:
        return ""
    try:
        target: Any = int(POST_CHANNEL) if POST_CHANNEL.lstrip("-").isdigit() else POST_CHANNEL
        chat = await bot.get_chat(target)
        link = ""
        if getattr(chat, "username", None):
            link = f"https://t.me/{chat.username}"
        elif getattr(chat, "invite_link", None):
            link = chat.invite_link
        else:
            link = await bot.export_chat_invite_link(chat.id)
        POST_CHANNEL_LINK = link or ""
        save_data()
    except Exception as e:
        print(f"Kanal havolasini olishda xato: {e}")
    return POST_CHANNEL_LINK


def anime_channel_url(anime: dict[str, Any], base_link: str) -> str:
    """Anime posti bo'lsa o'sha postga, bo'lmasa kanalning o'ziga havola."""
    post_id = anime.get("channel_post_id")
    if post_id:
        if re.fullmatch(r"https://t\.me/[A-Za-z0-9_]{4,}", base_link or ""):
            return f"{base_link}/{post_id}"
        if POST_CHANNEL.startswith("-100"):
            return f"https://t.me/c/{POST_CHANNEL[4:]}/{post_id}"
    return base_link


def anime_view(anime_id: str, season: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    """Anime sahifasi: bir nechta fasl bo'lsa fasllar, aks holda qismlar."""
    anime = get_anime(anime_id) or {}
    name = str(anime.get("name", "Nomsiz"))
    seasons = sorted_seasons(anime)
    total = episode_count(anime)
    meta = anime_meta_lines(anime)

    if season is None and len(seasons) > 1:
        text = (
            f"🎬 <b>{name}</b>\n"
            f"🆔 ID: <code>{anime_id}</code>\n"
            f"{meta}"
            f"🗂 Fasllar: <b>{len(season_numbers(anime))}</b>  •  📺 Qismlar: <b>{total}</b>\n\n"
            "Faslni tanlang 👇"
        )
        builder = InlineKeyboardBuilder()
        for season_num, eps in seasons:
            builder.button(
                text=f"📂 {season_label(anime, season_num)}  •  {len(eps)} qism",
                callback_data=f"season:{anime_id}:{season_num}",
            )
        builder.adjust(1)
        builder.row(InlineKeyboardButton(text="⬅️ Orqaga", callback_data="back_main"))
        return text, builder.as_markup()

    if season is None:
        season = seasons[0][0] if seasons else "1"

    count = len(get_seasons(anime).get(str(season), {}))
    season_line = f"📂 <b>{season_label(anime, season)}</b>\n" if len(seasons) > 1 else ""
    text = (
        f"🎬 <b>{name}</b>\n"
        f"🆔 ID: <code>{anime_id}</code>\n"
        f"{meta}"
        f"{season_line}"
        f"📺 Qismlar: <b>{count}</b>\n\n"
        "Kerakli qismni tanlang 👇"
    )
    return text, anime_episodes_keyboard(anime_id, str(season))


async def edit_anime_message(
    callback: CallbackQuery,
    text: str,
    keyboard: InlineKeyboardMarkup,
) -> None:
    """Rasmli xabarda caption, oddiy xabarda matnni tahrirlaydi."""
    try:
        if callback.message.photo:
            await callback.message.edit_caption(caption=text, reply_markup=keyboard)
        else:
            await callback.message.edit_text(text, reply_markup=keyboard)
    except TelegramBadRequest as e:
        if "not modified" not in str(e).lower():
            raise


async def send_anime_card(message: Message, anime_id: str, user_id: int | None = None) -> bool:
    """Anime rasmi + fasl/qism tugmalarini yuboradi (deep link ochilganda)."""
    anime = get_anime(anime_id)
    if not anime or is_subscription_channel_key(anime_id) or not isinstance(anime, dict):
        return False

    uid = user_id if user_id is not None else message.from_user.id
    if is_premium_anime(anime) and not is_premium_user(uid):
        await message.answer(premium_locked_text(anime), reply_markup=premium_locked_keyboard())
        return True

    anime["searches"] = int(anime.get("searches", 0) or 0) + 1
    save_data()

    text, keyboard = anime_view(anime_id)
    photo = anime.get("photo")

    if photo:
        try:
            await message.answer_photo(photo=photo, caption=text, reply_markup=keyboard)
            return True
        except Exception:
            pass
    await message.answer(text, reply_markup=keyboard)
    return True


# ============================================================
# 4. FSM HOLATLARI
# ============================================================

class NewAnimeGroup(StatesGroup):
    waiting_for_id = State()
    waiting_for_name = State()
    waiting_for_photo = State()
    waiting_for_post = State()        # yangi: rasm + izoh (nom)
    waiting_for_quick_name = State()  # yangi: rasm izohsiz kelsa, nom so'raladi
    waiting_for_info = State()        # yangi: davlat/til/yil/janr/ovoz bitta xabarda
    waiting_for_genre = State()       # yangi: janr
    waiting_for_voice = State()       # yangi: kim ovoz bergan
    waiting_for_type = State()        # yangi: premium yoki oddiy


class AddEpisodeGroup(StatesGroup):
    waiting_for_anime_id = State()
    waiting_for_video = State()
    waiting_for_episode_num = State()
    collecting = State()              # yangi: videolarni ketma-ket qabul qilish


class UserSearchGroup(StatesGroup):
    waiting_for_search = State()
    waiting_for_info = State()


class AdminGroup(StatesGroup):
    waiting_for_password = State()
    waiting_for_new_password = State()
    waiting_for_bot_photo = State()
    waiting_for_channel = State()
    waiting_for_channel_link = State()
    waiting_for_post_channel = State()
    waiting_for_premium_prices = State()
    waiting_for_premium_discount = State()
    waiting_for_premium_admin = State()
    waiting_for_premium_user = State()


# ============================================================
# 5. REPLY KEYBOARD
# ============================================================

def _base_main_keyboard() -> InlineKeyboardMarkup:
    """Zamonaviy bosh menyu — faqat inline tugmalar."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎬  Anime ko‘rish",
                    callback_data="menu_watch",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="ℹ️  Anime ma’lumotlari",
                    callback_data="menu_info",
                ),
                InlineKeyboardButton(
                    text="📊  Yuklanganlar",
                    callback_data="menu_all",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="👨‍💻  Admin panel",
                    callback_data="menu_admin",
                ),
            ],
        ]
    )


def main_keyboard() -> InlineKeyboardMarkup:
    """Bosh menyu: premium va admin bilan bog'lanish tugmalari bilan."""
    rows = list(_base_main_keyboard().inline_keyboard)

    admin_link = str(PREMIUM.get("admin_link", "") or "")
    if admin_link:
        contact_button = InlineKeyboardButton(
            text="📞  Admin bilan bog‘lanish", url=admin_contact_url(CONTACT_PREFILL)
        )
    else:
        contact_button = InlineKeyboardButton(
            text="📞  Admin bilan bog‘lanish", callback_data="menu_contact"
        )

    extra = [
        [
            InlineKeyboardButton(
                text="💎  Premium sotib olish", callback_data="menu_premium"
            )
        ],
        [contact_button],
    ]
    # Oxirgi qator — Admin panel; premium va aloqa tugmalari undan oldin turadi.
    return InlineKeyboardMarkup(inline_keyboard=rows[:-1] + extra + rows[-1:])


def admin_keyboard() -> InlineKeyboardMarkup:
    """Zamonaviy admin panel — faqat inline tugmalar."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕  Qism qo‘shish",
                    callback_data="admin_add_episode",
                ),
                InlineKeyboardButton(
                    text="🆔  Anime yaratish",
                    callback_data="admin_create_anime",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📁  Animelarni boshqarish",
                    callback_data="admin_manage",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🗑  Ma’lumotlarni o‘chirish",
                    callback_data="admin_clear",
                ),
                InlineKeyboardButton(
                    text="🔑  Parol",
                    callback_data="admin_password",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📢  Majburiy obuna",
                    callback_data="admin_subscriptions",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📣  Kanalga post (Yuklab olish)",
                    callback_data="admin_post",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="💎  Premium sozlamalari",
                    callback_data="admin_premium",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🏠  Bosh menyu",
                    callback_data="back_main",
                ),
            ],
        ]
    )


# ============================================================
# 6. INLINE KEYBOARDLAR
# ============================================================

def anime_episodes_keyboard(anime_id: str, season: str | None = None) -> InlineKeyboardMarkup:
    anime = get_anime(anime_id)
    builder = InlineKeyboardBuilder()

    if not anime:
        return builder.as_markup()

    seasons = sorted_seasons(anime)
    if season is None:
        season = seasons[0][0] if seasons else "1"
    season = str(season)

    episodes = get_seasons(anime).get(season, {})

    for episode_num, _video_id in sorted(episodes.items(), key=lambda item: _num_key(item[0])):
        builder.button(
            text=f"▶️ {episode_num}-qism",
            callback_data=f"play:{anime_id}:{season}:{episode_num}",
        )

    builder.adjust(2)

    if len(seasons) > 1:
        builder.row(
            InlineKeyboardButton(
                text="⬅️ Fasllar",
                callback_data=f"show_eps:{anime_id}",
            )
        )
    else:
        builder.row(
            InlineKeyboardButton(
                text="⬅️ Orqaga",
                callback_data="back_main",
            )
        )

    return builder.as_markup()


def admin_anime_list_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()

    for anime_id, anime in ANIME_DATABASE.items():
        if is_subscription_channel_key(anime_id):
            continue
        name = str(anime.get("name", "Nomsiz"))
        short_name = name[:28]

        builder.button(
            text=f"🎬 {short_name}",
            callback_data=f"admin_eps:{anime_id}",
        )

        builder.button(
            text=f"🗑 {anime_id}",
            callback_data=f"delete_anime:{anime_id}",
        )

    builder.adjust(1, 2)

    builder.row(
        InlineKeyboardButton(
            text="⬅️ Admin panel",
            callback_data="back_admin",
        )
    )

    return builder.as_markup()


def delete_confirm_keyboard(anime_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Ha, o‘chirish",
                    callback_data=f"confirm_delete:{anime_id}",
                ),
                InlineKeyboardButton(
                    text="❌ Bekor qilish",
                    callback_data=f"cancel_delete:{anime_id}",
                ),
            ]
        ]
    )


# ============================================================
# 7. START
# ============================================================

@dp.message(Command("start"))
async def start_handler(
    message: Message,
    state: FSMContext,
    command: CommandObject,
):
    await state.clear()

    payload = (command.args or "").strip()

    if not await require_subscription(message, payload):
        return

    # Kanal postidagi "Yuklab Olish" tugmasi: /start anime_<ID>
    if payload.startswith(DEEPLINK_PREFIX):
        anime_id = payload[len(DEEPLINK_PREFIX):]
        if await send_anime_card(message, anime_id):
            return
        await message.answer("❌ Bu anime topilmadi yoki o‘chirilgan.")

    await message.answer(
        "✨ <b>Anime Bot</b>\n\n"
        "🎌 Sevimli animelaringizni tanlang va tomosha qiling.",
        reply_markup=main_keyboard(),
    )


# ============================================================
# 8. BEKOR QILISH
# ============================================================

@dp.message(Command("cancel"))
async def cancel_handler(message: Message, state: FSMContext):
    await state.clear()

    if is_admin(message.from_user.id):
        await message.answer(
            "❌ Amal bekor qilindi.",
            reply_markup=admin_keyboard(),
        )
    else:
        await message.answer(
            "❌ Amal bekor qilindi.",
            reply_markup=main_keyboard(),
        )



@dp.message(Command("panel"))
async def panel_command(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        await state.set_state(AdminGroup.waiting_for_password)
        await message.answer(
            "🔐 <b>Admin panel</b>\n\n"
            "Kirish uchun admin parolini yuboring."
        )
        return

    await state.clear()
    await message.answer(
        "👨‍💻 <b>Admin panel</b>\n\n"
        "⚙️ Kerakli amalni tanlang:",
        reply_markup=admin_keyboard(),
    )

# ============================================================
# 9. ANIME KO'RISH
# ============================================================

@dp.message(F.text == "🎬 Anime ko‘rish")
async def watch_anime(message: Message, state: FSMContext):
    if not await require_subscription(message):
        return
    await state.clear()
    await state.set_state(UserSearchGroup.waiting_for_search)

    if not any(not is_subscription_channel_key(k) for k in ANIME_DATABASE):
        await state.clear()
        await message.answer(
            "📭 Hozircha hech qanday anime yuklanmagan.",
            reply_markup=main_keyboard(),
        )
        return

    await message.answer(
        "🔎 <b>Anime nomini yozing:</b>\n\n"
        "Masalan: <code>Naruto</code>"
    )


@dp.message(UserSearchGroup.waiting_for_search)
async def search_anime(message: Message, state: FSMContext):
    if not await require_subscription(message):
        return
    query = (message.text or "").strip().lower()

    if not query:
        await message.answer("❗ Anime nomini yozing.")
        return

    found = []

    for anime_id, anime in ANIME_DATABASE.items():
        if is_subscription_channel_key(anime_id) or not isinstance(anime, dict):
            continue
        name = str(anime.get("name", ""))

        if query in name.lower() or query in str(anime_id).lower():
            found.append((anime_id, anime))

    if not found:
        await message.answer(
            "❌ Anime topilmadi.\n\n"
            "Nomini yoki ID raqamini boshqacha yozib ko‘ring."
        )
        return

    await state.clear()

    for anime_id, anime in found:
        if is_premium_anime(anime) and not is_premium_user(message.from_user.id):
            await message.answer(
                premium_locked_text(anime), reply_markup=premium_locked_keyboard()
            )
            continue
        anime["searches"] = int(anime.get("searches", 0) or 0) + 1
        save_data()
        photo = anime.get("photo")
        text, keyboard = anime_view(anime_id)

        if photo:
            try:
                await message.answer_photo(
                    photo=photo,
                    caption=text,
                    reply_markup=keyboard,
                )
            except Exception:
                await message.answer(
                    text,
                    reply_markup=keyboard,
                )
        else:
            await message.answer(
                text,
                reply_markup=keyboard,
            )


# ============================================================
# 10. ANIME MA'LUMOTLARI
# ============================================================

@dp.message(F.text == "ℹ️ Anime ma’lumotlari")
async def anime_info(message: Message, state: FSMContext):
    if not await require_subscription(message):
        return
    await state.clear()
    await state.set_state(UserSearchGroup.waiting_for_info)

    if not any(not is_subscription_channel_key(k) for k in ANIME_DATABASE):
        await state.clear()
        await message.answer(
            "📭 Hozircha hech qanday anime yuklanmagan.",
            reply_markup=main_keyboard(),
        )
        return

    await message.answer(
        "🔎 <b>Anime nomi yoki ID sini yozing:</b>"
    )


@dp.message(UserSearchGroup.waiting_for_info)
async def anime_info_result(message: Message, state: FSMContext):
    if not await require_subscription(message):
        return
    query = (message.text or "").strip().lower()

    if not query:
        await message.answer("❗ Anime nomi yoki ID sini yozing.")
        return

    found = []

    for anime_id, anime in ANIME_DATABASE.items():
        if is_subscription_channel_key(anime_id) or not isinstance(anime, dict):
            continue
        name = str(anime.get("name", ""))

        if query in name.lower() or query == str(anime_id).lower():
            found.append((anime_id, anime))

    await state.clear()

    if not found:
        await message.answer(
            "❌ Anime topilmadi.",
            reply_markup=main_keyboard(),
        )
        return

    for anime_id, anime in found:
        name = str(anime.get("name", "Nomsiz"))
        episodes = all_episode_ids(anime)

        text = (
            "ℹ️ <b>Anime ma’lumotlari</b>\n\n"
            f"🎬 Nomi: <b>{name}</b>\n"
            f"🆔 ID: <code>{anime_id}</code>\n"
            f"📺 Qismlar soni: <b>{len(episodes)}</b>"
        )

        await message.answer(
            text,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="🎬 Qismlarni ko‘rish",
                            callback_data=f"show_eps:{anime_id}",
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text="⬅️ Bosh menyu",
                            callback_data="back_main",
                        )
                    ],
                ]
            ),
        )


# ============================================================
# 11. YUKLANGAN ANIMELAR
# ============================================================

@dp.message(F.text == "📊 Yuklangan Animelar")
async def all_animes_list(message: Message):
    if not await require_subscription(message):
        return
    if not any(not is_subscription_channel_key(k) for k in ANIME_DATABASE):
        await message.answer(
            "📭 Hozircha anime yuklanmagan.",
            reply_markup=main_keyboard(),
        )
        return

    builder = InlineKeyboardBuilder()

    lines = ["📊 <b>Yuklangan animelar</b>\n"]

    for anime_id, anime in ANIME_DATABASE.items():
        if is_subscription_channel_key(anime_id):
            continue
        name = str(anime.get("name", "Nomsiz"))
        count = episode_count(anime)

        lines.append(
            f"🎬 <b>{name}</b>\n"
            f"🆔 ID: <code>{anime_id}</code>\n"
            f"📺 Qism: <b>{count}</b>\n"
        )

        builder.button(
            text=f"🎬 {name[:25]}",
            callback_data=f"show_eps:{anime_id}",
        )

    builder.adjust(1)

    builder.row(
        InlineKeyboardButton(
            text="⬅️ Bosh menyu",
            callback_data="back_main",
        )
    )

    await message.answer(
        "\n".join(lines),
        reply_markup=builder.as_markup(),
    )


# ============================================================
# 12. ADMIN KIRISH
# ============================================================

@dp.message(F.text == "👨‍💻 Admin")
async def admin_panel(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        await state.clear()
        await message.answer(
            "👨‍💻 <b>Admin panel</b>\n\n"
            "Kerakli amalni tanlang:",
            reply_markup=admin_keyboard(),
        )
        return

    await state.clear()
    await state.set_state(AdminGroup.waiting_for_password)

    await message.answer(
        "🔐 <b>Admin parolini kiriting:</b>"
    )


@dp.message(AdminGroup.waiting_for_password)
async def check_admin_password(message: Message, state: FSMContext):
    password = (message.text or "").strip()

    if password == ADMIN_PASSWORD:
        ADMIN_USERS.add(message.from_user.id)
        await state.clear()

        await message.answer(
            "✅ <b>Admin panelga kirdingiz.</b>",
            reply_markup=admin_keyboard(),
        )
    else:
        await message.answer(
            "❌ Parol noto‘g‘ri.\n"
            "Qayta urinib ko‘ring yoki /cancel bosing."
        )


# ============================================================
# 13. ADMIN: ANIME OCHISH
# ============================================================

@dp.message(F.text == "🆔 Anime ochish")
async def create_anime_start(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer(
            "⛔ Avval Admin bo‘limiga parol bilan kiring.",
            reply_markup=main_keyboard(),
        )
        return

    await state.clear()
    await state.set_state(NewAnimeGroup.waiting_for_id)

    await message.answer(
        "🆔 <b>Anime ID sini yuboring:</b>\n\n"
        "Masalan: <code>101</code>"
    )


@dp.message(NewAnimeGroup.waiting_for_id)
async def create_anime_id(message: Message, state: FSMContext):
    anime_id = (message.text or "").strip()

    if not anime_id:
        await message.answer("❗ ID bo‘sh bo‘lmasin.")
        return

    if anime_id in ANIME_DATABASE:
        await message.answer(
            "❌ Bu ID allaqachon mavjud.\n"
            "Boshqa ID yuboring."
        )
        return

    await state.update_data(anime_id=anime_id)
    await state.set_state(NewAnimeGroup.waiting_for_name)

    await message.answer(
        "📝 <b>Anime nomini yuboring:</b>"
    )


@dp.message(NewAnimeGroup.waiting_for_name)
async def create_anime_name(message: Message, state: FSMContext):
    name = (message.text or "").strip()

    if not name:
        await message.answer("❗ Anime nomi bo‘sh bo‘lmasin.")
        return

    await state.update_data(name=name)
    await state.set_state(NewAnimeGroup.waiting_for_photo)

    await message.answer(
        "🖼 <b>Anime rasmini yuboring:</b>\n\n"
        "Rasm yuborish majburiy."
    )


@dp.message(NewAnimeGroup.waiting_for_photo, F.photo)
async def create_anime_photo(message: Message, state: FSMContext):
    data = await state.get_data()

    anime_id = data["anime_id"]
    name = data["name"]
    photo_id = message.photo[-1].file_id

    ANIME_DATABASE[anime_id] = {
        "name": name,
        "photo": photo_id,
        "episodes": {},
    }

    save_data()
    await state.clear()

    await message.answer(
        "✅ <b>Anime muvaffaqiyatli yaratildi!</b>\n\n"
        f"🎬 Nomi: <b>{name}</b>\n"
        f"🆔 ID: <code>{anime_id}</code>\n"
        "📺 Qismlar: <b>0</b>",
        reply_markup=admin_keyboard(),
    )


@dp.message(NewAnimeGroup.waiting_for_photo)
async def create_anime_photo_wrong(message: Message):
    await message.answer(
        "❗ Iltimos, anime rasmini <b>rasm/photo</b> ko‘rinishida yuboring."
    )


# ============================================================
# 14. ADMIN: QISM QO'SHISH
# ============================================================

@dp.message(F.text == "➕ Animega Qism qo‘shish")
async def add_episode_start(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer(
            "⛔ Admin huquqi kerak.",
            reply_markup=main_keyboard(),
        )
        return

    if not any(not is_subscription_channel_key(k) for k in ANIME_DATABASE):
        await message.answer(
            "📭 Avval anime yarating."
        )
        return

    await state.clear()
    await state.set_state(AddEpisodeGroup.waiting_for_anime_id)

    await message.answer(
        "🆔 <b>Qism qo‘shiladigan anime ID sini yuboring:</b>"
    )


@dp.message(AddEpisodeGroup.waiting_for_anime_id)
async def add_episode_anime_id(message: Message, state: FSMContext):
    anime_id = (message.text or "").strip()

    if anime_id not in ANIME_DATABASE:
        await message.answer(
            "❌ Bunday anime ID topilmadi.\n"
            "To‘g‘ri ID yuboring."
        )
        return

    await state.update_data(anime_id=anime_id)
    await state.set_state(AddEpisodeGroup.waiting_for_video)

    anime = ANIME_DATABASE[anime_id]

    await message.answer(
        f"🎬 <b>{anime.get('name', 'Nomsiz')}</b>\n\n"
        "🎥 Endi qism videosini yuboring."
    )


@dp.message(AddEpisodeGroup.waiting_for_video, F.video)
async def add_episode_video(message: Message, state: FSMContext):
    video_id = message.video.file_id

    await state.update_data(video_id=video_id)
    await state.set_state(AddEpisodeGroup.waiting_for_episode_num)

    await message.answer(
        "🔢 <b>Qism raqamini yozing:</b>\n\n"
        "Masalan: <code>1</code>"
    )


@dp.message(AddEpisodeGroup.waiting_for_video)
async def add_episode_video_wrong(message: Message):
    await message.answer(
        "❗ Iltimos, videoni <b>video</b> ko‘rinishida yuboring."
    )


@dp.message(AddEpisodeGroup.waiting_for_episode_num)
async def add_episode_number(message: Message, state: FSMContext):
    episode_num = (message.text or "").strip()

    try:
        number = int(episode_num)
        if number <= 0:
            raise ValueError
    except ValueError:
        await message.answer(
            "❗ Qism raqami faqat musbat son bo‘lishi kerak.\n"
            "Masalan: <code>1</code>"
        )
        return

    data = await state.get_data()
    anime_id = data["anime_id"]
    video_id = data["video_id"]

    anime = ANIME_DATABASE.get(anime_id)

    if not anime:
        await state.clear()
        await message.answer(
            "❌ Anime topilmadi.",
            reply_markup=admin_keyboard(),
        )
        return

    anime.setdefault("episodes", {})
    anime["episodes"][str(number)] = video_id

    save_data()
    await state.clear()

    await message.answer(
        "✅ <b>Qism muvaffaqiyatli qo‘shildi!</b>\n\n"
        f"🎬 Anime: <b>{anime.get('name', 'Nomsiz')}</b>\n"
        f"🔢 Qism: <b>{number}</b>",
        reply_markup=admin_keyboard(),
    )


# ============================================================
# 15. ADMIN: ANIMELARNI BOSHQARISH
# ============================================================

@dp.message(F.text == "📁 Animelarni boshqarish")
async def manage_animes(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer(
            "⛔ Admin huquqi kerak.",
            reply_markup=main_keyboard(),
        )
        return

    if not any(not is_subscription_channel_key(k) for k in ANIME_DATABASE):
        await message.answer("📭 Anime mavjud emas.")
        return

    await message.answer(
        "📁 <b>Animelarni boshqarish</b>\n\n"
        "🎬 Tugma — qismlarni ko‘rish\n"
        "🗑 Tugma — animeni o‘chirish",
        reply_markup=admin_anime_list_keyboard(),
    )


# ============================================================
# 16. ADMIN: MA'LUMOTLARNI O'CHIRISH
# ============================================================

@dp.message(F.text == "🗑 Ma’lumotlarni o‘chirish")
async def clear_data_start(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer(
            "⛔ Admin huquqi kerak.",
            reply_markup=main_keyboard(),
        )
        return

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⚠️ Hammasini o‘chirish",
                    callback_data="confirm_clear_all",
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ Bekor qilish",
                    callback_data="cancel_clear_all",
                )
            ],
        ]
    )

    await message.answer(
        "⚠️ <b>Diqqat!</b>\n\n"
        "Barcha anime va qismlar o‘chib ketadi.\n"
        "Bu amalni qaytarib bo‘lmaydi.",
        reply_markup=keyboard,
    )


# ============================================================
# 17. ADMIN: PAROLNI O'ZGARTIRISH
# ============================================================

@dp.message(F.text == "🔑 Parolni o‘zgartirish")
async def change_password_start(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer(
            "⛔ Admin huquqi kerak.",
            reply_markup=main_keyboard(),
        )
        return

    await state.clear()
    await state.set_state(AdminGroup.waiting_for_new_password)

    await message.answer(
        "🔑 <b>Yangi admin parolini yuboring:</b>\n\n"
        "Kamida 4 ta belgi bo‘lsin."
    )


@dp.message(AdminGroup.waiting_for_new_password)
async def change_password_finish(message: Message, state: FSMContext):
    global ADMIN_PASSWORD

    new_password = (message.text or "").strip()

    if len(new_password) < 4:
        await message.answer(
            "❗ Parol kamida 4 ta belgidan iborat bo‘lsin."
        )
        return

    ADMIN_PASSWORD = new_password
    save_data()
    await state.clear()

    await message.answer(
        "✅ <b>Admin paroli o‘zgartirildi.</b>",
        reply_markup=admin_keyboard(),
    )


# ============================================================
# 18. ADMIN: MAJBURIY OBUNA
# ============================================================

def admin_channels_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for i, channel in enumerate(get_channels()):
        title = str(channel.get("title") or channel.get("username") or channel.get("chat_id"))
        builder.button(text=f"🗑 {title[:30]}", callback_data=f"sub_delete:{i}")
    builder.adjust(1)
    builder.row(InlineKeyboardButton(text="➕ Kanal qo‘shish", callback_data="sub_add"))
    builder.row(InlineKeyboardButton(text="⬅️ Admin panel", callback_data="back_admin"))
    return builder.as_markup()


@dp.callback_query(F.data == "admin_subscriptions")
async def admin_subscriptions_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return
    channels = get_channels()
    if channels:
        lines = ["📢 <b>Majburiy obuna kanallari</b>\n"]
        for i, c in enumerate(channels, 1):
            title = str(c.get("title") or c.get("username") or c.get("chat_id"))
            lines.append(
                f"{i}. <b>{title}</b>\n"
                f"🆔 <code>{c.get('chat_id')}</code>\n"
                f"🔗 {channel_join_link(c) or 'Link yo‘q'}\n"
            )
        text = "\n".join(lines)
    else:
        text = "📢 <b>Majburiy obuna</b>\n\nHozircha kanal qo‘shilmagan."
    await callback.message.edit_text(text, reply_markup=admin_channels_keyboard())
    await callback.answer()


@dp.callback_query(F.data == "sub_add")
async def sub_add_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return
    await state.clear()
    await state.set_state(AdminGroup.waiting_for_channel)
    await callback.message.edit_text(
        "➕ <b>Kanal qo‘shish</b>\n\n"
        "Kanal <b>@username</b>, <b>-100... ID</b> yoki <b>t.me</b> linkini yuboring.\n\n"
        "Masalan: <code>@my_channel</code>\n"
        "<code>-1001234567890</code>\n"
        "<code>https://t.me/my_channel</code>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Orqaga", callback_data="admin_subscriptions")]
        ])
    )
    await callback.answer()


@dp.message(AdminGroup.waiting_for_channel)
async def sub_channel_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    value = normalize_channel_input(message.text or "")
    if not value:
        await message.answer("❗ Kanal ID yoki link yuboring.")
        return
    try:
        chat = await bot.get_chat(value)
    except Exception as e:
        await message.answer(
            "❌ Kanal topilmadi yoki bot kanalni ko‘ra olmayapti.\n"
            "Botni kanalga admin qilib, ID/linkni tekshiring.\n\n"
            f"<code>{str(e)[:250]}</code>"
        )
        return
    if chat.type not in {"channel", "supergroup"}:
        await message.answer("❌ Faqat kanal yoki supergroup qo‘shish mumkin.")
        return

    chat_id = str(chat.id)
    title = getattr(chat, "title", None) or getattr(chat, "username", None) or chat_id
    username = getattr(chat, "username", None)

    if username:
        link = f"https://t.me/{username}"
        channels = get_channels()
        if any(str(c.get("chat_id")) == chat_id for c in channels):
            await state.clear()
            await message.answer("⚠️ Bu kanal allaqachon qo‘shilgan.", reply_markup=admin_keyboard())
            return
        channels.append({
            "chat_id": chat_id,
            "title": str(title),
            "username": str(username),
            "invite_link": link,
        })
        save_channels(channels)
        await state.clear()
        await message.answer(
            f"✅ <b>{title}</b> majburiy obunaga qo‘shildi.",
            reply_markup=admin_keyboard()
        )
    else:
        await state.update_data(channel_chat_id=chat_id, channel_title=str(title))
        await state.set_state(AdminGroup.waiting_for_channel_link)
        await message.answer(
            f"✅ <b>{title}</b> topildi.\n\n"
            "🔗 Endi kanalning invite linkini yuboring:\n"
            "<code>https://t.me/+AbCdEf...</code>"
        )


@dp.message(AdminGroup.waiting_for_channel_link)
async def sub_channel_link(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    link = (message.text or "").strip()
    if not re.match(r"^https?://t\.me/(?:\+|joinchat/).+", link):
        await message.answer("❗ Invite link noto‘g‘ri. Masalan: <code>https://t.me/+AbCdEf...</code>")
        return
    data = await state.get_data()
    channels = get_channels()
    chat_id = str(data["channel_chat_id"])
    if any(str(c.get("chat_id")) == chat_id for c in channels):
        await state.clear()
        await message.answer("⚠️ Bu kanal allaqachon qo‘shilgan.", reply_markup=admin_keyboard())
        return
    channels.append({
        "chat_id": chat_id,
        "title": str(data["channel_title"]),
        "username": "",
        "invite_link": link,
    })
    save_channels(channels)
    await state.clear()
    await message.answer("✅ <b>Private kanal majburiy obunaga qo‘shildi.</b>", reply_markup=admin_keyboard())


@dp.callback_query(F.data.startswith("sub_delete:"))
async def sub_delete_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return
    try:
        index = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Noto‘g‘ri tugma.", show_alert=True)
        return
    channels = get_channels()
    if index >= len(channels):
        await callback.answer("Kanal topilmadi.", show_alert=True)
        return
    title = str(channels[index].get("title", "Kanal"))
    channels.pop(index)
    save_channels(channels)
    await callback.message.edit_text(
        f"🗑 <b>{title}</b> majburiy obunadan olib tashlandi.",
        reply_markup=admin_channels_keyboard()
    )
    await callback.answer("O‘chirildi.")


@dp.callback_query(F.data.startswith("check_subscription"))
async def check_subscription_callback(callback: CallbackQuery):
    payload = ""
    if ":" in (callback.data or ""):
        payload = callback.data.split(":", 1)[1]

    if not get_channels():
        await callback.answer("Majburiy kanal yo‘q.", show_alert=True)
        return
    ok, missing = await user_is_subscribed(callback.from_user.id)
    if ok:
        await callback.message.edit_text(
            "✅ <b>Obuna tasdiqlandi!</b>\n\n🎌 Botdan foydalanishingiz mumkin.",
            reply_markup=main_keyboard()
        )
        await callback.answer("Obuna tasdiqlandi! ✅")
        if payload.startswith(DEEPLINK_PREFIX):
            await send_anime_card(
                callback.message, payload[len(DEEPLINK_PREFIX):], callback.from_user.id
            )
    else:
        await callback.answer("❌ Hali barcha kanallarga obuna bo‘lmagansiz.", show_alert=True)
        await callback.message.answer(
            "📢 <b>Yetishmayotgan kanallarga obuna bo‘ling:</b>\n" +
            "\n".join("• " + x for x in missing),
            reply_markup=subscription_keyboard(payload)
        )


# ============================================================
# 18. ADMIN: BOT PROFIL RASMI
# ============================================================

@dp.message(F.text == "🖼 Bot profil rasmini o‘zgartirish")
async def change_bot_photo_start(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer(
            "⛔ Admin huquqi kerak.",
            reply_markup=main_keyboard(),
        )
        return

    await state.clear()
    await state.set_state(AdminGroup.waiting_for_bot_photo)

    await message.answer(
        "🖼 <b>Bot profil rasmi</b>\n\n"
        "Bot profil rasmini Telegram ichidan o‘zgartirish uchun "
        "rasmni yuboring.\n\n"
        "ℹ️ Telegram bot profil rasmini BotFather orqali o‘zgartirish "
        "eng ishonchli usul hisoblanadi.\n\n"
        "Rasmni yuborsangiz, bot uni qabul qiladi."
    )


@dp.message(AdminGroup.waiting_for_bot_photo, F.photo)
async def change_bot_photo_receive(message: Message, state: FSMContext):
    photo_id = message.photo[-1].file_id

    # Rasm file_id sini saqlab qo'yamiz.
    # Bot profilini o'zgartirish Telegram BotFather orqali amalga oshiriladi.
    data = {
        "bot_profile_photo": photo_id
    }

    try:
        current = {}
        if os.path.exists(DATA_FILE):
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                current = json.load(f)

        current.update(data)

        temp_file = DATA_FILE + ".tmp"
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(current, f, ensure_ascii=False, indent=2)

        os.replace(temp_file, DATA_FILE)

    except Exception as e:
        print(f"Profil rasmi ma'lumotini saqlash xatosi: {e}")

    await state.clear()

    await message.answer(
        "✅ <b>Rasm qabul qilindi.</b>\n\n"
        "📌 Botning haqiqiy profil rasmini Telegram'da "
        "BotFather orqali o‘rnating.",
        reply_markup=admin_keyboard(),
    )


@dp.message(AdminGroup.waiting_for_bot_photo)
async def change_bot_photo_wrong(message: Message):
    await message.answer(
        "❗ Iltimos, rasmni photo ko‘rinishida yuboring."
    )


# ============================================================
# 19. INLINE: QISMNI KO'RSATISH
# ============================================================

@dp.callback_query(F.data.startswith("show_eps:"))
async def show_episodes_callback(callback: CallbackQuery):
    if not await require_subscription_callback(callback):
        return
    anime_id = callback.data.split(":", 1)[1]
    anime = get_anime(anime_id)

    if not anime or not isinstance(anime, dict):
        await callback.answer("Anime topilmadi.", show_alert=True)
        return

    if is_premium_anime(anime) and not is_premium_user(callback.from_user.id):
        await deny_premium_callback(callback, anime)
        return

    if episode_count(anime) == 0:
        await callback.answer(
            "Bu animega hali qism qo‘shilmagan.",
            show_alert=True,
        )
        return

    text, keyboard = anime_view(anime_id)
    await edit_anime_message(callback, text, keyboard)
    await callback.answer()


@dp.callback_query(F.data.startswith("season:"))
async def show_season_callback(callback: CallbackQuery):
    if not await require_subscription_callback(callback):
        return
    parts = callback.data.split(":", 2)
    if len(parts) != 3:
        await callback.answer("Noto‘g‘ri tugma.", show_alert=True)
        return

    _, anime_id, season = parts
    anime = get_anime(anime_id)
    if not anime or not isinstance(anime, dict) or season not in get_seasons(anime):
        await callback.answer("Fasl topilmadi.", show_alert=True)
        return

    if is_premium_anime(anime) and not is_premium_user(callback.from_user.id):
        await deny_premium_callback(callback, anime)
        return

    text, keyboard = anime_view(anime_id, season)
    await edit_anime_message(callback, text, keyboard)
    await callback.answer()


# ============================================================
# 20. INLINE: VIDEO OCHISH
# ============================================================

@dp.callback_query(F.data.startswith("play:"))
async def play_video(callback: CallbackQuery):
    if not await require_subscription_callback(callback):
        return
    parts = callback.data.split(":")

    # Yangi format: play:<anime>:<fasl>:<qism>   Eski format: play:<anime>:<qism>
    if len(parts) == 4:
        _, anime_id, season, episode_num = parts
    elif len(parts) == 3:
        _, anime_id, episode_num = parts
        season = "1"
    else:
        await callback.answer("Noto‘g‘ri tugma.", show_alert=True)
        return

    anime = get_anime(anime_id)

    if not anime:
        await callback.answer(
            "Anime topilmadi.",
            show_alert=True,
        )
        return

    if is_premium_anime(anime) and not is_premium_user(callback.from_user.id):
        await deny_premium_callback(callback, anime)
        return

    episodes = get_seasons(anime).get(str(season), {})
    video_id = episodes.get(str(episode_num))

    if not video_id:
        await callback.answer(
            "Bu qism topilmadi.",
            show_alert=True,
        )
        return

    await callback.answer(f"{episode_num}-qism ochilmoqda...")

    try:
        await callback.message.answer_video(
            video=video_id,
            caption=(
                f"🎬 <b>{anime.get('name', 'Nomsiz')}</b>\n"
                + (f"📂 <b>{season_label(anime, season)}</b>  " if len(get_seasons(anime)) > 1 else "")
                + f"▶️ <b>{episode_num}-qism</b>"
            ),
        )
    except Exception as e:
        await callback.message.answer(
            f"❌ Videoni yuborishda xato: <code>{e}</code>"
        )


# ============================================================
# 21. INLINE: ADMIN QISMLAR
# ============================================================

@dp.callback_query(F.data.startswith("admin_eps:"))
async def admin_episodes_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer(
            "⛔ Admin huquqi yo‘q.",
            show_alert=True,
        )
        return

    anime_id = callback.data.split(":", 1)[1]
    anime = get_anime(anime_id)

    if not anime or not isinstance(anime, dict):
        await callback.answer(
            "Anime topilmadi.",
            show_alert=True,
        )
        return

    name = str(anime.get("name", "Nomsiz"))

    if episode_count(anime):
        episode_text = "\n".join(
            f"📂 {season_label(anime, season_num)} — {len(eps)} qism"
            for season_num, eps in sorted_seasons(anime)
        )
    else:
        episode_text = "📭 Hali qism yo‘q."

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ Qism qo‘shish",
                    callback_data=f"ep_add:{anime_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📝 Ma’lumotlar (davlat, til, yil, janr, ovoz)",
                    callback_data=f"info_edit:{anime_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=(
                        "💎 Turi: Premium  (Oddiy qilish)"
                        if is_premium_anime(anime)
                        else "🆓 Turi: Oddiy  (Premium qilish)"
                    ),
                    callback_data=f"toggle_prem:{anime_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ Orqaga",
                    callback_data="back_admin_animes",
                )
            ],
        ]
    )

    await callback.message.edit_text(
        f"🎬 <b>{name}</b>{'  💎' if is_premium_anime(anime) else ''}\n"
        f"🆔 ID: <code>{anime_id}</code>\n"
        f"{anime_meta_lines(anime)}\n"
        f"{episode_text}",
        reply_markup=keyboard,
    )

    await callback.answer()


@dp.callback_query(F.data.startswith("toggle_prem:"))
async def toggle_premium_anime_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi yo‘q.", show_alert=True)
        return

    anime_id = callback.data.split(":", 1)[1]
    anime = get_anime(anime_id)
    if not anime or is_subscription_channel_key(anime_id) or not isinstance(anime, dict):
        await callback.answer("Anime topilmadi.", show_alert=True)
        return

    anime["premium"] = not is_premium_anime(anime)
    save_data()
    await callback.answer("💎 Premium qilindi" if anime["premium"] else "🆓 Oddiy qilindi", show_alert=True)
    await callback.message.answer(
        f"{'💎 Premium' if anime['premium'] else '🆓 Oddiy'}: <b>{esc(str(anime.get('name', 'Anime')))}</b>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[
                InlineKeyboardButton(text="⬅️ Anime sahifasi", callback_data=f"admin_eps:{anime_id}")
            ]]
        ),
    )


# ============================================================
# 22. INLINE: ANIME O'CHIRISH
# ============================================================

@dp.callback_query(F.data.startswith("delete_anime:"))
async def delete_anime_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer(
            "⛔ Admin huquqi yo‘q.",
            show_alert=True,
        )
        return

    anime_id = callback.data.split(":", 1)[1]
    anime = get_anime(anime_id)

    if not anime:
        await callback.answer(
            "Anime topilmadi.",
            show_alert=True,
        )
        return

    name = str(anime.get("name", "Nomsiz"))

    await callback.message.edit_text(
        f"⚠️ <b>{name}</b> ni o‘chirmoqchimisiz?\n\n"
        f"🆔 ID: <code>{anime_id}</code>",
        reply_markup=delete_confirm_keyboard(anime_id),
    )

    await callback.answer()


@dp.callback_query(F.data.startswith("confirm_delete:"))
async def confirm_delete_anime(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer(
            "⛔ Admin huquqi yo‘q.",
            show_alert=True,
        )
        return

    anime_id = callback.data.split(":", 1)[1]

    if anime_id not in ANIME_DATABASE:
        await callback.answer(
            "Anime allaqachon o‘chirilgan.",
            show_alert=True,
        )
        return

    name = ANIME_DATABASE[anime_id].get("name", "Nomsiz")

    del ANIME_DATABASE[anime_id]
    save_data()

    await callback.message.edit_text(
        f"✅ <b>{name}</b> o‘chirildi.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="⬅️ Animelar ro‘yxati",
                        callback_data="back_admin_animes",
                    )
                ]
            ]
        ),
    )

    await callback.answer("O‘chirildi.")


@dp.callback_query(F.data.startswith("cancel_delete:"))
async def cancel_delete_anime(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer(
            "⛔ Admin huquqi yo‘q.",
            show_alert=True,
        )
        return

    await callback.message.edit_text(
        "❌ O‘chirish bekor qilindi.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="⬅️ Animelar ro‘yxati",
                        callback_data="back_admin_animes",
                    )
                ]
            ]
        ),
    )

    await callback.answer()


# ============================================================
# 23. INLINE: HAMMASINI O'CHIRISH
# ============================================================

@dp.callback_query(F.data == "confirm_clear_all")
async def confirm_clear_all(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer(
            "⛔ Admin huquqi yo‘q.",
            show_alert=True,
        )
        return

    ANIME_DATABASE.clear()
    save_data()

    await callback.message.edit_text(
        "✅ <b>Barcha anime ma’lumotlari o‘chirildi.</b>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="⬅️ Admin panel",
                        callback_data="back_admin",
                    )
                ]
            ]
        ),
    )

    await callback.answer("Barcha ma'lumotlar o‘chirildi.")


@dp.callback_query(F.data == "cancel_clear_all")
async def cancel_clear_all(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer(
            "⛔ Admin huquqi yo‘q.",
            show_alert=True,
        )
        return

    await callback.message.edit_text(
        "❌ O‘chirish bekor qilindi.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="⬅️ Admin panel",
                        callback_data="back_admin",
                    )
                ]
            ]
        ),
    )

    await callback.answer()


# ============================================================
# 24. INLINE: ORQAGA
# ============================================================

@dp.callback_query(F.data == "back_main")
async def back_main_callback(callback: CallbackQuery, state: FSMContext):
    await state.clear()

    try:
        await callback.message.edit_text(
            "✨ <b>Anime Bot</b>\n\n"
            "🎌 Kerakli bo‘limni tanlang:",
            reply_markup=main_keyboard(),
        )
    except Exception:
        await callback.message.answer(
            "✨ <b>Anime Bot</b>\n\n"
            "🎌 Kerakli bo‘limni tanlang:",
            reply_markup=main_keyboard(),
        )

    await callback.answer()


@dp.callback_query(F.data == "back_admin")
async def back_admin_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer(
            "⛔ Admin huquqi yo‘q.",
            show_alert=True,
        )
        return

    await state.clear()

    try:
        await callback.message.edit_text(
            "👨‍💻 <b>Admin panel</b>\n\n"
            "⚙️ Kerakli amalni tanlang:",
            reply_markup=admin_keyboard(),
        )
    except Exception:
        await callback.message.answer(
            "👨‍💻 <b>Admin panel</b>\n\n"
            "⚙️ Kerakli amalni tanlang:",
            reply_markup=admin_keyboard(),
        )

    await callback.answer()


@dp.callback_query(F.data == "back_admin_animes")
async def back_admin_animes_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer(
            "⛔ Admin huquqi yo‘q.",
            show_alert=True,
        )
        return

    if not any(not is_subscription_channel_key(k) for k in ANIME_DATABASE):
        await callback.message.edit_text(
            "📭 Anime mavjud emas."
        )
        await callback.answer()
        return

    await callback.message.edit_text(
        "📁 <b>Animelarni boshqarish</b>",
        reply_markup=admin_anime_list_keyboard(),
    )

    await callback.answer()


# ============================================================
# 25. INLINE: ADMIN QISM QO'SHISH TUGMASI
# ============================================================

def next_episode_number(episodes: dict[str, str]) -> int:
    nums = [int(k) for k in episodes if str(k).isdigit()]
    return max(nums) + 1 if nums else 1


def episodes_done_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Tugatdim", callback_data="ep_done")]
        ]
    )


@dp.callback_query(F.data == "admin_add_episode")
async def admin_add_episode_callback(
    callback: CallbackQuery,
    state: FSMContext,
):
    """Qism qo'shish: animeni tugmadan tanlash."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi yo‘q.", show_alert=True)
        return

    await state.clear()

    builder = InlineKeyboardBuilder()
    count = 0
    for anime_id, anime in ANIME_DATABASE.items():
        if is_subscription_channel_key(anime_id) or not isinstance(anime, dict):
            continue
        count += 1
        builder.button(
            text=f"🎬 {str(anime.get('name', 'Nomsiz'))[:30]} "
                 f"({episode_count(anime)})",
            callback_data=f"ep_add:{anime_id}",
        )
    builder.adjust(1)
    builder.row(
        InlineKeyboardButton(text="⬅️ Admin panel", callback_data="back_admin")
    )

    await callback.message.edit_text(
        "➕ <b>Qism qo‘shish</b>\n\n"
        + ("Qaysi animega qism qo‘shamiz?" if count else "📭 Avval anime yarating."),
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


async def start_collecting(
    callback: CallbackQuery,
    state: FSMContext,
    anime_id: str,
    season: str,
) -> None:
    anime = get_anime(anime_id) or {}
    episodes = get_seasons(anime).get(season, {})

    await state.clear()
    await state.set_state(AddEpisodeGroup.collecting)
    await state.update_data(anime_id=anime_id, season=season)

    await callback.message.answer(
        f"🎬 <b>{anime.get('name', 'Nomsiz')}</b>  •  📂 <b>{season_label(anime, season)}</b>\n\n"
        "📥 Videolarni <b>ketma-ket</b> yuboring (bir nechtasini birdan ham mumkin).\n"
        f"🔢 Qism raqami avtomatik qo‘yiladi (keyingisi: <b>{next_episode_number(episodes)}</b>).\n\n"
        "💡 Aniq raqam kerak bo‘lsa, videoning izohiga (caption) raqamni yozing, "
        "masalan: <code>5</code>. Shu raqamli qism bo‘lsa, almashtiriladi.\n\n"
        "Tugatgach <b>✅ Tugatdim</b> ni bosing.",
        reply_markup=episodes_done_keyboard(),
    )


@dp.callback_query(F.data.startswith("ep_add:"))
async def ep_add_callback(callback: CallbackQuery, state: FSMContext):
    """Anime tanlandi: qaysi fasl/bo'limga qo'shishni so'raydi."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi yo‘q.", show_alert=True)
        return

    anime_id = callback.data.split(":", 1)[1]
    anime = get_anime(anime_id)
    if not anime or is_subscription_channel_key(anime_id) or not isinstance(anime, dict):
        await callback.answer("Anime topilmadi.", show_alert=True)
        return

    seasons = sorted_seasons(anime)

    # Hali qism yo'q bo'lsa, savolsiz 1-faslga
    if episode_count(anime) == 0:
        await start_collecting(callback, state, anime_id, seasons[0][0])
        await callback.answer()
        return

    numbers = season_numbers(anime)
    new_season = (max(numbers) + 1) if numbers else 1

    builder = InlineKeyboardBuilder()
    for key, eps in seasons:
        builder.button(
            text=f"📂 {season_label(anime, key)}  ({len(eps)} qism)",
            callback_data=f"ep_season:{anime_id}:{key}",
        )
    for number in numbers:
        part_nums = [parse_key(k)[1] for k in get_seasons(anime) if parse_key(k)[0] == number]
        next_part = max(part_nums) + 1
        builder.button(
            text=f"➕ {number}-faslga yangi bo‘lim ({next_part}-bo‘lim)",
            callback_data=f"ep_season:{anime_id}:{make_key(number, next_part)}",
        )
    builder.button(
        text=f"🆕 Yangi fasl ({new_season}-fasl)",
        callback_data=f"ep_season:{anime_id}:{make_key(new_season)}",
    )
    builder.adjust(1)
    builder.row(
        InlineKeyboardButton(text="⬅️ Admin panel", callback_data="back_admin")
    )

    await state.clear()
    await callback.message.answer(
        f"🎬 <b>{anime.get('name', 'Nomsiz')}</b>\n\n"
        "Qaysi fasl/bo‘limga qism qo‘shamiz?",
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("ep_season:"))
async def ep_season_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi yo‘q.", show_alert=True)
        return

    parts = callback.data.split(":", 2)
    if len(parts) != 3 or not re.fullmatch(r"\d{1,3}(\.\d{1,3})?", parts[2]):
        await callback.answer("Noto‘g‘ri tugma.", show_alert=True)
        return

    _, anime_id, raw_key = parts
    season_num, part_num = parse_key(raw_key)
    if season_num <= 0 or part_num <= 0:
        await callback.answer("Noto‘g‘ri tugma.", show_alert=True)
        return

    anime = get_anime(anime_id)
    if not anime or is_subscription_channel_key(anime_id) or not isinstance(anime, dict):
        await callback.answer("Anime topilmadi.", show_alert=True)
        return

    await start_collecting(callback, state, anime_id, make_key(season_num, part_num))
    await callback.answer()


@dp.message(AddEpisodeGroup.collecting, F.video)
async def ep_collect_video(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    data = await state.get_data()
    anime = get_anime(data.get("anime_id", ""))
    season = str(data.get("season", "1"))
    if not anime:
        await state.clear()
        await message.answer("❌ Anime topilmadi.", reply_markup=admin_keyboard())
        return

    # Raqam hisoblash va yozish orasida await yo'q — parallel xabarlarda ham to'qnashmaydi.
    episodes = get_seasons(anime).setdefault(season, {})
    match = re.match(r"^\s*(\d{1,4})", message.caption or "")
    if match and int(match.group(1)) > 0:
        number = int(match.group(1))
    else:
        number = next_episode_number(episodes)
    replaced = str(number) in episodes
    episodes[str(number)] = message.video.file_id
    save_data()

    await message.answer(
        f"✅ <b>{season_label(anime, season)} {number}-qism</b> "
        + ("almashtirildi" if replaced else "saqlandi")
        + f"  •  fasldagi jami: {len(episodes)}",
        reply_markup=episodes_done_keyboard(),
    )


@dp.message(AddEpisodeGroup.collecting)
async def ep_collect_wrong(message: Message):
    await message.answer(
        "❗ Iltimos, qismni <b>video</b> ko‘rinishida yuboring "
        "(fayl/document emas). Tugatgan bo‘lsangiz <b>✅ Tugatdim</b> ni bosing.",
        reply_markup=episodes_done_keyboard(),
    )


@dp.callback_query(F.data == "ep_done")
async def ep_done_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi yo‘q.", show_alert=True)
        return

    data = await state.get_data()
    anime = get_anime(data.get("anime_id", "")) or {}
    await state.clear()

    summary = "\n".join(
        f"📂 {season_label(anime, season_num)} — {len(eps)} qism"
        for season_num, eps in sorted_seasons(anime)
    ) if anime else ""

    await callback.message.answer(
        "✅ <b>Tayyor!</b>\n\n"
        f"🎬 {anime.get('name', 'Anime')}\n{summary}",
        reply_markup=admin_keyboard(),
    )
    await callback.answer()


# ============================================================
# 26. NO ACTION
# ============================================================

@dp.callback_query(F.data == "no_action")
async def no_action_callback(callback: CallbackQuery):
    await callback.answer(
        "Bu tugma hozircha ishlamaydi.",
        show_alert=True,
    )


# ============================================================
# 27. ADMIN REPLY BUTTON: BOSH MENYU
# ============================================================

@dp.message(F.text == "⬅️ Bosh menyu")
async def back_main_message(message: Message, state: FSMContext):
    await state.clear()

    await message.answer(
        "🏠 <b>Bosh menyu</b>",
        reply_markup=main_keyboard(),
    )


# ============================================================
# 28. ZAMONAVIY INLINE MENYU CALLBACKLARI
# ============================================================

@dp.callback_query(F.data == "menu_watch")
async def menu_watch_callback(callback: CallbackQuery, state: FSMContext):
    if not await require_subscription_callback(callback):
        return
    await state.clear()

    if not any(not is_subscription_channel_key(k) for k in ANIME_DATABASE):
        await callback.answer("Hozircha anime yuklanmagan.", show_alert=True)
        return

    await state.set_state(UserSearchGroup.waiting_for_search)
    await callback.message.edit_text(
        "🔎 <b>Anime qidirish</b>\n\n"
        "Anime nomi yoki ID raqamini yuboring:\n"
        "Masalan: <code>Naruto</code> yoki <code>101</code>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🏠 Bosh menyu",
                        callback_data="back_main",
                    )
                ]
            ]
        ),
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_info")
async def menu_info_callback(callback: CallbackQuery, state: FSMContext):
    if not await require_subscription_callback(callback):
        return
    await state.clear()

    if not any(not is_subscription_channel_key(k) for k in ANIME_DATABASE):
        await callback.answer("Hozircha anime yuklanmagan.", show_alert=True)
        return

    await state.set_state(UserSearchGroup.waiting_for_info)
    await callback.message.edit_text(
        "ℹ️ <b>Anime ma’lumotlari</b>\n\n"
        "Anime nomi yoki ID raqamini yuboring:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🏠 Bosh menyu",
                        callback_data="back_main",
                    )
                ]
            ]
        ),
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_all")
async def menu_all_callback(callback: CallbackQuery):
    if not await require_subscription_callback(callback):
        return
    if not any(not is_subscription_channel_key(k) for k in ANIME_DATABASE):
        await callback.answer("Hozircha anime yuklanmagan.", show_alert=True)
        return

    builder = InlineKeyboardBuilder()
    lines = ["📊 <b>Yuklangan animelar</b>\n"]
    base_link = await get_channel_link()

    for anime_id, anime in ANIME_DATABASE.items():
        if is_subscription_channel_key(anime_id) or not isinstance(anime, dict):
            continue
        name = str(anime.get("name", "Nomsiz"))
        count = episode_count(anime)
        lines.append(f"🎬 <b>{html.escape(name)}</b>  •  📺 {count} qism\n")
        url = anime_channel_url(anime, base_link)
        if url:
            builder.button(text=f"🎬 {name[:24]}", url=url)
        else:
            builder.button(text=f"🎬 {name[:24]}", callback_data=f"show_eps:{anime_id}")

    if base_link:
        lines.append("👇 Animeni ochish uchun nomini bosing — kanalimizga o‘tasiz.")

    builder.adjust(1)
    builder.row(
        InlineKeyboardButton(
            text="🏠 Bosh menyu",
            callback_data="back_main",
        )
    )

    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_admin")
async def menu_admin_callback(callback: CallbackQuery, state: FSMContext):
    if is_admin(callback.from_user.id):
        await state.clear()
        await callback.message.edit_text(
            "👨‍💻 <b>Admin panel</b>\n\n"
            "⚙️ Kerakli amalni tanlang:",
            reply_markup=admin_keyboard(),
        )
        await callback.answer()
        return

    await state.clear()
    await state.set_state(AdminGroup.waiting_for_password)

    await callback.message.edit_text(
        "🔐 <b>Admin panel</b>\n\n"
        "Kirish uchun admin parolini yuboring.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🏠 Bekor qilish",
                        callback_data="back_main",
                    )
                ]
            ]
        ),
    )
    await callback.answer()


def next_anime_id() -> str:
    nums = [int(k) for k in ANIME_DATABASE if str(k).isdigit()]
    return str(max(nums) + 1 if nums else 1)


def create_anime_record(name: str, photo_id: str) -> str:
    anime_id = next_anime_id()
    ANIME_DATABASE[anime_id] = {
        "name": name,
        "photo": photo_id,
        "seasons": {"1": {}},
    }
    save_data()
    return anime_id


def anime_created_keyboard(anime_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ Qism qo‘shish",
                    callback_data=f"ep_add:{anime_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ Admin panel",
                    callback_data="back_admin",
                )
            ],
        ]
    )


@dp.callback_query(F.data == "admin_create_anime")
async def admin_create_anime_callback(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    await state.clear()
    await state.set_state(NewAnimeGroup.waiting_for_post)

    await callback.message.edit_text(
        "🆕 <b>Yangi anime yaratish</b>\n\n"
        "🖼 Anime <b>rasmini</b> yuboring, rasm <b>izohiga (caption)</b> "
        "anime nomini yozing.\n\n"
        "ID avtomatik beriladi.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="⬅️ Admin panel",
                        callback_data="back_admin",
                    )
                ]
            ]
        ),
    )
    await callback.answer()


@dp.message(NewAnimeGroup.waiting_for_post, F.photo)
async def new_anime_post(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    photo_id = message.photo[-1].file_id
    name = (message.caption or "").strip()

    if not name:
        await state.update_data(photo_id=photo_id)
        await state.set_state(NewAnimeGroup.waiting_for_quick_name)
        await message.answer("📝 Rasm olindi. Endi <b>anime nomini</b> yozing:")
        return

    anime_id = create_anime_record(name, photo_id)
    await ask_type(message, state, anime_id)


@dp.message(NewAnimeGroup.waiting_for_quick_name)
async def new_anime_quick_name(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    name = (message.text or "").strip()
    if not name:
        await message.answer("❗ Anime nomini matn ko‘rinishida yozing.")
        return

    data = await state.get_data()
    anime_id = create_anime_record(name, data["photo_id"])
    await ask_type(message, state, anime_id)


def anime_type_keyboard(anime_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💎 Premium", callback_data=f"atype:{anime_id}:prem")],
            [InlineKeyboardButton(text="🆓 Oddiy", callback_data=f"atype:{anime_id}:reg")],
        ]
    )


async def ask_type(message: Message, state: FSMContext, anime_id: str) -> None:
    anime = get_anime(anime_id) or {}
    await state.clear()
    await state.set_state(NewAnimeGroup.waiting_for_type)
    await state.update_data(anime_id=anime_id)
    await message.answer(
        f"✅ <b>{esc(str(anime.get('name', 'Anime')))}</b> yaratildi!  🆔 <code>{anime_id}</code>\n\n"
        "Bu anime qaysi turda?\n\n"
        "💎 <b>Premium</b> — faqat premium olgan foydalanuvchilar ko‘radi\n"
        "🆓 <b>Oddiy</b> — hamma ko‘radi",
        reply_markup=anime_type_keyboard(anime_id),
    )


@dp.callback_query(F.data.startswith("atype:"))
async def anime_type_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi yo‘q.", show_alert=True)
        return

    parts = callback.data.rsplit(":", 1)
    if len(parts) != 2 or parts[1] not in {"prem", "reg"}:
        await callback.answer("Noto‘g‘ri tugma.", show_alert=True)
        return

    anime_id = parts[0].split(":", 1)[1]
    anime = get_anime(anime_id)
    if not anime or is_subscription_channel_key(anime_id) or not isinstance(anime, dict):
        await state.clear()
        await callback.answer("Anime topilmadi.", show_alert=True)
        return

    anime["premium"] = parts[1] == "prem"
    save_data()
    await callback.answer("💎 Premium" if anime["premium"] else "🆓 Oddiy")
    await ask_info(callback.message, state, anime_id, chain=True)


@dp.message(NewAnimeGroup.waiting_for_type)
async def anime_type_wrong(message: Message):
    await message.answer("☝️ Yuqoridagi tugmalardan birini tanlang: Premium yoki Oddiy.")


@dp.message(NewAnimeGroup.waiting_for_post)
async def new_anime_post_wrong(message: Message):
    await message.answer(
        "❗ Iltimos, anime <b>rasmini</b> yuboring (izohiga nomini yozing)."
    )


# ---------- ANIME MA'LUMOTLARI (bitta xabarda) ----------

INFO_KEYS = {
    "nomi": "name", "nom": "name",
    "qismi": "total", "qismlar": "total", "qism": "total",
    "davlati": "country", "davlat": "country",
    "tili": "language", "til": "language",
    "yili": "year", "yil": "year",
    "janri": "genre", "janr": "genre",
    "ovoz": "voice", "ovozi": "voice", "ovoz bergan": "voice",
}


def parse_anime_info(text: str) -> dict[str, Any]:
    """'Davlati: Yaponiya' kabi qatorlarni o'qiydi (oldidagi emoji e'tiborga olinmaydi).

    Bo'sh qiymat — o'zgartirilmaydi, '-' — tozalanadi.
    """
    result: dict[str, Any] = {}
    for raw_line in text.splitlines():
        match = re.match(r"^[^\w]*([A-Za-zʻ’'‘` ]+?)\s*[:=]\s*(.*)$", raw_line.strip())
        if not match:
            continue
        key_text = re.sub(r"[ʻ’‘`']", "", match.group(1).lower()).strip()
        field = INFO_KEYS.get(key_text)
        if not field:
            continue
        value = match.group(2).strip()
        if not value:
            continue
        if value == "-":
            result[field] = 0 if field == "total" else ""
            continue

        if field == "total":
            pair = re.search(r"(\d+)\s*/\s*(\d+)", value)
            single = re.search(r"\d+", value)
            if pair:
                result[field] = int(pair.group(2))
            elif single:
                result[field] = int(single.group(0))
        elif field == "year":
            year = re.search(r"\d{4}", value)
            result[field] = year.group(0) if year else value[:20]
        elif field == "name":
            result[field] = value[:200]
        else:
            result[field] = value[:100]
    return result


def apply_anime_info(anime: dict[str, Any], info: dict[str, Any]) -> None:
    for field in ("country", "language", "genre", "voice", "year"):
        if field in info:
            anime[field] = info[field]
    if "total" in info:
        anime["total_episodes"] = int(info["total"])
    if info.get("name"):
        anime["name"] = info["name"]


def info_template(anime: dict[str, Any] | None) -> str:
    anime = anime or {}
    has_any = any(
        anime.get(k) for k in ("country", "language", "year", "genre", "voice", "total_episodes")
    )
    if not has_any:
        return (
            "Qismi: 13\n"
            "Davlati: Yaponiya\n"
            "Tili: O‘zbek tilda\n"
            "Yili: 2025\n"
            "Janri: Sarguzasht, Fentezi, Ekshn\n"
            "Ovoz: Anidonuz"
        )
    return (
        f"Qismi: {anime.get('total_episodes') or ''}\n"
        f"Davlati: {anime.get('country') or ''}\n"
        f"Tili: {anime.get('language') or ''}\n"
        f"Yili: {anime.get('year') or ''}\n"
        f"Janri: {anime.get('genre') or ''}\n"
        f"Ovoz: {anime.get('voice') or ''}"
    )


async def ask_info(message: Message, state: FSMContext, anime_id: str, chain: bool) -> None:
    anime = get_anime(anime_id) or {}
    await state.clear()
    await state.set_state(NewAnimeGroup.waiting_for_info)
    await state.update_data(anime_id=anime_id, chain=chain, step="info")

    prefix = (
        f"✅ <b>Anime yaratildi!</b>  🆔 <code>{anime_id}</code>\n\n" if chain else ""
    )
    await message.answer(
        f"{prefix}📝 <b>Anime ma’lumotlari</b>\n\n"
        "Hammasini <b>bitta xabarda</b> yuboring (kerak bo‘lmagan qatorni olib tashlang). "
        "Shablonni nusxalab o‘zgartiring:\n\n"
        f"<code>{esc(info_template(anime))}</code>\n\n"
        "💡 <b>Qismi</b> — jami qismlar soni (postda <i>13/13</i> bo‘lib chiqadi). "
        "Nomini ham o‘zgartirish uchun <code>Nomi: ...</code> qatorini qo‘shing. "
        "Biror maydonni tozalash uchun <code>-</code> yozing.",
        reply_markup=meta_skip_keyboard(chain),
    )


@dp.message(NewAnimeGroup.waiting_for_info)
async def anime_info_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    data = await state.get_data()
    anime_id = data.get("anime_id", "")
    chain = bool(data.get("chain"))
    anime = get_anime(anime_id)
    if not anime:
        await state.clear()
        await message.answer("❌ Anime topilmadi.", reply_markup=admin_keyboard())
        return

    info = parse_anime_info(message.text or "")
    if not info:
        await message.answer(
            "❗ Hech narsa taniy olmadim. Har qatorni <code>Davlati: Yaponiya</code> "
            "ko‘rinishida yozing (Qismi, Davlati, Tili, Yili, Janri, Ovoz)."
        )
        return

    apply_anime_info(anime, info)
    save_data()
    await finish_meta(message, state, anime_id, chain)


@dp.callback_query(F.data.startswith("info_edit:"))
async def info_edit_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi yo‘q.", show_alert=True)
        return

    anime_id = callback.data.split(":", 1)[1]
    anime = get_anime(anime_id)
    if not anime or not isinstance(anime, dict):
        await callback.answer("Anime topilmadi.", show_alert=True)
        return

    await callback.answer()
    await ask_info(callback.message, state, anime_id, chain=False)


# ---------- JANR VA OVOZ BERGAN ----------

def meta_skip_keyboard(chain: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⏭ O‘tkazib yuborish" if chain else "⬅️ Bekor qilish",
                    callback_data="meta_skip",
                )
            ]
        ]
    )


async def ask_genre(message: Message, state: FSMContext, anime_id: str, chain: bool) -> None:
    anime = get_anime(anime_id) or {}
    await state.clear()
    await state.set_state(NewAnimeGroup.waiting_for_genre)
    await state.update_data(anime_id=anime_id, chain=chain, step="genre")

    current = str(anime.get("genre", "") or "")
    hint = f"\nHozirgi: <b>{html.escape(current)}</b>\nTozalash uchun <code>-</code> yozing." if (current and not chain) else ""
    prefix = (
        f"✅ <b>Anime yaratildi!</b>  🆔 <code>{anime_id}</code>\n\n" if chain else ""
    )
    await message.answer(
        f"{prefix}🎭 <b>Janrni yozing</b>\n"
        "Masalan: <code>Sarguzasht, Fentezi, Ekshn</code>"
        f"{hint}",
        reply_markup=meta_skip_keyboard(chain),
    )


async def ask_voice(message: Message, state: FSMContext, anime_id: str, chain: bool) -> None:
    anime = get_anime(anime_id) or {}
    await state.clear()
    await state.set_state(NewAnimeGroup.waiting_for_voice)
    await state.update_data(anime_id=anime_id, chain=chain, step="voice")

    current = str(anime.get("voice", "") or "")
    hint = f"\nHozirgi: <b>{html.escape(current)}</b>\nTozalash uchun <code>-</code> yozing." if (current and not chain) else ""
    await message.answer(
        "🎙 <b>Kim ovoz bergan?</b>\n"
        "Masalan: <code>Anidonuz</code>"
        f"{hint}",
        reply_markup=meta_skip_keyboard(chain),
    )


async def finish_meta(message: Message, state: FSMContext, anime_id: str, chain: bool) -> None:
    anime = get_anime(anime_id) or {}
    await state.clear()
    if chain:
        await message.answer(
            "✅ <b>Anime tayyor!</b>\n\n"
            f"🎬 <b>{anime.get('name', 'Nomsiz')}</b>\n"
            f"🆔 ID: <code>{anime_id}</code>\n"
            f"{anime_meta_lines(anime)}",
            reply_markup=anime_created_keyboard(anime_id),
        )
    else:
        await message.answer(
            "✅ <b>Saqlandi.</b>\n\n" + anime_meta_lines(anime),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="⬅️ Anime sahifasi",
                            callback_data=f"admin_eps:{anime_id}",
                        )
                    ]
                ]
            ),
        )


@dp.message(NewAnimeGroup.waiting_for_genre)
async def meta_genre_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    data = await state.get_data()
    anime_id = data.get("anime_id", "")
    chain = bool(data.get("chain"))
    anime = get_anime(anime_id)
    if not anime:
        await state.clear()
        await message.answer("❌ Anime topilmadi.", reply_markup=admin_keyboard())
        return

    text = (message.text or "").strip()
    if not text:
        await message.answer("❗ Janrni matn ko‘rinishida yozing.")
        return

    anime["genre"] = "" if text == "-" else text[:200]
    save_data()

    if chain:
        await ask_voice(message, state, anime_id, chain=True)
    else:
        await finish_meta(message, state, anime_id, chain=False)


@dp.message(NewAnimeGroup.waiting_for_voice)
async def meta_voice_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    data = await state.get_data()
    anime_id = data.get("anime_id", "")
    chain = bool(data.get("chain"))
    anime = get_anime(anime_id)
    if not anime:
        await state.clear()
        await message.answer("❌ Anime topilmadi.", reply_markup=admin_keyboard())
        return

    text = (message.text or "").strip()
    if not text:
        await message.answer("❗ Ovoz bergan nomini matn ko‘rinishida yozing.")
        return

    anime["voice"] = "" if text == "-" else text[:200]
    save_data()
    await finish_meta(message, state, anime_id, chain)


@dp.callback_query(F.data == "meta_skip")
async def meta_skip_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi yo‘q.", show_alert=True)
        return

    data = await state.get_data()
    anime_id = data.get("anime_id", "")
    chain = bool(data.get("chain"))
    step = data.get("step")

    if not anime_id or not get_anime(anime_id):
        await state.clear()
        await callback.message.answer("Admin panel:", reply_markup=admin_keyboard())
        await callback.answer()
        return

    await callback.answer()
    if chain and step == "genre":
        await ask_voice(callback.message, state, anime_id, chain=True)
    elif chain:
        await finish_meta(callback.message, state, anime_id, chain=True)
    else:
        await state.clear()
        await callback.message.answer("❌ Bekor qilindi.", reply_markup=admin_keyboard())


@dp.callback_query(F.data.startswith("meta_edit:"))
async def meta_edit_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi yo‘q.", show_alert=True)
        return

    parts = callback.data.split(":", 2)
    if len(parts) != 3 or parts[2] not in {"genre", "voice"}:
        await callback.answer("Noto‘g‘ri tugma.", show_alert=True)
        return

    _, anime_id, field = parts
    anime = get_anime(anime_id)
    if not anime or not isinstance(anime, dict):
        await callback.answer("Anime topilmadi.", show_alert=True)
        return

    await callback.answer()
    if field == "genre":
        await ask_genre(callback.message, state, anime_id, chain=False)
    else:
        await ask_voice(callback.message, state, anime_id, chain=False)


@dp.callback_query(F.data == "admin_manage")
async def admin_manage_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    if not any(not is_subscription_channel_key(k) for k in ANIME_DATABASE):
        await callback.answer("Anime mavjud emas.", show_alert=True)
        return

    await callback.message.edit_text(
        "📁 <b>Animelarni boshqarish</b>\n\n"
        "🎬 — qismlarni ko‘rish\n"
        "🗑 — animeni o‘chirish",
        reply_markup=admin_anime_list_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_clear")
async def admin_clear_callback(callback: CallbackQuery):
    """Admin nimani o‘chirishni tanlaydi."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    anime_items = [
        (anime_id, anime)
        for anime_id, anime in ANIME_DATABASE.items()
        if not is_subscription_channel_key(anime_id)
    ]

    builder = InlineKeyboardBuilder()

    # Admin qo‘shgan animelar nomi alohida inline tugma bo‘lib chiqadi.
    for anime_id, anime in anime_items:
        name = str(anime.get("name", "Nomsiz"))
        builder.row(
            InlineKeyboardButton(
                text=f"🗑 {name[:45]}",
                callback_data=f"clear_anime:{anime_id}",
            )
        )

    # Obuna kanallarini ham alohida boshqarish.
    if get_channels():
        builder.row(
            InlineKeyboardButton(
                text="📢 Obuna kanallarini o‘chirish",
                callback_data="clear_channels",
            )
        )

    # Faqat kerak bo‘lsa, hammasini o‘chirish tugmasi.
    if anime_items or get_channels():
        builder.row(
            InlineKeyboardButton(
                text="⚠️ Hammasini o‘chirish",
                callback_data="confirm_clear_all",
            )
        )

    builder.row(
        InlineKeyboardButton(
            text="⬅️ Admin panel",
            callback_data="back_admin",
        )
    )

    if anime_items:
        text = (
            "🗑 <b>Ma’lumotlarni o‘chirish</b>\n\n"
            "Qaysi animeni o‘chirmoqchisiz?\n"
            "👇 Anime nomini bosing:"
        )
    elif get_channels():
        text = (
            "🗑 <b>Ma’lumotlarni o‘chirish</b>\n\n"
            "Hozircha anime yo‘q.\n"
            "📢 Obuna kanallarini boshqarishingiz mumkin."
        )
    else:
        text = (
            "🗑 <b>Ma’lumotlarni o‘chirish</b>\n\n"
            "O‘chirish uchun ma’lumot mavjud emas."
        )

    await callback.message.edit_text(
        text,
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("clear_anime:"))
async def clear_anime_callback(callback: CallbackQuery):
    """Tanlangan anime uchun tasdiqlash oynasi."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    anime_id = callback.data.split(":", 1)[1]
    anime = ANIME_DATABASE.get(anime_id)

    if not anime or is_subscription_channel_key(anime_id):
        await callback.answer("❌ Anime topilmadi.", show_alert=True)
        return

    name = str(anime.get("name", "Nomsiz"))
    episodes = episode_count(anime)

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🗑 Ha, «{name[:28]}»ni o‘chirish",
                    callback_data=f"confirm_clear_anime:{anime_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ Orqaga",
                    callback_data="admin_clear",
                )
            ],
        ]
    )

    await callback.message.edit_text(
        "⚠️ <b>O‘chirishni tasdiqlang</b>\n\n"
        f"🎬 <b>{name}</b>\n"
        f"🆔 <code>{anime_id}</code>\n"
        f"📺 {episodes} ta qism\n\n"
        "Bu anime bilan birga <b>nomi, rasmi va barcha qismlari</b> "
        "o‘chiriladi.",
        reply_markup=keyboard,
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("confirm_clear_anime:"))
async def confirm_clear_anime_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    anime_id = callback.data.split(":", 1)[1]
    anime = ANIME_DATABASE.get(anime_id)

    if not anime or is_subscription_channel_key(anime_id):
        await callback.answer("❌ Anime topilmadi.", show_alert=True)
        return

    name = str(anime.get("name", "Nomsiz"))

    # Tanlangan anime butunlay o‘chadi: ID, nom, rasm va qismlar.
    del ANIME_DATABASE[anime_id]
    save_data()

    await callback.message.edit_text(
        f"✅ <b>{name}</b> o‘chirildi.\n\n"
        "🗑 Anime nomi, rasmi va barcha qismlari olib tashlandi.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🗑 Yana ma’lumot o‘chirish",
                        callback_data="admin_clear",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="⬅️ Admin panel",
                        callback_data="back_admin",
                    )
                ],
            ]
        ),
    )
    await callback.answer("Anime o‘chirildi ✅")


@dp.callback_query(F.data == "clear_channels")
async def clear_channels_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    await callback.message.edit_text(
        "⚠️ <b>Obuna kanallarini o‘chirish</b>\n\n"
        "Barcha majburiy obuna kanallari o‘chiriladi.\n"
        "Tasdiqlaysizmi?",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🗑 Ha, kanallarni o‘chirish",
                        callback_data="confirm_clear_channels",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="⬅️ Orqaga",
                        callback_data="admin_clear",
                    )
                ],
            ]
        ),
    )
    await callback.answer()


@dp.callback_query(F.data == "confirm_clear_channels")
async def confirm_clear_channels_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    if SUBSCRIPTION_KEY in ANIME_DATABASE:
        del ANIME_DATABASE[SUBSCRIPTION_KEY]
        save_data()

    await callback.message.edit_text(
        "✅ <b>Barcha majburiy obuna kanallari o‘chirildi.</b>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🗑 Ma’lumotlarni o‘chirish",
                        callback_data="admin_clear",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="⬅️ Admin panel",
                        callback_data="back_admin",
                    )
                ],
            ]
        ),
    )
    await callback.answer("Kanallar o‘chirildi ✅")


@dp.callback_query(F.data == "admin_password")
async def admin_password_callback(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    await state.clear()
    await state.set_state(AdminGroup.waiting_for_new_password)

    await callback.message.edit_text(
        "🔑 <b>Yangi admin paroli</b>\n\n"
        "Yangi parolni yuboring.\n"
        "Kamida 4 ta belgi bo‘lsin.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="⬅️ Admin panel",
                        callback_data="back_admin",
                    )
                ]
            ]
        ),
    )
    await callback.answer()


# ============================================================
# 28.1 ADMIN: KANALGA POST ("YUKLAB OLISH" TUGMASI BILAN)
# ============================================================

def back_admin_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Admin panel", callback_data="back_admin")]
        ]
    )


@dp.callback_query(F.data == "admin_post")
async def admin_post_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    await state.clear()

    builder = InlineKeyboardBuilder()
    count = 0
    for anime_id, anime in ANIME_DATABASE.items():
        if is_subscription_channel_key(anime_id):
            continue
        count += 1
        builder.button(
            text=f"🎬 {str(anime.get('name', 'Nomsiz'))[:35]}",
            callback_data=f"post_pick:{anime_id}",
        )
    builder.adjust(1)
    builder.row(
        InlineKeyboardButton(
            text="⚙️ Post kanalini sozlash",
            callback_data="post_channel_set",
        )
    )
    builder.row(
        InlineKeyboardButton(text="⬅️ Admin panel", callback_data="back_admin")
    )

    channel_text = f"<code>{POST_CHANNEL}</code>" if POST_CHANNEL else "o‘rnatilmagan"
    await callback.message.edit_text(
        "📣 <b>Kanalga post</b>\n\n"
        f"📢 Post kanali: {channel_text}\n\n"
        + ("Qaysi anime uchun post tayyorlaymiz?" if count else "📭 Avval anime yarating."),
        reply_markup=builder.as_markup(),
    )
    await callback.answer()


@dp.callback_query(F.data == "post_channel_set")
async def post_channel_set_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    await state.clear()
    await state.set_state(AdminGroup.waiting_for_post_channel)
    await callback.message.edit_text(
        "⚙️ <b>Post kanali</b>\n\n"
        "Anime postlari yuboriladigan kanalni yuboring "
        "(<b>@username</b> yoki <b>-100...</b> ID).\n\n"
        "⚠️ Bot shu kanalda <b>admin</b> bo‘lishi va xabar yubora olishi kerak.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Orqaga", callback_data="admin_post")]
            ]
        ),
    )
    await callback.answer()


@dp.message(AdminGroup.waiting_for_post_channel)
async def post_channel_input(message: Message, state: FSMContext):
    global POST_CHANNEL, POST_CHANNEL_LINK

    if not is_admin(message.from_user.id):
        await state.clear()
        return

    value = normalize_channel_input(message.text or "")
    if not value:
        await message.answer("❗ Kanal @username yoki ID yuboring.")
        return

    try:
        chat = await bot.get_chat(value)
        me = await bot.get_me()
        member = await bot.get_chat_member(chat.id, me.id)
        if member.status not in {"administrator", "creator"}:
            raise RuntimeError("Bot kanalda admin emas")
    except Exception as e:
        await message.answer(
            "❌ Kanal topilmadi yoki bot u yerda admin emas.\n"
            "Botni kanalga admin qiling va qayta yuboring.\n\n"
            f"<code>{str(e)[:200]}</code>"
        )
        return

    POST_CHANNEL = str(chat.id)
    POST_CHANNEL_LINK = ""
    save_data()
    await get_channel_link()
    await state.clear()
    await message.answer(
        f"✅ Post kanali saqlandi: <b>{getattr(chat, 'title', POST_CHANNEL)}</b>",
        reply_markup=back_admin_markup(),
    )


@dp.callback_query(F.data.startswith("post_pick:"))
async def post_pick_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    anime_id = callback.data.split(":", 1)[1]
    anime = get_anime(anime_id)
    if not anime or is_subscription_channel_key(anime_id):
        await callback.answer("Anime topilmadi.", show_alert=True)
        return

    if not VALID_PAYLOAD_RE.match(anime_id):
        await callback.answer(
            "Bu anime ID sida ruxsat etilmagan belgi bor. "
            "ID faqat lotin harf, raqam, _ va - dan iborat bo‘lsin.",
            show_alert=True,
        )
        return

    rows = []
    if POST_CHANNEL:
        rows.append([
            InlineKeyboardButton(
                text="📤 Kanalga yuborish",
                callback_data=f"post_send:{anime_id}",
            )
        ])
    rows.append([
        InlineKeyboardButton(
            text="👁 Menga yuborish (ko‘rish)",
            callback_data=f"post_preview:{anime_id}",
        )
    ])
    rows.append([InlineKeyboardButton(text="⬅️ Orqaga", callback_data="admin_post")])

    link = await anime_deeplink(anime_id)
    await callback.message.edit_text(
        f"📣 <b>{anime.get('name', 'Nomsiz')}</b>\n\n"
        "Kanal postidagi <b>Yuklab Olish</b> tugmasi quyidagi linkni ochadi:\n"
        f"<code>{link}</code>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("post_preview:"))
async def post_preview_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    anime_id = callback.data.split(":", 1)[1]
    if not get_anime(anime_id):
        await callback.answer("Anime topilmadi.", show_alert=True)
        return

    try:
        await send_channel_post(callback.message.chat.id, anime_id)
        await callback.answer("Post yuborildi 👇")
    except Exception as e:
        await callback.answer(f"Xato: {str(e)[:150]}", show_alert=True)


@dp.callback_query(F.data.startswith("post_send:"))
async def post_send_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    anime_id = callback.data.split(":", 1)[1]
    if not get_anime(anime_id):
        await callback.answer("Anime topilmadi.", show_alert=True)
        return

    if not POST_CHANNEL:
        await callback.answer("Avval post kanalini sozlang.", show_alert=True)
        return

    try:
        chat_id: Any = int(POST_CHANNEL) if POST_CHANNEL.lstrip("-").isdigit() else POST_CHANNEL
        await send_channel_post(chat_id, anime_id)
    except Exception as e:
        await callback.answer(
            f"Kanalga yuborilmadi: {str(e)[:150]}", show_alert=True
        )
        return

    await callback.answer("✅ Kanalga yuborildi!", show_alert=True)


# ============================================================
# 28.2 PREMIUM
# ============================================================

NUMBER_EMOJI = ["1️⃣", "2️⃣", "3️⃣"]


def fmt_price(value: int) -> str:
    return f"{int(value):,}".replace(",", " ")


def discounted_price(price: int) -> int:
    discount = int(PREMIUM.get("discount", 0) or 0)
    if discount <= 0:
        return int(price)
    return int(round(price * (100 - discount) / 100))


def normalize_admin_link(value: str) -> str:
    """@username, t.me/username yoki https link -> https://t.me/username"""
    value = value.strip()
    if value.startswith("@"):
        value = value[1:]
    match = re.match(r"^(?:https?://)?(?:t\.me|telegram\.me)/(.+)$", value, re.I)
    if match:
        return "https://t.me/" + match.group(1).strip("/")
    if re.fullmatch(r"[A-Za-z0-9_]{4,32}", value):
        return "https://t.me/" + value
    return ""


def admin_contact_url(prefill: str = "") -> str:
    link = str(PREMIUM.get("admin_link", "") or "")
    if link and prefill and re.fullmatch(r"https://t\.me/[A-Za-z0-9_]{4,32}", link):
        return f"{link}?text={quote(prefill)}"
    return link


def parse_premium_plans(text: str) -> list[dict[str, Any]] | None:
    """Har qatordan: 'nomi - narxi'. 1 dan 3 tagacha tarif."""
    plans: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        match = re.match(
            r"^(.+?)\s*[-–—:|=]\s*(\d[\d\s.,]*)\s*(?:so['‘’`ʻ]?m|sum|uzs)?\s*$",
            line,
            re.I,
        )
        if not match:
            return None
        price = int(re.sub(r"\D", "", match.group(2)) or 0)
        title = match.group(1).strip()[:30]
        if price <= 0 or not title:
            return None
        plans.append({"title": title, "price": price})
    if not 1 <= len(plans) <= 3:
        return None
    return plans


def premium_prices_text() -> str:
    plans = PREMIUM.get("plans", [])
    discount = int(PREMIUM.get("discount", 0) or 0)

    lines = ["💎 <b>Premium kanal</b>\n"]
    if not plans:
        lines.append("Narxlar hali kiritilmagan. Admin bilan bog‘laning.")
        return "\n".join(lines)

    lines.append("Premium obuna narxlari:\n")
    for i, plan in enumerate(plans):
        title = html.escape(str(plan["title"]))
        price = int(plan["price"])
        if discount > 0:
            lines.append(
                f"{NUMBER_EMOJI[i]} <b>{title}</b> — "
                f"<s>{fmt_price(price)}</s> ➜ <b>{fmt_price(discounted_price(price))}</b> so‘m"
            )
        else:
            lines.append(f"{NUMBER_EMOJI[i]} <b>{title}</b> — <b>{fmt_price(price)}</b> so‘m")

    if discount > 0:
        lines.append(f"\n🔥 Chegirma: <b>-{discount}%</b>")
    lines.append("\nSotib olish uchun tarifni tanlang 👇")
    return "\n".join(lines)


def premium_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for i, plan in enumerate(PREMIUM.get("plans", [])):
        builder.button(
            text=f"🛒 {plan['title']} — {fmt_price(discounted_price(plan['price']))} so‘m",
            callback_data=f"premium_buy:{i}",
        )
    builder.adjust(1)

    if PREMIUM.get("admin_link"):
        builder.row(
            InlineKeyboardButton(
                text="📞 Admin bilan bog‘lanish",
                url=admin_contact_url(CONTACT_PREFILL),
            )
        )
    builder.row(InlineKeyboardButton(text="🏠 Bosh menyu", callback_data="back_main"))
    return builder.as_markup()


@dp.callback_query(F.data == "menu_premium")
async def menu_premium_callback(callback: CallbackQuery, state: FSMContext):
    if not await require_subscription_callback(callback):
        return
    await state.clear()

    status = ""
    if not is_admin(callback.from_user.id) and is_premium_user(callback.from_user.id):
        status = f"✅ <b>Sizda premium faol</b> — {premium_until_text(callback.from_user.id)}\n\n"
    text = status + premium_prices_text()

    try:
        await callback.message.edit_text(text, reply_markup=premium_keyboard())
    except Exception:
        await callback.message.answer(text, reply_markup=premium_keyboard())
    await callback.answer()


@dp.callback_query(F.data.startswith("premium_buy:"))
async def premium_buy_callback(callback: CallbackQuery):
    if not await require_subscription_callback(callback):
        return

    try:
        index = int(callback.data.split(":", 1)[1])
        plan = PREMIUM.get("plans", [])[index]
    except (ValueError, IndexError):
        await callback.answer("Tarif topilmadi.", show_alert=True)
        return

    if not PREMIUM.get("admin_link"):
        await callback.answer(
            "Admin linki hali o‘rnatilmagan. Keyinroq urinib ko‘ring.",
            show_alert=True,
        )
        return

    price = discounted_price(plan["price"])
    prefill = (
        f"Salom! Premium olmoqchiman: "
        f"{plan['title']} — {fmt_price(price)} so‘m. "
        f"Mening ID raqamim: {callback.from_user.id}"
    )

    await callback.message.answer(
        "💎 <b>Premiumga qo‘shilish</b>\n\n"
        f"Tanlangan tarif: <b>{html.escape(str(plan['title']))}</b> — "
        f"<b>{fmt_price(price)}</b> so‘m\n\n"
        "To‘lov va premiumni yoqish uchun adminga yozing 👇",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="👤 Adminga yozish",
                        url=admin_contact_url(prefill),
                    )
                ],
                [InlineKeyboardButton(text="⬅️ Narxlar", callback_data="menu_premium")],
            ]
        ),
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_contact")
async def menu_contact_callback(callback: CallbackQuery):
    """Admin linki o'rnatilmagan bo'lsa shu tugma ishlaydi."""
    link = admin_contact_url(CONTACT_PREFILL)
    if not link:
        await callback.answer("Admin linki hali o‘rnatilmagan.", show_alert=True)
        return

    await callback.message.answer(
        "📞 Admin bilan bog‘lanish:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="👤 Adminga yozish", url=link)]]
        ),
    )
    await callback.answer()


# ---------- ADMIN: PREMIUM SOZLAMALARI ----------

def admin_premium_text() -> str:
    plans = PREMIUM.get("plans", [])
    discount = int(PREMIUM.get("discount", 0) or 0)
    link = PREMIUM.get("admin_link") or "o‘rnatilmagan"

    if plans:
        plan_lines = "\n".join(
            f"{NUMBER_EMOJI[i]} {html.escape(str(p['title']))} — {fmt_price(p['price'])} so‘m"
            for i, p in enumerate(plans)
        )
    else:
        plan_lines = "o‘rnatilmagan"

    return (
        "💎 <b>Premium sozlamalari</b>\n\n"
        f"💰 <b>Narxlar:</b>\n{plan_lines}\n\n"
        f"🏷 <b>Chegirma:</b> {discount}%\n"
        f"👤 <b>Admin linki:</b> {html.escape(str(link))}"
    )


def admin_premium_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💰 Narxlarni o‘rnatish", callback_data="premium_set_prices")],
            [InlineKeyboardButton(text="🏷 Chegirma", callback_data="premium_set_discount")],
            [InlineKeyboardButton(text="👤 Admin linki", callback_data="premium_set_admin")],
            [InlineKeyboardButton(text="👥 Premium foydalanuvchilar", callback_data="premium_users")],
            [InlineKeyboardButton(text="⬅️ Admin panel", callback_data="back_admin")],
        ]
    )


def premium_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Premium sozlamalari", callback_data="admin_premium")]
        ]
    )


def premium_users_text() -> str:
    now = time.time()
    active = [(u, e) for u, e in PREMIUM_USERS.items() if e == 0 or e > now]
    if active:
        lines = "\n".join(
            f"• <code>{u}</code> — {'muddatsiz' if e == 0 else datetime.fromtimestamp(e).strftime('%d.%m.%Y') + ' gacha'}"
            for u, e in active[:40]
        )
        if len(active) > 40:
            lines += f"\n... va yana {len(active) - 40} ta"
    else:
        lines = "hozircha yo‘q"
    return (
        "👥 <b>Premium foydalanuvchilar</b>\n\n"
        f"{lines}\n\n"
        "➕ <b>Berish:</b> <code>ID KUN</code>\n"
        "Masalan: <code>123456789 30</code> (30 kun)\n"
        "Muddatsiz: <code>123456789 0</code>\n"
        "➖ <b>Olib tashlash:</b> <code>-123456789</code>\n\n"
        "Bir nechta qatorni birdan yuborsa ham bo‘ladi.\n"
        "💡 Foydalanuvchi ID sini u premium tugmasini bosib adminga yozganda xabarda ko‘rasiz."
    )


@dp.callback_query(F.data == "premium_users")
async def premium_users_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    await state.clear()
    await state.set_state(AdminGroup.waiting_for_premium_user)
    await callback.message.edit_text(premium_users_text(), reply_markup=premium_back_keyboard())
    await callback.answer()


@dp.message(AdminGroup.waiting_for_premium_user)
async def premium_user_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    results: list[str] = []
    for raw in (message.text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        match_remove = re.fullmatch(r"-\s*(\d{5,15})", line)
        match_add = re.fullmatch(r"(\d{5,15})\s+(\d{1,4})", line)
        if match_remove:
            uid = match_remove.group(1)
            if PREMIUM_USERS.pop(uid, None) is not None:
                results.append(f"➖ {uid} — olib tashlandi")
            else:
                results.append(f"❓ {uid} — ro‘yxatda yo‘q")
        elif match_add:
            uid, days = match_add.group(1), int(match_add.group(2))
            exp = 0 if days == 0 else int(time.time() + days * 86400)
            PREMIUM_USERS[uid] = exp
            until = "muddatsiz" if exp == 0 else datetime.fromtimestamp(exp).strftime("%d.%m.%Y") + " gacha"
            note = ""
            try:
                await bot.send_message(
                    int(uid),
                    f"💎 <b>Sizga premium berildi!</b>\n\n⏳ {until}\n\nEndi premium animelarni ko‘rishingiz mumkin.",
                )
            except Exception:
                note = " (foydalanuvchiga xabar yuborilmadi — u botni ishga tushirmagan bo‘lishi mumkin)"
            results.append(f"➕ {uid} — {until}{note}")
        else:
            results.append(f"❗ Tushunmadim: {esc(line[:40])}")

    if not results:
        await message.answer("❗ Format: <code>ID KUN</code> yoki <code>-ID</code>")
        return

    save_data()
    await message.answer(
        "\n".join(results) + "\n\nYana yuborishingiz mumkin yoki orqaga qayting.",
        reply_markup=premium_back_keyboard(),
    )


@dp.callback_query(F.data == "admin_premium")
async def admin_premium_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    await state.clear()
    try:
        await callback.message.edit_text(
            admin_premium_text(), reply_markup=admin_premium_keyboard()
        )
    except Exception:
        await callback.message.answer(
            admin_premium_text(), reply_markup=admin_premium_keyboard()
        )
    await callback.answer()


@dp.callback_query(F.data == "premium_set_prices")
async def premium_set_prices_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    await state.clear()
    await state.set_state(AdminGroup.waiting_for_premium_prices)
    await callback.message.answer(
        "💰 <b>Premium narxlari</b>\n\n"
        "3 ta tarifni <b>bitta xabarda</b>, har birini yangi qatordan "
        "<code>nomi - narxi</code> ko‘rinishida yuboring:\n\n"
        "<code>1 oy - 30000\n3 oy - 80000\n12 oy - 250000</code>\n\n"
        "Narx so‘mda yoziladi. Bekor qilish: /cancel",
        reply_markup=premium_back_keyboard(),
    )
    await callback.answer()


@dp.message(AdminGroup.waiting_for_premium_prices)
async def premium_prices_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    plans = parse_premium_plans(message.text or "")
    if not plans:
        await message.answer(
            "❗ Format noto‘g‘ri. Har qatorga <code>nomi - narxi</code> yozing "
            "(1 tadan 3 tagacha tarif):\n\n"
            "<code>1 oy - 30000\n3 oy - 80000\n12 oy - 250000</code>"
        )
        return

    PREMIUM["plans"] = plans
    save_data()
    await state.clear()
    await message.answer(
        "✅ <b>Narxlar saqlandi.</b>\n\n" + admin_premium_text(),
        reply_markup=admin_premium_keyboard(),
    )


@dp.callback_query(F.data == "premium_set_discount")
async def premium_set_discount_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    await state.clear()
    await state.set_state(AdminGroup.waiting_for_premium_discount)
    await callback.message.answer(
        "🏷 <b>Premium chegirmasi</b>\n\n"
        "Chegirma foizini yuboring (0 dan 99 gacha). Masalan: <code>20</code>\n"
        "Chegirmani o‘chirish uchun <code>0</code> yozing.",
        reply_markup=premium_back_keyboard(),
    )
    await callback.answer()


@dp.message(AdminGroup.waiting_for_premium_discount)
async def premium_discount_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    raw = (message.text or "").strip().rstrip("%").strip()
    if not raw.isdigit() or not 0 <= int(raw) <= 99:
        await message.answer("❗ 0 dan 99 gacha son yuboring. Masalan: <code>20</code>")
        return

    PREMIUM["discount"] = int(raw)
    save_data()
    await state.clear()
    await message.answer(
        "✅ <b>Chegirma saqlandi.</b>\n\n" + admin_premium_text(),
        reply_markup=admin_premium_keyboard(),
    )


@dp.callback_query(F.data == "premium_set_admin")
async def premium_set_admin_callback(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Admin huquqi kerak.", show_alert=True)
        return

    await state.clear()
    await state.set_state(AdminGroup.waiting_for_premium_admin)
    await callback.message.answer(
        "👤 <b>Admin linki</b>\n\n"
        "Premium so‘rovlari yuboriladigan adminning username yoki linkini yuboring:\n"
        "<code>@admin_username</code>\n"
        "<code>https://t.me/admin_username</code>",
        reply_markup=premium_back_keyboard(),
    )
    await callback.answer()


@dp.message(AdminGroup.waiting_for_premium_admin)
async def premium_admin_input(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return

    link = normalize_admin_link(message.text or "")
    if not link:
        await message.answer(
            "❗ Link noto‘g‘ri. Masalan: <code>@admin_username</code> "
            "yoki <code>https://t.me/admin_username</code>"
        )
        return

    PREMIUM["admin_link"] = link
    save_data()
    await state.clear()
    await message.answer(
        "✅ <b>Admin linki saqlandi.</b>\n\n" + admin_premium_text(),
        reply_markup=admin_premium_keyboard(),
    )


# ============================================================
# 29. NOMA'LUM CALLBACK
# ============================================================

@dp.callback_query()
async def unknown_callback(callback: CallbackQuery):
    await callback.answer(
        "❗ Bu tugma uchun amal topilmadi.",
        show_alert=True,
    )


# ============================================================
# 29. NOMA'LUM XABAR
# ============================================================

@dp.message()
async def unknown_message(message: Message):
    if is_admin(message.from_user.id):
        await message.answer(
            "❓ Buyruqni tushunmadim.\n"
            "Menyudagi tugmalardan foydalaning.",
            reply_markup=admin_keyboard(),
        )
    else:
        await message.answer(
            "❓ Buyruqni tushunmadim.\n"
            "Menyudagi tugmalardan foydalaning.",
            reply_markup=main_keyboard(),
        )


# ============================================================
# 29.1 UMUMIY XATO USHLASH
# ============================================================

IGNORED_TELEGRAM_ERRORS = (
    "query is too old",
    "query id is invalid",
    "message is not modified",
)


@dp.error()
async def global_error_handler(event: ErrorEvent) -> bool:
    """Eski tugma bosilishi kabi zararsiz xatolarni jim o'tkazadi."""
    exc = event.exception

    if isinstance(exc, TelegramBadRequest):
        text = str(exc).lower()
        if any(part in text for part in IGNORED_TELEGRAM_ERRORS):
            return True

    if isinstance(exc, TelegramNetworkError):
        # Internet uzilishi: qisqa xabar, bot ishlashda davom etadi.
        print(f"Tarmoq uzilishi (o'tib ketadi): {str(exc)[:120]}")
        return True

    print("Kutilmagan xato:")
    traceback.print_exception(type(exc), exc, exc.__traceback__)
    return True


# ============================================================
# 30. ISHGA TUSHIRISH
# ============================================================

async def main():
    if not BOT_TOKEN:
        print("XATO: FPS.ms Environment Variables bo'limida BOT_TOKEN qiymatini kiriting.")
        return

    load_data()

    print("====================================")
    print("Anime bot ishga tushmoqda...")
    print("Inline keyboard: ON")
    print(f"Anime soni: {len(ANIME_DATABASE)}")
    print("====================================")

    try:
        # Tarmoq uzilsa bot qulamaydi, har 10 soniyada qayta urinadi.
        while True:
            try:
                # Bot o'chiq turganda to'planib qolgan eski bosishlarni tashlab yuboradi.
                await bot.delete_webhook(drop_pending_updates=True)
                await dp.start_polling(bot)
                break
            except TelegramNetworkError as e:
                print(f"Tarmoq xatosi (Telegramga ulanib bo'lmadi): {str(e)[:150]}")
                print("10 soniyadan keyin qayta uriniladi... (VPN/internetni tekshiring)")
                await asyncio.sleep(10)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())