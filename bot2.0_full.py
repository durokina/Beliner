import asyncio
import logging
import os
import random
import sqlite3
import time
from typing import Optional

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

# ==============================================================================
# 1. КОНФИГУРАЦИЯ (ТОКЕН, АДМИНЫ, МОДЕРЫ, КАНАЛ, ШАНСЫ, КОЭФЫ, КОМИССИИ, ПРАВИЛА)
# ==============================================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "bot.db")

ADMIN_IDS: set[int] = {8356284598}                # ID главных администраторов
MODER_IDS: set[int] = set()               # Дополнительные ID модераторов (плюс is_helper=1 в БД)

CHANNEL_USERNAME = "@channel"             # Для проверки подписки через get_chat_member
CHANNEL_URL = "https://t.me/BelinerChannel"
ADMIN_CONTACT = "@admin"
PAY_DETAILS = ""                          # Реквизиты для перевода при пополнении

REG_IMAGE = "reg.jpg"
MENU_IMAGE = "menu.jpeg"

# Финансы и рефералы
DEPOSIT_FEE_PCT = 5.0                     # Комиссия пополнения (5%)
MIN_WITHDRAWAL = 150.0                    # Минимальный вывод от 150 руб
STAR_RATE_RUB = 1.86                      # 1 звезда = 1.86 руб
REF_REWARD_RUB = 10.0                     # 1 приглашённый = 10 руб
MIN_PVP_BET = 15.0                        # Минимальная ставка в играх 1 на 1

# Шансы и коэффициенты игр
ROULETTE_WEIGHTS = {
    "black": 9,   # 9/20
    "red": 9,     # 9/20
    "green": 2,   # 2/20
}
ROULETTE_MULTS = {
    "black": 2.0,
    "red": 2.0,
    "green": 10.0,
}

ROCKET_MIN_MULT = 1.1
ROCKET_MAX_MULT = 3.0
ROCKET_TIERS = [
    ((1.1, 1.4), 55),
    ((1.4, 1.9), 30),
    ((1.9, 2.4), 11),
    ((2.4, 3.0), 4),
]

DEFAULT_RULES = (
    "📜 <b>Пользовательское соглашение levin</b>\n\n"
    "1. При покупке в магазине создатель бота не несёт ответственность за маркет; "
    f"если вы столкнулись с мошенничеством — напишите {ADMIN_CONTACT}, он постарается решить ваш вопрос.\n"
    "2. Когда вы делаете ставку на событие, в случае проигрыша средства не возвращаются.\n"
    "3. При проигрыше в играх средства не возвращаются.\n"
    "4. До осуществления вывода средств средства остаются у вас на балансе; "
    "при потере средств в процессе покупок и ставок деньги не возвращаются.\n"
    "5. При попытке обмануть, выиграть в ходе обмана бота или пользователя средства, "
    "вырученные в ходе данных действий, списываются с вашего баланса.\n"
    f"6. Заполученные средства в ходе бага/ошибки бота могут быть списаны, точные обстоятельства уточняйте у {ADMIN_CONTACT}.\n"
    "7. Если вы совершали сделку за пределами бота, защита средств и ответственность за потерю не лежат на основателе.\n"
    "8. Запрещено продавать запрещённые товары в маркете (наркотики, оружие); при нарушении данного правила ваш магазин удаляется.\n"
    "9. Правила могут меняться без вашего оповещения, актуальные правила проверяйте в разделе Профиль ➡️ Правила."
)

FORBIDDEN_KEYWORDS = ("наркотик", "спайс", "соль", "меф", "оружие", "пистолет", "автомат", "патрон", "взрывчат")

USER_LAST_SEEN: dict[int, float] = {}
ONLINE_THRESHOLD_SEC = 300

PVP_MATCHES: dict[str, dict] = {}
ACTIVE_ORDER_CHATS: dict[int, tuple[int, int, int]] = {}
ACTIVE_ROCKETS: dict[str, dict] = {}

LAST_BOT_MSG: dict[int, int] = {}


def resolve_image_path(image_name: Optional[str]) -> Optional[str]:
    """Ищет файл изображения в текущей директории и рядом со скриптом."""
    if not image_name:
        return None
    candidates = [
        image_name,
        os.path.join(BASE_DIR, image_name),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    logging.warning("Файл изображения не найден: %s (проверено: %s)", image_name, candidates)
    return None


# ==============================================================================
# 2. БАЗА ДАННЫХ (СОВМЕСТИМОСТЬ С БД + БЕЗОПАСНАЯ МИГРАЦИЯ)
# ==============================================================================

conn = sqlite3.connect(DB_PATH, check_same_thread=False)
conn.row_factory = sqlite3.Row
db_lock = asyncio.Lock()


def _column_exists(table: str, column: str) -> bool:
    cur = conn.execute(f"PRAGMA table_info({table})")
    return any(row["name"] == column for row in cur.fetchall())


def init_db() -> None:
    cur = conn.cursor()
    cur.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            phone TEXT,
            bank TEXT,
            balance REAL DEFAULT 0,
            registered INTEGER DEFAULT 0,
            banned INTEGER DEFAULT 0,
            referrer_id INTEGER,
            ref_rewarded INTEGER DEFAULT 0,
            is_helper INTEGER DEFAULT 0,
            reg_bl_after INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS shops(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER UNIQUE NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            hidden INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS reg_blacklist(
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS game_logs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            game TEXT NOT NULL,
            bet REAL NOT NULL,
            payout REAL DEFAULT 0,
            net REAL DEFAULT 0,
            details TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS shop_orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shop_id INTEGER NOT NULL,
            buyer_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            product_name TEXT,
            quantity INTEGER NOT NULL,
            total REAL NOT NULL,
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS shop_products(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shop_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            price REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS promocodes(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE NOT NULL,
            amount REAL NOT NULL,
            active INTEGER DEFAULT 1,
            expires_at REAL
        );

        CREATE TABLE IF NOT EXISTS promo_uses(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            promo_id INTEGER NOT NULL,
            UNIQUE(user_id, promo_id)
        );

        CREATE TABLE IF NOT EXISTS withdrawals(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            amount REAL,
            phone TEXT,
            bank TEXT,
            status TEXT DEFAULT 'pending'
        );

        CREATE TABLE IF NOT EXISTS deposits(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            amount REAL,
            status TEXT DEFAULT 'pending'
        );

        CREATE TABLE IF NOT EXISTS bets(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            event_id INTEGER,
            option INTEGER,
            amount REAL,
            status TEXT DEFAULT 'pending'
        );

        CREATE TABLE IF NOT EXISTS events(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE,
            opt1 TEXT,
            opt2 TEXT,
            coef1 REAL,
            coef2 REAL,
            status TEXT DEFAULT 'open',
            winner INTEGER
        );

        CREATE TABLE IF NOT EXISTS bot_settings(
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS friends(
            user_id INTEGER NOT NULL,
            friend_id INTEGER NOT NULL,
            PRIMARY KEY (user_id, friend_id)
        );

        CREATE TABLE IF NOT EXISTS friend_requests(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_user_id INTEGER NOT NULL,
            to_user_id INTEGER NOT NULL,
            status TEXT DEFAULT 'pending',
            UNIQUE(from_user_id, to_user_id)
        );
    """)

    migrations = [
        ("shops", "has_delivery", "INTEGER DEFAULT 0"),
        ("shops", "delivery_info", "TEXT DEFAULT ''"),
        ("shop_orders", "meeting_place", "TEXT DEFAULT ''"),
        ("shop_orders", "buyer_done", "INTEGER DEFAULT 0"),
        ("shop_orders", "seller_done", "INTEGER DEFAULT 0"),
        ("promocodes", "is_special", "INTEGER DEFAULT 0"),
        ("users", "menu_style", "TEXT DEFAULT 'reply'"),
    ]
    for tbl, col, col_type in migrations:
        if not _column_exists(tbl, col):
            cur.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {col_type}")

    default_settings = {
        "withdrawals_enabled": "1",
        "buttons_disabled": "0",
        "maintenance_mode": "0",
        "lock_single": "0",
        "lock_pvp": "0",
        "lock_events": "0",
        "rules_text": DEFAULT_RULES,
    }
    for k, v in default_settings.items():
        cur.execute("INSERT OR IGNORE INTO bot_settings(key, value) VALUES (?, ?)", (k, v))

    cur.execute(
        "UPDATE bot_settings SET value = REPLACE(value, 'LEWIN', 'levin') WHERE key = 'rules_text'"
    )
    conn.commit()


def get_setting(key: str, default: str = "0") -> str:
    row = conn.execute("SELECT value FROM bot_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO bot_settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )
    conn.commit()


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def is_mod(user_id: int) -> bool:
    if user_id in ADMIN_IDS or user_id in MODER_IDS:
        return True
    row = conn.execute("SELECT is_helper FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return bool(row and row["is_helper"])


def ensure_user_row(user_id: int, username: Optional[str], referrer_id: Optional[int] = None) -> sqlite3.Row:
    uname = (username or "").lstrip("@")
    existing = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    if not existing:
        ref = referrer_id if referrer_id and referrer_id != user_id else None
        conn.execute(
            "INSERT INTO users(user_id, username, balance, registered, referrer_id, menu_style) VALUES (?, ?, 0, 0, ?, 'reply')",
            (user_id, uname, ref),
        )
        conn.commit()
    elif uname and existing["username"] != uname:
        conn.execute("UPDATE users SET username = ? WHERE user_id = ?", (uname, user_id))
        conn.commit()
    return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()


def get_menu_style(user_id: int) -> str:
    row = conn.execute("SELECT menu_style FROM users WHERE user_id = ?", (user_id,)).fetchone()
    if row and row["menu_style"] in {"reply", "inline"}:
        return row["menu_style"]
    return "reply"


def get_user_by_username(raw_username: str) -> Optional[sqlite3.Row]:
    clean = raw_username.strip().lstrip("@").lower()
    if not clean:
        return None
    return conn.execute("SELECT * FROM users WHERE LOWER(COALESCE(username, '')) = ?", (clean,)).fetchone()


def format_username(row: Optional[sqlite3.Row], fallback_id: Optional[int] = None) -> str:
    if row and row["username"]:
        return f"@{row['username'].lstrip('@')}"
    if fallback_id is not None:
        return f"ID:{fallback_id}"
    return "пользователь"


def change_balance(user_id: int, delta: float) -> None:
    conn.execute("UPDATE users SET balance = ROUND(balance + ?, 2) WHERE user_id = ?", (delta, user_id))
    conn.commit()


def log_game(user_id: int, game: str, bet: float, payout: float, details: str = "") -> None:
    net = round(payout - bet, 2)
    conn.execute(
        "INSERT INTO game_logs(user_id, game, bet, payout, net, details) VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, game, round(bet, 2), round(payout, 2), net, details),
    )
    conn.commit()


def is_user_online(user_id: int) -> bool:
    last = USER_LAST_SEEN.get(user_id, 0.0)
    return (time.time() - last) <= ONLINE_THRESHOLD_SEC


def get_escrow_total() -> float:
    row = conn.execute(
        "SELECT COALESCE(SUM(total), 0) AS s FROM shop_orders WHERE status = 'pending'"
    ).fetchone()
    return float(row["s"] if row else 0.0)


# ==============================================================================
# 3. СОСТОЯНИЯ FSM И ПОМОЩНИКИ ЧИСТОЙ ОТПРАВКИ / КНОПОК «НАЗАД»
# ==============================================================================

class BotStates(StatesGroup):
    # Маркет
    shop_create = State()
    shop_add_products = State()
    shop_edit_name = State()
    shop_edit_desc = State()
    shop_add_single_product = State()
    order_qty = State()
    order_meeting = State()
    order_chat_msg = State()

    # События
    event_bet_amount = State()

    # Игры 1 на 1
    pvp_friend_username = State()
    pvp_bet_input = State()

    # Одиночные игры
    single_roulette_bet = State()
    single_upgrader_bet = State()
    single_upgrader_target = State()
    single_rocket_bet = State()

    # Друзья, промокод, пополнение, вывод
    add_friend_username = State()
    promo_input = State()
    deposit_amount = State()
    withdraw_amount = State()
    withdraw_phone = State()
    withdraw_bank = State()

    # Модер / Админ (все по @username)
    mod_stats_user = State()
    mod_ban_user = State()
    mod_bl_user = State()
    mod_broadcast = State()
    mod_event_create = State()
    mod_event_edit = State()
    admin_add_mod = State()
    admin_del_mod = State()
    admin_promo_create = State()
    admin_promo_del = State()
    admin_rules_edit = State()


def back_btn(target: str = "main", text: str = "⬅️ Назад") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=f"back:{target}")


def back_kb(target: str = "main", text: str = "⬅️ Назад") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[back_btn(target, text)]])


async def send_clean(
    bot: Bot,
    chat_id: int,
    text: str,
    reply_markup=None,
    parse_mode: Optional[str] = "HTML",
    photo_path: Optional[str] = None,
    photo_file_id: Optional[str] = None,
    keep_previous: bool = False,
) -> Message:
    """Отправляет новое сообщение и удаляет предыдущее сообщение бота в этом чате."""
    if not keep_previous:
        prev_id = LAST_BOT_MSG.pop(chat_id, None)
        if prev_id:
            try:
                await bot.delete_message(chat_id, prev_id)
            except Exception:
                pass

    resolved_photo = resolve_image_path(photo_path)

    if photo_file_id:
        sent = await bot.send_photo(
            chat_id=chat_id,
            photo=photo_file_id,
            caption=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )
    elif resolved_photo:
        sent = await bot.send_photo(
            chat_id=chat_id,
            photo=FSInputFile(resolved_photo),
            caption=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )
    else:
        sent = await bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )

    if not keep_previous:
        LAST_BOT_MSG[chat_id] = sent.message_id
    return sent


def reply_main_menu_kb(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text="Маркет"), KeyboardButton(text="События")],
        [KeyboardButton(text="Игра 1 на 1"), KeyboardButton(text="Одиночные игры")],
        [KeyboardButton(text="Добавить в друзья"), KeyboardButton(text="Ввести промокод")],
        [KeyboardButton(text="Пополнить"), KeyboardButton(text="Профиль")],
        [KeyboardButton(text="Топ 5 балансов"), KeyboardButton(text="🔘 Вид кнопок: снизу/в чате")],
    ]
    mod_row = []
    if is_mod(user_id):
        mod_row.append(KeyboardButton(text="Модер меню"))
    if is_admin(user_id):
        mod_row.append(KeyboardButton(text="Админ меню"))
    if mod_row:
        rows.append(mod_row)
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def inline_main_menu_kb(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="🏬 Маркет", callback_data="nav:market"),
         InlineKeyboardButton(text="🎯 События", callback_data="nav:events")],
        [InlineKeyboardButton(text="⚔️ Игра 1 на 1", callback_data="nav:pvp"),
         InlineKeyboardButton(text="🎰 Одиночные игры", callback_data="nav:single")],
        [InlineKeyboardButton(text="👥 Добавить в друзья", callback_data="nav:friend"),
         InlineKeyboardButton(text="🎁 Ввести промокод", callback_data="nav:promo")],
        [InlineKeyboardButton(text="💳 Пополнить", callback_data="nav:deposit"),
         InlineKeyboardButton(text="👤 Профиль", callback_data="nav:profile")],
        [InlineKeyboardButton(text="🏆 Топ 5 балансов", callback_data="nav:top5"),
         InlineKeyboardButton(text="🔘 Кнопки: в чате → снизу", callback_data="toggle_menu_style")],
    ]
    mod_row = []
    if is_mod(user_id):
        mod_row.append(InlineKeyboardButton(text="🛡 Модер меню", callback_data="nav:mod"))
    if is_admin(user_id):
        mod_row.append(InlineKeyboardButton(text="👑 Админ меню", callback_data="nav:admin"))
    if mod_row:
        rows.append(mod_row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_main_menu(bot: Bot, chat_id: int, user_id: int, text: str, with_photo: bool = True):
    style = get_menu_style(user_id)
    kb = inline_main_menu_kb(user_id) if style == "inline" else reply_main_menu_kb(user_id)
    await send_clean(
        bot=bot,
        chat_id=chat_id,
        text=text,
        reply_markup=kb,
        parse_mode="HTML",
        photo_path=MENU_IMAGE if with_photo else None,
    )


async def _open_top5_balances(bot: Bot, chat_id: int):
    rows = conn.execute(
        "SELECT user_id, username, balance FROM users ORDER BY balance DESC LIMIT 5"
    ).fetchall()
    medals = ("🥇", "🥈", "🥉", "4️⃣", "5️⃣")
    if not rows:
        text = "🏆 <b>Топ 5 балансов</b>\n\nСписок пока пуст."
    else:
        lines = ["🏆 <b>Топ 5 балансов levin</b>\n"]
        for idx, row in enumerate(rows):
            medal = medals[idx] if idx < len(medals) else f"{idx + 1}."
            uname = format_username(row, row["user_id"])
            lines.append(f"{medal} <b>{uname}</b> — <b>{float(row['balance']):.2f} руб.</b>")
        text = "\n".join(lines)

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Обновить", callback_data="nav:top5")],
        [back_btn("main")],
    ])
    await send_clean(bot, chat_id, text, reply_markup=kb)


# ==============================================================================
# 4. ИНИЦИАЛИЗАЦИЯ РОУТЕРА И ГЛОБАЛЬНЫХ ПРОВЕРОК
# ==============================================================================

router = Router()


@router.message.outer_middleware()
async def guard_middleware(handler, event: Message, data: dict):
    if not event.from_user:
        return await handler(event, data)

    uid = event.from_user.id
    USER_LAST_SEEN[uid] = time.time()
    ensure_user_row(uid, event.from_user.username)

    user_row = conn.execute("SELECT * FROM users WHERE user_id = ?", (uid,)).fetchone()
    if user_row and user_row["banned"] and not is_admin(uid):
        await send_clean(event.bot, event.chat.id, "⛔ Ваш аккаунт заблокирован в levin.")
        return

    if get_setting("maintenance_mode", "0") == "1" and not is_admin(uid):
        await send_clean(event.bot, event.chat.id, "🛠 Ведутся тех. работы.")
        return

    txt = (event.text or "").strip()
    if get_setting("buttons_disabled", "0") == "1" and not is_admin(uid) and not txt.startswith("/start"):
        await send_clean(event.bot, event.chat.id, "🔒 Кнопки временно отключены.")
        return

    return await handler(event, data)


@router.message(F.text == "Топ 5 балансов")
async def menu_top5(message: Message, state: FSMContext):
    await state.clear()
    await _open_top5_balances(message.bot, message.chat.id)


@router.message(F.text == "🔘 Вид кнопок: снизу/в чате")
async def msg_toggle_menu_style(message: Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    cur = get_menu_style(uid)
    new_style = "inline" if cur == "reply" else "reply"
    conn.execute("UPDATE users SET menu_style = ? WHERE user_id = ?", (new_style, uid))
    conn.commit()
    if new_style == "inline":
        tmp = await message.answer("⌨️ Переключаем...", reply_markup=ReplyKeyboardRemove())
        try:
            await tmp.delete()
        except Exception:
            pass
        await send_main_menu(message.bot, message.chat.id, uid, "🔘 Выбран режим кнопок: <b>в чате</b>.", with_photo=False)
    else:
        await send_main_menu(message.bot, message.chat.id, uid, "🔘 Выбран режим кнопок: <b>снизу</b>.", with_photo=False)


@router.callback_query(F.data == "toggle_menu_style")
async def cb_toggle_menu_style(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    uid = callback.from_user.id
    cur = get_menu_style(uid)
    new_style = "inline" if cur == "reply" else "reply"
    conn.execute("UPDATE users SET menu_style = ? WHERE user_id = ?", (new_style, uid))
    conn.commit()
    await callback.answer()
    if new_style == "reply":
        await send_main_menu(callback.bot, callback.message.chat.id, uid, "🔘 Выбран режим кнопок: <b>снизу</b>.", with_photo=False)
    else:
        tmp = await callback.message.answer("⌨️ Переключаем...", reply_markup=ReplyKeyboardRemove())
        try:
            await tmp.delete()
        except Exception:
            pass
        await send_main_menu(callback.bot, callback.message.chat.id, uid, "🔘 Выбран режим кнопок: <b>в чате</b>.", with_photo=False)


@router.callback_query(F.data.startswith("back:"))
async def cb_back(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    target = callback.data.split(":", 1)[1]
    uid = callback.from_user.id
    chat_id = callback.message.chat.id
    await callback.answer()

    if target == "main":
        user = conn.execute("SELECT balance FROM users WHERE user_id = ?", (uid,)).fetchone()
        bal = user["balance"] if user else 0.0
        await send_main_menu(
            callback.bot,
            chat_id,
            uid,
            f"🏠 <b>бот Lewin — Главное меню lebet</b>\nБаланс: <b>{bal:.2f} руб.</b>",
            with_photo=True,
        )
    elif target == "market":
        await _open_market(callback.bot, chat_id, uid, state)
    elif target == "my_shop":
        await _open_my_shop(callback.bot, chat_id, uid)
    elif target == "events":
        await _open_events(callback.bot, chat_id, uid)
    elif target == "pvp":
        await _open_pvp(callback.bot, chat_id, uid)
    elif target == "single":
        await _open_single_games(callback.bot, chat_id, uid)
    elif target == "profile":
        await _open_profile(callback.bot, chat_id, uid)
    elif target == "top5":
        await _open_top5_balances(callback.bot, chat_id)
    elif target == "mod":
        if is_mod(uid):
            await send_clean(callback.bot, chat_id, _mod_header(), reply_markup=_mod_kb())
    elif target == "admin":
        if is_admin(uid):
            await send_clean(
                callback.bot,
                chat_id,
                "👑 <b>бот Lewin — Админ меню lebet</b> (включает все функции модератора):",
                reply_markup=_admin_kb(),
            )
    elif target == "reg_check":
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📄 Посмотреть правила", callback_data="rules_view")],
            [InlineKeyboardButton(text="✔️ Я согласен с правилами - зарегистрироваться", callback_data="rules_accept")],
            [back_btn("reg_start")],
        ])
        await send_clean(
            callback.bot,
            chat_id,
            "Спасибо за подписку, ознакомьтесь с пользовательским соглашением и начните регистрацию",
            reply_markup=kb,
        )
    elif target == "reg_start":
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📢 Перейти в канал", url=CHANNEL_URL)],
            [InlineKeyboardButton(text="✅ Подписаться / Проверить подписку", callback_data="check_sub")],
        ])
        text = (
            "Привет, я levin, бот где вы можете создать свой маркет, спорить с другом и просто "
            "проводить время с выгодой. Перед началом регистрации, подпишись на наш канал"
        )
        await send_clean(callback.bot, chat_id, text, reply_markup=kb, photo_path=REG_IMAGE)


@router.callback_query(F.data.startswith("nav:"))
async def cb_nav_dispatch(callback: CallbackQuery, state: FSMContext):
    target = callback.data.split(":")[1]
    uid = callback.from_user.id
    chat_id = callback.message.chat.id
    await callback.answer()
    if target == "market":
        await _open_market(callback.bot, chat_id, uid, state)
    elif target == "events":
        await _open_events(callback.bot, chat_id, uid)
    elif target == "pvp":
        await _open_pvp(callback.bot, chat_id, uid)
    elif target == "single":
        await _open_single_games(callback.bot, chat_id, uid)
    elif target == "friend":
        await state.set_state(BotStates.add_friend_username)
        await send_clean(callback.bot, chat_id, "👥 Введите @username пользователя, которого хотите добавить в друзья:", reply_markup=back_kb("main"))
    elif target == "promo":
        await state.set_state(BotStates.promo_input)
        await send_clean(callback.bot, chat_id, "🎁 Введите промокод:", reply_markup=back_kb("main"))
    elif target == "deposit":
        await state.set_state(BotStates.deposit_amount)
        await send_clean(callback.bot, chat_id, f"💳 Введите сумму пополнения (комиссия пополнения {DEPOSIT_FEE_PCT:.0f}%):", reply_markup=back_kb("main"))
    elif target == "profile":
        await _open_profile(callback.bot, chat_id, uid)
    elif target == "top5":
        await _open_top5_balances(callback.bot, chat_id)
    elif target == "mod":
        if is_mod(uid):
            await send_clean(callback.bot, chat_id, _mod_header(), reply_markup=_mod_kb())
    elif target == "admin":
        if is_admin(uid):
            await send_clean(
                callback.bot,
                chat_id,
                "👑 <b>бот Lewin — Админ меню lebet</b> (включает все функции модератора):",
                reply_markup=_admin_kb(),
            )


# ==============================================================================
# 5. РЕГИСТРАЦИЯ, ПРОВЕРКА ПОДПИСКИ И ПОЛЬЗОВАТЕЛЬСКОЕ СОГЛАШЕНИЕ
# ==============================================================================

@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    username = message.from_user.username

    bl = conn.execute("SELECT * FROM reg_blacklist WHERE user_id = ?", (uid,)).fetchone()
    if bl and not is_admin(uid):
        await send_clean(bot, message.chat.id, "⛔ Регистрация для вашего аккаунта ограничена (чёрный список).")
        return

    ref_id: Optional[int] = None
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2 and parts[1].strip().isdigit():
        candidate = int(parts[1].strip())
        if candidate != uid and conn.execute("SELECT 1 FROM users WHERE user_id = ?", (candidate,)).fetchone():
            ref_id = candidate

    user = ensure_user_row(uid, username, referrer_id=ref_id)

    if user["registered"]:
        await send_main_menu(
            bot,
            message.chat.id,
            uid,
            f"🏠 <b>бот Lewin — Главное меню lebet</b>\nБаланс: <b>{user['balance']:.2f} руб.</b>",
            with_photo=True,
        )
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Перейти в канал", url=CHANNEL_URL)],
        [InlineKeyboardButton(text="✅ Подписаться / Проверить подписку", callback_data="check_sub")],
    ])
    text = (
        "Привет, я levin, бот где вы можете создать свой маркет, спорить с другом и просто "
        "проводить время с выгодой. Перед началом регистрации, подпишись на наш канал"
    )
    await send_clean(bot, message.chat.id, text, reply_markup=kb, photo_path=REG_IMAGE)


async def is_subscribed(bot: Bot, user_id: int) -> bool:
    if not CHANNEL_USERNAME or CHANNEL_USERNAME in {"@your_channel", "@channel"}:
        return True
    try:
        member = await bot.get_chat_member(chat_id=CHANNEL_USERNAME, user_id=user_id)
        return member.status in {"member", "administrator", "creator"}
    except Exception:
        return False


@router.callback_query(F.data == "check_sub")
async def cb_check_sub(callback: CallbackQuery, bot: Bot):
    uid = callback.from_user.id
    if not await is_subscribed(bot, uid):
        await callback.answer("❌ Вы ещё не подписались на канал!", show_alert=True)
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📄 Посмотреть правила", callback_data="rules_view")],
        [InlineKeyboardButton(text="✔️ Я согласен с правилами - зарегистрироваться", callback_data="rules_accept")],
        [back_btn("reg_start")],
    ])
    await send_clean(
        bot,
        callback.message.chat.id,
        "Спасибо за подписку, ознакомьтесь с пользовательским соглашением и начните регистрацию",
        reply_markup=kb,
    )
    await callback.answer()


@router.callback_query(F.data == "rules_view")
async def cb_rules_view(callback: CallbackQuery):
    uid = callback.from_user.id
    user = conn.execute("SELECT registered FROM users WHERE user_id = ?", (uid,)).fetchone()
    back_target = "profile" if (user and user["registered"]) else "reg_check"
    rules_text = get_setting("rules_text", DEFAULT_RULES)
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        rules_text,
        reply_markup=back_kb(back_target),
    )
    await callback.answer()


@router.callback_query(F.data == "rules_accept")
async def cb_rules_accept(callback: CallbackQuery, bot: Bot):
    uid = callback.from_user.id
    user = ensure_user_row(uid, callback.from_user.username)
    was_unreg = not bool(user["registered"])

    conn.execute("UPDATE users SET registered = 1 WHERE user_id = ?", (uid,))
    if was_unreg and user["referrer_id"] and not user["ref_rewarded"]:
        ref_id = user["referrer_id"]
        conn.execute("UPDATE users SET balance = ROUND(balance + ?, 2) WHERE user_id = ?", (REF_REWARD_RUB, ref_id))
        conn.execute("UPDATE users SET ref_rewarded = 1 WHERE user_id = ?", (uid,))
        try:
            await bot.send_message(
                ref_id,
                f"🎉 По вашей реферальной ссылке зарегистрировался новый участник! Начислено <b>+{REF_REWARD_RUB:.0f} руб.</b>",
                parse_mode="HTML",
            )
        except Exception:
            pass
    conn.commit()

    await callback.answer("🎉 Регистрация завершена!")
    await send_main_menu(
        bot,
        callback.message.chat.id,
        uid,
        f"🏠 <b>бот Lewin — Главное меню lebet</b>\nБаланс: <b>{user['balance']:.2f} руб.</b>",
        with_photo=True,
    )


# ==============================================================================
# 6. МАРКЕТ, ТОВАРЫ, ЭСКРОУ-СДЕЛКИ И ЧАТ ПО ЗАКАЗУ (/ans)
# ==============================================================================

async def _open_market(bot: Bot, chat_id: int, uid: int, state: FSMContext):
    await state.clear()
    my_shop = conn.execute("SELECT * FROM shops WHERE owner_id = ?", (uid,)).fetchone()
    shops = conn.execute("SELECT * FROM shops WHERE hidden = 0 ORDER BY id DESC").fetchall()

    rows = []
    if my_shop:
        rows.append([InlineKeyboardButton(text=f"🏪 Мой магазин: {my_shop['name']}", callback_data="my_shop_panel")])
    else:
        rows.append([InlineKeyboardButton(text="➕ Создать магазин", callback_data="shop_create")])

    for s in shops[:15]:
        rows.append([InlineKeyboardButton(text=f"🛍 {s['name']}", callback_data=f"open_shop:{s['id']}")])
    rows.append([back_btn("main")])

    await send_clean(
        bot,
        chat_id,
        "🏬 <b>Маркет levin</b>\nВыберите магазин или создайте свой (максимум 1 магазин):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.message(F.text == "Маркет")
async def menu_market(message: Message, state: FSMContext):
    await _open_market(message.bot, message.chat.id, message.from_user.id, state)


@router.callback_query(F.data == "shop_create")
async def cb_shop_create(callback: CallbackQuery, state: FSMContext):
    uid = callback.from_user.id
    if conn.execute("SELECT 1 FROM shops WHERE owner_id = ?", (uid,)).fetchone():
        await callback.answer("У вас уже есть магазин!", show_alert=True)
        return
    await state.set_state(BotStates.shop_create)
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        "Придумайте Название, описание, доставка есть/нет, Радиус доставки\n"
        "Пишите строго в формате (каждый пункт с новой строки):\n"
        "<code>Название\nОписание\nЕсть/нет\nДоставка осуществляется... (радиус, место, доп плата через - Пример '- 100руб')/нет</code>",
        reply_markup=back_kb("market"),
    )
    await callback.answer()


@router.message(BotStates.shop_create)
async def fsm_shop_create(message: Message, state: FSMContext):
    lines = [line.strip() for line in (message.text or "").splitlines() if line.strip()]
    if len(lines) < 3:
        await send_clean(message.bot, message.chat.id, "❌ Укажите минимум 3 строки: Название, Описание и Есть/нет.", reply_markup=back_kb("market"))
        return

    name, desc, deliv_flag = lines[0], lines[1], lines[2].lower()
    has_delivery = 1 if deliv_flag in {"есть", "да", "yes", "+"} else 0
    delivery_info = lines[3] if len(lines) >= 4 else ("Доставка доступна" if has_delivery else "нет")

    combined = f"{name} {desc}".lower()
    if any(bad in combined for bad in FORBIDDEN_KEYWORDS):
        await state.clear()
        await send_clean(message.bot, message.chat.id, "🚫 Запрещено создавать магазины с запрещёнными товарами (наркотики, оружие).", reply_markup=back_kb("market"))
        return

    try:
        conn.execute(
            "INSERT INTO shops(owner_id, name, description, has_delivery, delivery_info, hidden) VALUES (?, ?, ?, ?, ?, 0)",
            (message.from_user.id, name, desc, has_delivery, delivery_info),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        await state.clear()
        await send_clean(message.bot, message.chat.id, "❌ У вас уже создан магазин.", reply_markup=back_kb("market"))
        return

    await state.set_state(BotStates.shop_add_products)
    await send_clean(
        message.bot,
        message.chat.id,
        f"✅ Магазин <b>{name}</b> создан!\n"
        "Теперь отправьте товары — <b>каждая новая строка — товар</b>. Формат строки: <code>Название - цена</code>.\n"
        "Когда закончите, напишите <code>готово</code>.",
        reply_markup=back_kb("my_shop"),
    )


@router.message(BotStates.shop_add_products)
async def fsm_shop_add_products(message: Message, state: FSMContext):
    txt = (message.text or "").strip()
    if txt.lower() == "готово":
        await state.clear()
        await _open_my_shop(message.bot, message.chat.id, message.from_user.id)
        return

    shop = conn.execute("SELECT * FROM shops WHERE owner_id = ?", (message.from_user.id,)).fetchone()
    if not shop:
        await state.clear()
        return

    added = 0
    for line in txt.splitlines():
        line = line.strip()
        if not line:
            continue
        if any(bad in line.lower() for bad in FORBIDDEN_KEYWORDS):
            conn.execute("DELETE FROM shops WHERE id = ?", (shop["id"],))
            conn.commit()
            await state.clear()
            await send_clean(message.bot, message.chat.id, "🚫 Обнаружен запрещённый товар (наркотики/оружие). Магазин удалён по правилам!", reply_markup=back_kb("market"))
            return
        if "-" in line:
            p_name, p_price_raw = line.rsplit("-", 1)
            p_name = p_name.strip()
            p_price_clean = "".join(ch for ch in p_price_raw if ch.isdigit() or ch == ".")
            try:
                price = float(p_price_clean)
                if p_name and price > 0:
                    conn.execute(
                        "INSERT INTO shop_products(shop_id, name, price) VALUES (?, ?, ?)",
                        (shop["id"], p_name, price),
                    )
                    added += 1
            except ValueError:
                pass
    conn.commit()
    await send_clean(
        message.bot,
        message.chat.id,
        f"📦 Добавлено товаров: <b>{added}</b>. Можете отправить ещё строки или написать <code>готово</code>.",
        reply_markup=back_kb("my_shop"),
    )


async def _open_my_shop(bot: Bot, chat_id: int, uid: int):
    shop = conn.execute("SELECT * FROM shops WHERE owner_id = ?", (uid,)).fetchone()
    if not shop:
        await send_clean(bot, chat_id, "Магазин не найден.", reply_markup=back_kb("market"))
        return
    prods = conn.execute("SELECT * FROM shop_products WHERE shop_id = ?", (shop["id"],)).fetchall()
    prod_list = "\n".join(f"• {p['name']} — {p['price']:.2f} руб." for p in prods) or "Пока пусто"
    hide_label = "👁 Показать магазин" if shop["hidden"] else "🙈 Скрыть магазин"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Изменить название", callback_data="edit_shop_name"),
         InlineKeyboardButton(text="📝 Изменить описание", callback_data="edit_shop_desc")],
        [InlineKeyboardButton(text="➕ Добавить товар", callback_data="add_single_prod"),
         InlineKeyboardButton(text=hide_label, callback_data="toggle_hide_shop")],
        [InlineKeyboardButton(text="🗑 Удалить магазин", callback_data="delete_my_shop")],
        [back_btn("market")],
    ])
    await send_clean(
        bot,
        chat_id,
        f"🏪 <b>{shop['name']}</b>\n"
        f"Описание: {shop['description']}\n"
        f"Доставка: {'Есть (' + (shop['delivery_info'] or '') + ')' if shop['has_delivery'] else 'Нет'}\n"
        f"Статус: {'Скрыт' if shop['hidden'] else 'Активен'}\n\n"
        f"<b>Каталог:</b>\n{prod_list}",
        reply_markup=kb,
    )


@router.callback_query(F.data == "my_shop_panel")
async def cb_my_shop_panel(callback: CallbackQuery):
    await callback.answer()
    await _open_my_shop(callback.bot, callback.message.chat.id, callback.from_user.id)


@router.callback_query(F.data == "edit_shop_name")
async def cb_edit_shop_name(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.shop_edit_name)
    await send_clean(callback.bot, callback.message.chat.id, "Введите новое название магазина:", reply_markup=back_kb("my_shop"))
    await callback.answer()


@router.message(BotStates.shop_edit_name)
async def fsm_edit_shop_name(message: Message, state: FSMContext):
    name = (message.text or "").strip()
    if any(bad in name.lower() for bad in FORBIDDEN_KEYWORDS):
        await send_clean(message.bot, message.chat.id, "🚫 Запрещённое название.", reply_markup=back_kb("my_shop"))
        return
    conn.execute("UPDATE shops SET name = ? WHERE owner_id = ?", (name, message.from_user.id))
    conn.commit()
    await state.clear()
    await _open_my_shop(message.bot, message.chat.id, message.from_user.id)


@router.callback_query(F.data == "edit_shop_desc")
async def cb_edit_shop_desc(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.shop_edit_desc)
    await send_clean(callback.bot, callback.message.chat.id, "Введите новое описание магазина:", reply_markup=back_kb("my_shop"))
    await callback.answer()


@router.message(BotStates.shop_edit_desc)
async def fsm_edit_shop_desc(message: Message, state: FSMContext):
    desc = (message.text or "").strip()
    if any(bad in desc.lower() for bad in FORBIDDEN_KEYWORDS):
        await send_clean(message.bot, message.chat.id, "🚫 Запрещённое описание.", reply_markup=back_kb("my_shop"))
        return
    conn.execute("UPDATE shops SET description = ? WHERE owner_id = ?", (desc, message.from_user.id))
    conn.commit()
    await state.clear()
    await _open_my_shop(message.bot, message.chat.id, message.from_user.id)


@router.callback_query(F.data == "add_single_prod")
async def cb_add_single_prod(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.shop_add_single_product)
    await send_clean(callback.bot, callback.message.chat.id, "Введите товар в формате: <code>Название - цена</code>", reply_markup=back_kb("my_shop"))
    await callback.answer()


@router.message(BotStates.shop_add_single_product)
async def fsm_add_single_prod(message: Message, state: FSMContext):
    shop = conn.execute("SELECT * FROM shops WHERE owner_id = ?", (message.from_user.id,)).fetchone()
    line = (message.text or "").strip()
    if any(bad in line.lower() for bad in FORBIDDEN_KEYWORDS):
        if shop:
            conn.execute("DELETE FROM shops WHERE id = ?", (shop["id"],))
            conn.commit()
        await state.clear()
        await send_clean(message.bot, message.chat.id, "🚫 Запрещённый товар! Магазин удалён.", reply_markup=back_kb("market"))
        return
    if shop and "-" in line:
        p_name, p_raw = line.rsplit("-", 1)
        try:
            price = float("".join(ch for ch in p_raw if ch.isdigit() or ch == "."))
            conn.execute("INSERT INTO shop_products(shop_id, name, price) VALUES (?, ?, ?)", (shop["id"], p_name.strip(), price))
            conn.commit()
            await state.clear()
            await _open_my_shop(message.bot, message.chat.id, message.from_user.id)
            return
        except ValueError:
            pass
    await send_clean(message.bot, message.chat.id, "❌ Неверный формат. Пример: <code>Кроссовки - 3200</code>", reply_markup=back_kb("my_shop"))


@router.callback_query(F.data == "toggle_hide_shop")
async def cb_toggle_hide_shop(callback: CallbackQuery):
    shop = conn.execute("SELECT * FROM shops WHERE owner_id = ?", (callback.from_user.id,)).fetchone()
    if shop:
        new_h = 0 if shop["hidden"] else 1
        conn.execute("UPDATE shops SET hidden = ? WHERE id = ?", (new_h, shop["id"]))
        conn.commit()
        await callback.answer("Статус скрытия обновлён!", show_alert=True)
        await _open_my_shop(callback.bot, callback.message.chat.id, callback.from_user.id)


@router.callback_query(F.data == "delete_my_shop")
async def cb_delete_my_shop(callback: CallbackQuery, state: FSMContext):
    shop = conn.execute("SELECT * FROM shops WHERE owner_id = ?", (callback.from_user.id,)).fetchone()
    if shop:
        conn.execute("DELETE FROM shop_products WHERE shop_id = ?", (shop["id"],))
        conn.execute("DELETE FROM shops WHERE id = ?", (shop["id"],))
        conn.commit()
        await callback.answer("Магазин удалён.", show_alert=True)
        await _open_market(callback.bot, callback.message.chat.id, callback.from_user.id, state)


@router.callback_query(F.data.startswith("open_shop:"))
async def cb_open_shop(callback: CallbackQuery):
    shop_id = int(callback.data.split(":")[1])
    shop = conn.execute("SELECT * FROM shops WHERE id = ?", (shop_id,)).fetchone()
    if not shop:
        await callback.answer("Магазин не найден", show_alert=True)
        return
    prods = conn.execute("SELECT * FROM shop_products WHERE shop_id = ?", (shop_id,)).fetchall()
    buttons = [
        [InlineKeyboardButton(text=f"🛒 {p['name']} — {p['price']:.2f} руб.", callback_data=f"buy_prod:{p['id']}")]
        for p in prods
    ]
    buttons.append([back_btn("market")])
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        f"🏪 <b>{shop['name']}</b>\n{shop['description']}\n"
        f"Доставка: {'Есть (' + (shop['delivery_info'] or '') + ')' if shop['has_delivery'] else 'Нет'}\n\n"
        "Выберите товар кнопкой:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("buy_prod:"))
async def cb_buy_prod(callback: CallbackQuery, state: FSMContext):
    prod_id = int(callback.data.split(":")[1])
    prod = conn.execute("SELECT * FROM shop_products WHERE id = ?", (prod_id,)).fetchone()
    if not prod:
        await callback.answer("Товар не найден", show_alert=True)
        return
    await state.update_data(buy_prod_id=prod_id)
    await state.set_state(BotStates.order_qty)
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        f"Вы выбрали <b>{prod['name']}</b> ({prod['price']:.2f} руб./шт.).\nВведите количество:",
        reply_markup=back_kb("market"),
    )
    await callback.answer()


@router.message(BotStates.order_qty)
async def fsm_order_qty(message: Message, state: FSMContext):
    try:
        qty = int((message.text or "").strip())
        if qty <= 0:
            raise ValueError
    except ValueError:
        await send_clean(message.bot, message.chat.id, "❌ Введите целое число больше 0.", reply_markup=back_kb("market"))
        return

    data = await state.get_data()
    prod = conn.execute("SELECT * FROM shop_products WHERE id = ?", (data["buy_prod_id"],)).fetchone()
    shop = conn.execute("SELECT * FROM shops WHERE id = ?", (prod["shop_id"],)).fetchone()
    total = round(prod["price"] * qty, 2)

    buyer = conn.execute("SELECT * FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()
    if buyer["balance"] < total:
        await state.clear()
        await send_clean(message.bot, message.chat.id, f"❌ Недостаточно средств. Нужно {total:.2f} руб., на балансе {buyer['balance']:.2f} руб.", reply_markup=back_kb("market"))
        return

    await state.update_data(order_qty=qty, order_total=total)
    if shop["has_delivery"]:
        await state.set_state(BotStates.order_meeting)
        await send_clean(message.bot, message.chat.id, "📍 В магазине есть доставка. Напишите место встречи:", reply_markup=back_kb("market"))
    else:
        await _finalize_order(message, state, shop, prod, qty, total, meeting_place="Без доставки")


@router.message(BotStates.order_meeting)
async def fsm_order_meeting(message: Message, state: FSMContext):
    data = await state.get_data()
    prod = conn.execute("SELECT * FROM shop_products WHERE id = ?", (data["buy_prod_id"],)).fetchone()
    shop = conn.execute("SELECT * FROM shops WHERE id = ?", (prod["shop_id"],)).fetchone()
    await _finalize_order(
        message,
        state,
        shop,
        prod,
        data["order_qty"],
        data["order_total"],
        meeting_place=(message.text or "").strip(),
    )


async def _finalize_order(message: Message, state: FSMContext, shop, prod, qty: int, total: float, meeting_place: str):
    buyer_id = message.from_user.id
    buyer_row = conn.execute("SELECT * FROM users WHERE user_id = ?", (buyer_id,)).fetchone()
    buyer_uname = format_username(buyer_row, buyer_id)

    change_balance(buyer_id, -total)
    cur = conn.execute(
        "INSERT INTO shop_orders(shop_id, buyer_id, product_id, product_name, quantity, total, status, meeting_place) "
        "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)",
        (shop["id"], buyer_id, prod["id"], prod["name"], qty, total, meeting_place),
    )
    order_id = cur.lastrowid
    conn.commit()
    await state.clear()

    kb_seller = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💬 Связаться с покупателем", callback_data=f"seller_chat:{order_id}"),
         InlineKeyboardButton(text="✉️ Написать в лс", callback_data=f"seller_dm:{order_id}")],
        [InlineKeyboardButton(text="✅ Подтвердить завершение сделки", callback_data=f"complete_order:{order_id}")],
        [back_btn("main")],
    ])
    kb_buyer = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подтвердить завершение сделки", callback_data=f"complete_order:{order_id}")],
        [back_btn("main")],
    ])

    await send_clean(
        message.bot,
        message.chat.id,
        f"🛡 Заказ #{order_id} оформлен! Сумма <b>{total:.2f} руб.</b> переведена на защищённый счёт.\n"
        "Чтобы деньги перешли продавцу, сделку должны подтвердить обе стороны.",
        reply_markup=kb_buyer,
        keep_previous=True,
    )

    try:
        await message.bot.send_message(
            shop["owner_id"],
            f"🛒 Новый заказ #{order_id} в магазине «{shop['name']}»!\n"
            f"Покупатель: {buyer_uname}\n"
            f"Товар: {prod['name']} | Кол-во: {qty} | Сумма: {total:.2f} руб.\n"
            f"Место встречи: {meeting_place}",
            reply_markup=kb_seller,
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("seller_chat:"))
async def cb_seller_chat(callback: CallbackQuery, state: FSMContext):
    order_id = int(callback.data.split(":")[1])
    order = conn.execute("SELECT * FROM shop_orders WHERE id = ?", (order_id,)).fetchone()
    shop = conn.execute("SELECT * FROM shops WHERE id = ?", (order["shop_id"],)).fetchone()
    ACTIVE_ORDER_CHATS[callback.from_user.id] = (order_id, order["buyer_id"], shop["id"])
    ACTIVE_ORDER_CHATS[order["buyer_id"]] = (order_id, shop["owner_id"], shop["id"])

    await state.set_state(BotStates.order_chat_msg)
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        "Введите сообщение для покупателя (или используйте команду /ans текст в любой момент до завершения сделки):",
        reply_markup=back_kb("main"),
    )
    await callback.answer()


@router.message(BotStates.order_chat_msg)
async def fsm_seller_chat_msg(message: Message, state: FSMContext):
    await state.clear()
    ctx = ACTIVE_ORDER_CHATS.get(message.from_user.id)
    if not ctx:
        return
    order_id, peer_id, shop_id = ctx
    order = conn.execute("SELECT * FROM shop_orders WHERE id = ?", (order_id,)).fetchone()
    shop = conn.execute("SELECT * FROM shops WHERE id = ?", (shop_id,)).fetchone()
    if not order or order["status"] != "pending":
        await send_clean(message.bot, message.chat.id, "Сделка уже завершена.", reply_markup=back_kb("main"))
        return

    msg_text = (message.text or "").strip()
    await message.bot.send_message(
        peer_id,
        f"сообщение от магазина - {shop['name']}: {msg_text}, чтобы ответить напишите /ans сообщение",
    )
    await send_clean(message.bot, message.chat.id, "✅ Сообщение отправлено покупателю.", reply_markup=back_kb("main"))


@router.message(Command("ans"))
async def cmd_ans(message: Message):
    ctx = ACTIVE_ORDER_CHATS.get(message.from_user.id)
    if not ctx:
        await message.answer("У вас нет активной переписки по заказу.")
        return
    order_id, peer_id, shop_id = ctx
    order = conn.execute("SELECT * FROM shop_orders WHERE id = ?", (order_id,)).fetchone()
    if not order or order["status"] != "pending":
        await message.answer("Сделка уже завершена, переписка закрыта.")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("Формат: <code>/ans ваше сообщение</code>", parse_mode="HTML")
        return

    reply_txt = parts[1].strip()
    sender_row = conn.execute("SELECT * FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()
    sender_label = format_username(sender_row, message.from_user.id)
    await message.bot.send_message(peer_id, f"💬 Ответ от {sender_label} (заказ #{order_id}): {reply_txt}")
    await message.answer("✅ Ответ отправлен.")


@router.callback_query(F.data.startswith("seller_dm:"))
async def cb_seller_dm(callback: CallbackQuery):
    order_id = int(callback.data.split(":")[1])
    order = conn.execute("SELECT * FROM shop_orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Согласиться", callback_data=f"dm_resp:{order_id}:yes"),
         InlineKeyboardButton(text="❌ Отказаться", callback_data=f"dm_resp:{order_id}:no")],
    ])
    await callback.bot.send_message(
        order["buyer_id"],
        "продавец хочет связатся с вами в личных сообщениях и (при покупке вне бота, "
        "поддержка не несет ответственность за утеряные средства и не сможет вам помочь)",
        reply_markup=kb,
    )
    await callback.answer("Запрос отправлен покупателю.")


@router.callback_query(F.data.startswith("dm_resp:"))
async def cb_dm_resp(callback: CallbackQuery):
    _, order_id_s, choice = callback.data.split(":")
    order = conn.execute("SELECT * FROM shop_orders WHERE id = ?", (int(order_id_s),)).fetchone()
    shop = conn.execute("SELECT * FROM shops WHERE id = ?", (order["shop_id"],)).fetchone()
    if choice == "yes":
        buyer_row = conn.execute("SELECT * FROM users WHERE user_id = ?", (callback.from_user.id,)).fetchone()
        uname = format_username(buyer_row, callback.from_user.id)
        await callback.bot.send_message(shop["owner_id"], f"✅ Покупатель согласился на ЛС. Контакт: {uname}")
        await send_clean(callback.bot, callback.message.chat.id, "Вы согласились передать свой контакт продавцу.", reply_markup=back_kb("main"))
    else:
        await callback.bot.send_message(shop["owner_id"], "покупатель отказался")
        await send_clean(callback.bot, callback.message.chat.id, "Вы отказались.", reply_markup=back_kb("main"))
    await callback.answer()


@router.callback_query(F.data.startswith("complete_order:"))
async def cb_complete_order(callback: CallbackQuery):
    order_id = int(callback.data.split(":")[1])
    order = conn.execute("SELECT * FROM shop_orders WHERE id = ?", (order_id,)).fetchone()
    shop = conn.execute("SELECT * FROM shops WHERE id = ?", (order["shop_id"],)).fetchone()
    if not order or order["status"] != "pending":
        await callback.answer("Заказ уже закрыт", show_alert=True)
        return

    uid = callback.from_user.id
    if uid == order["buyer_id"]:
        conn.execute("UPDATE shop_orders SET buyer_done = 1 WHERE id = ?", (order_id,))
    elif uid == shop["owner_id"]:
        conn.execute("UPDATE shop_orders SET seller_done = 1 WHERE id = ?", (order_id,))
    else:
        await callback.answer("Нет прав", show_alert=True)
        return
    conn.commit()

    updated = conn.execute("SELECT * FROM shop_orders WHERE id = ?", (order_id,)).fetchone()
    if updated["buyer_done"] and updated["seller_done"]:
        conn.execute("UPDATE shop_orders SET status = 'completed' WHERE id = ?", (order_id,))
        change_balance(shop["owner_id"], float(updated["total"]))
        conn.commit()
        ACTIVE_ORDER_CHATS.pop(order["buyer_id"], None)
        ACTIVE_ORDER_CHATS.pop(shop["owner_id"], None)
        await callback.bot.send_message(order["buyer_id"], f"🎉 Сделка #{order_id} подтверждена обеими сторонами и завершена!", reply_markup=back_kb("main"))
        await callback.bot.send_message(shop["owner_id"], f"💰 Сделка #{order_id} завершена! На баланс зачислено {updated['total']:.2f} руб.", reply_markup=back_kb("main"))
    else:
        await callback.answer("Ваше подтверждение записано. Ждём вторую сторону.")


# ==============================================================================
# 7. СОБЫТИЯ (В КАЖДОМ СОБЫТИИ МОЖНО ВЫБРАТЬ ТОЛЬКО ОДИН ВАРИАНТ)
# ==============================================================================

def _get_active_event_bet(uid: int, event_id: int) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM bets WHERE user_id = ? AND event_id = ? AND status NOT IN ('cancelled', 'refunded') ORDER BY id DESC LIMIT 1",
        (uid, event_id),
    ).fetchone()


async def _open_events(bot: Bot, chat_id: int, uid: int):
    if get_setting("lock_events", "0") == "1" and not is_admin(uid):
        await send_clean(bot, chat_id, "🔒 Раздел событий временно заблокирован.", reply_markup=back_kb("main"))
        return

    evs = conn.execute("SELECT * FROM events WHERE status = 'open' ORDER BY id ASC").fetchall()
    if not evs:
        await send_clean(bot, chat_id, "📅 Сейчас нет активных событий.", reply_markup=back_kb("main"))
        return

    rows = []
    lines = [
        "🎯 <b>Активные события levin:</b>",
        "<i>В одном событии доступен 1 вариант; в разных событиях можно выбрать по 1 варианту в каждом.</i>\n",
    ]
    for ev in evs:
        ev_id = ev["id"]
        o1 = ev["opt1"] or "Вариант 1"
        o2 = ev["opt2"] or "Вариант 2"
        c1 = ev["coef1"]
        c2 = ev["coef2"]

        existing_bet = _get_active_event_bet(uid, ev_id)
        if existing_bet:
            chosen_label = o1 if existing_bet["option"] == 1 else o2
            lines.append(
                f"• <b>#{ev_id} {ev['name']}</b> — выбран вариант «{chosen_label}» (<b>{existing_bet['amount']:.2f} руб.</b>)"
            )
            mark1 = " ✅" if existing_bet["option"] == 1 else ""
            mark2 = " ✅" if existing_bet["option"] == 2 else ""
        else:
            lines.append(f"• <b>#{ev_id} {ev['name']}</b>: 1) {o1} (x{c1}) | 2) {o2} (x{c2})")
            mark1 = ""
            mark2 = ""

        rows.append([
            InlineKeyboardButton(
                text=f"[{ev['name']}] 1️⃣ {o1} (x{c1}){mark1}",
                callback_data=f"bet_ev:{ev_id}:1",
            )
        ])
        rows.append([
            InlineKeyboardButton(
                text=f"[{ev['name']}] 2️⃣ {o2} (x{c2}){mark2}",
                callback_data=f"bet_ev:{ev_id}:2",
            )
        ])

    rows.append([back_btn("main")])
    await send_clean(
        bot,
        chat_id,
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.message(F.text == "События")
async def menu_events(message: Message):
    await _open_events(message.bot, message.chat.id, message.from_user.id)


@router.callback_query(F.data.startswith("bet_ev:"))
async def cb_bet_ev(callback: CallbackQuery, state: FSMContext):
    _, ev_id_s, opt_s = callback.data.split(":")
    ev_id = int(ev_id_s)
    opt = int(opt_s)

    ev = conn.execute("SELECT * FROM events WHERE id = ? AND status = 'open'", (ev_id,)).fetchone()
    if not ev:
        await callback.answer("Событие уже закрыто", show_alert=True)
        return

    existing_bet = _get_active_event_bet(callback.from_user.id, ev_id)
    if existing_bet:
        await callback.answer("❌ В этом событии уже выбран 1 вариант! Выберите другой вариант в другом событии.", show_alert=True)
        return

    await state.update_data(bet_event_id=ev_id, bet_option=opt)
    await state.set_state(BotStates.event_bet_amount)
    chosen_opt = ev["opt1"] if opt == 1 else ev["opt2"]
    chosen_coef = ev["coef1"] if opt == 1 else ev["coef2"]
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        f"Событие <b>«{ev['name']}»</b>\nВыбран вариант: <b>{chosen_opt} (x{chosen_coef})</b>\nВведите сумму ставки (руб.):",
        reply_markup=back_kb("events"),
    )
    await callback.answer()


@router.message(BotStates.event_bet_amount)
async def fsm_event_bet_amount(message: Message, state: FSMContext):
    try:
        amount = round(float((message.text or "").replace(",", ".")), 2)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await send_clean(message.bot, message.chat.id, "❌ Введите корректную сумму больше 0.", reply_markup=back_kb("events"))
        return

    data = await state.get_data()
    ev_id = data["bet_event_id"]
    opt = data["bet_option"]
    await state.clear()

    existing_bet = _get_active_event_bet(message.from_user.id, ev_id)
    if existing_bet:
        await send_clean(message.bot, message.chat.id, "❌ В этом событии уже выбран 1 вариант. На это же событие второй вариант выбрать нельзя.", reply_markup=back_kb("events"))
        return

    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()
    if user["balance"] < amount:
        await send_clean(message.bot, message.chat.id, "❌ Недостаточно средств на балансе.", reply_markup=back_kb("events"))
        return

    ev = conn.execute("SELECT * FROM events WHERE id = ? AND status = 'open'", (ev_id,)).fetchone()
    if not ev:
        await send_clean(message.bot, message.chat.id, "❌ Событие уже закрыто.", reply_markup=back_kb("events"))
        return

    change_balance(message.from_user.id, -amount)
    conn.execute(
        "INSERT INTO bets(user_id, event_id, option, amount, status) VALUES (?, ?, ?, ?, 'pending')",
        (message.from_user.id, ev["id"], opt, amount),
    )
    conn.commit()
    chosen_opt = ev["opt1"] if opt == 1 else ev["opt2"]
    await send_clean(
        message.bot,
        message.chat.id,
        f"✅ Ставка <b>{amount:.2f} руб.</b> на событие «{ev['name']}» (вариант «{chosen_opt}») принята!",
        reply_markup=back_kb("events"),
    )


# ==============================================================================
# 8. ИГРЫ 1 НА 1 (КМН ДО 5 ПОБЕД + 10 СЕК, МОНЕТКА, КУБИК 1-3 / 1-4)
# ==============================================================================

PVP_INSTRUCTIONS = {
    "rps": (
        "✊✌️🖐 <b>Камень, ножницы, бумага (1 на 1)</b>\n"
        "Правила: игра идёт до 5 побед. На каждый ход даётся до 10 секунд. "
        "Если никто не выбрал или выбрал только один — раунд переигрывается, старое сообщение удаляется."
    ),
    "coin": (
        "🪙 <b>Монетка (1 на 1)</b>\n"
        "Правила: случайно выбирается игрок, который выбирает сторону (Орёл/Решка), "
        "монетка подбрасывается, побеждает угадавший сторону."
    ),
    "dice": (
        "🎲 <b>Кубик (1 на 1)</b>\n"
        "Правила: случайно выбирается игрок, который выбирает диапазон 1-3 или 1-4; "
        "бросается кубик и определяется победитель."
    ),
}


async def _open_pvp(bot: Bot, chat_id: int, uid: int):
    if get_setting("lock_pvp", "0") == "1" and not is_admin(uid):
        await send_clean(bot, chat_id, "🔒 Игры 1 на 1 временно заблокированы.", reply_markup=back_kb("main"))
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✊ Камень, ножницы, бумага", callback_data="pvp_pick:rps")],
        [InlineKeyboardButton(text="🪙 Монетка", callback_data="pvp_pick:coin")],
        [InlineKeyboardButton(text="🎲 Кубик", callback_data="pvp_pick:dice")],
        [back_btn("main")],
    ])
    await send_clean(bot, chat_id, "⚔️ <b>Игры 1 на 1</b>\nВыберите игру:", reply_markup=kb)


@router.message(F.text == "Игра 1 на 1")
async def menu_pvp(message: Message):
    await _open_pvp(message.bot, message.chat.id, message.from_user.id)


@router.callback_query(F.data.startswith("pvp_pick:"))
async def cb_pvp_pick(callback: CallbackQuery, state: FSMContext):
    game = callback.data.split(":")[1]
    uid = callback.from_user.id

    friends = conn.execute(
        "SELECT u.user_id, u.username FROM friends f JOIN users u ON u.user_id = f.friend_id WHERE f.user_id = ?",
        (uid,),
    ).fetchall()

    lines = [PVP_INSTRUCTIONS[game], "\n<b>Ваши друзья:</b>"]
    if friends:
        for fr in friends:
            status_dot = "🟢 в сети" if is_user_online(fr["user_id"]) else "⚪ не в сети"
            uname = format_username(fr, fr["user_id"])
            lines.append(f"• {uname} ({status_dot})")
    else:
        lines.append("• Список друзей пуст")

    await state.update_data(pvp_game=game)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶️ Играть", callback_data="pvp_start_select")],
        [back_btn("pvp")],
    ])
    await send_clean(callback.bot, callback.message.chat.id, "\n".join(lines), reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "pvp_start_select")
async def cb_pvp_start_select(callback: CallbackQuery, state: FSMContext):
    uid = callback.from_user.id
    friends = conn.execute(
        "SELECT u.user_id, u.username FROM friends f JOIN users u ON u.user_id = f.friend_id WHERE f.user_id = ?",
        (uid,),
    ).fetchall()

    buttons = []
    for fr in friends:
        label = format_username(fr, fr["user_id"])
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"pvp_target:{fr['user_id']}")])
    buttons.append([back_btn("pvp")])

    await state.set_state(BotStates.pvp_friend_username)
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        "Выберите друга из списка кнопкой или введите его @username:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


async def _send_pvp_invite(bot: Bot, initiator_id: int, initiator_uname: str, target_id: int, game: str):
    if target_id == initiator_id:
        await send_clean(bot, initiator_id, "❌ Нельзя сыграть с самим собой.", reply_markup=back_kb("pvp"))
        return
    if not is_user_online(target_id):
        await send_clean(bot, initiator_id, "⚠️ Друг сейчас не в сети (был неактивен >5 мин). Попробуйте позже.", reply_markup=back_kb("pvp"))
        return

    match_id = f"{initiator_id}_{target_id}_{int(time.time())}"
    PVP_MATCHES[match_id] = {
        "id": match_id,
        "game": game,
        "p1": initiator_id,
        "p2": target_id,
        "bet": None,
        "proposer": initiator_id,
        "scores": {initiator_id: 0, target_id: 0},
        "round": 0,
        "moves": {},
        "last_msg_ids": {},
    }
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Согласиться", callback_data=f"pvp_inv:{match_id}:yes"),
        InlineKeyboardButton(text="❌ Отказаться", callback_data=f"pvp_inv:{match_id}:no"),
    ]])
    who = f"@{initiator_uname.lstrip('@')}" if initiator_uname else f"ID:{initiator_id}"
    await bot.send_message(
        target_id,
        f"🎮 Игрок {who} приглашает вас в игру 1 на 1 ({game.upper()})!",
        reply_markup=kb,
    )
    await send_clean(bot, initiator_id, "📨 Запрос на игру отправлен другу. Ожидаем ответ...", reply_markup=back_kb("pvp"))


@router.callback_query(F.data.startswith("pvp_target:"))
async def cb_pvp_target(callback: CallbackQuery, state: FSMContext):
    target_id = int(callback.data.split(":")[1])
    data = await state.get_data()
    await state.clear()
    await _send_pvp_invite(callback.bot, callback.from_user.id, callback.from_user.username or "", target_id, data.get("pvp_game", "rps"))
    await callback.answer()


@router.message(BotStates.pvp_friend_username)
async def fsm_pvp_friend_username(message: Message, state: FSMContext):
    target_row = get_user_by_username(message.text or "")
    data = await state.get_data()
    await state.clear()
    if not target_row:
        await send_clean(message.bot, message.chat.id, "❌ Пользователь с таким @username не найден в боте.", reply_markup=back_kb("pvp"))
        return
    await _send_pvp_invite(message.bot, message.from_user.id, message.from_user.username or "", target_row["user_id"], data.get("pvp_game", "rps"))


@router.callback_query(F.data.startswith("pvp_inv:"))
async def cb_pvp_inv(callback: CallbackQuery, state: FSMContext):
    _, match_id, resp = callback.data.split(":")
    match = PVP_MATCHES.get(match_id)
    if not match:
        await callback.answer("Приглашение устарело", show_alert=True)
        return
    if resp == "no":
        PVP_MATCHES.pop(match_id, None)
        await callback.bot.send_message(match["p1"], "❌ Друг отказался от игры.")
        await callback.message.edit_text("Вы отказались от игры.")
        await callback.answer()
        return

    await state.update_data(pvp_match_id=match_id)
    await state.set_state(BotStates.pvp_bet_input)
    await send_clean(callback.bot, callback.message.chat.id, f"✅ Приглашение принято! Введите сумму ставки (от {MIN_PVP_BET:.0f} руб.):", reply_markup=back_kb("pvp"))
    await callback.answer()


@router.message(BotStates.pvp_bet_input)
async def fsm_pvp_bet_input(message: Message, state: FSMContext):
    try:
        bet = round(float((message.text or "").replace(",", ".")), 2)
        if bet < MIN_PVP_BET:
            raise ValueError
    except ValueError:
        await send_clean(message.bot, message.chat.id, f"❌ Минимальная ставка — {MIN_PVP_BET:.0f} руб.", reply_markup=back_kb("pvp"))
        return

    data = await state.get_data()
    match_id = data.get("pvp_match_id")
    match = PVP_MATCHES.get(match_id)
    await state.clear()
    if not match:
        return

    match["bet"] = bet
    other_id = match["p2"] if message.from_user.id == match["p1"] else match["p1"]
    match["proposer"] = message.from_user.id

    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Согласиться", callback_data=f"pvp_bet_ok:{match_id}"),
        InlineKeyboardButton(text="✏️ Изменить ставку", callback_data=f"pvp_bet_chg:{match_id}"),
    ]])
    await message.bot.send_message(
        other_id,
        f"💰 Предложена ставка: <b>{bet:.2f} руб.</b>\nСогласны?",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await send_clean(message.bot, message.chat.id, "📨 Ставка отправлена сопернику.", reply_markup=back_kb("pvp"))


@router.callback_query(F.data.startswith("pvp_bet_chg:"))
async def cb_pvp_bet_chg(callback: CallbackQuery, state: FSMContext):
    match_id = callback.data.split(":")[1]
    await state.update_data(pvp_match_id=match_id)
    await state.set_state(BotStates.pvp_bet_input)
    await send_clean(callback.bot, callback.message.chat.id, f"Введите новую сумму ставки (от {MIN_PVP_BET:.0f} руб.):", reply_markup=back_kb("pvp"))
    await callback.answer()


@router.callback_query(F.data.startswith("pvp_bet_ok:"))
async def cb_pvp_bet_ok(callback: CallbackQuery):
    match_id = callback.data.split(":")[1]
    match = PVP_MATCHES.get(match_id)
    if not match or not match["bet"]:
        await callback.answer("Матч не найден", show_alert=True)
        return

    bet = float(match["bet"])
    u1 = conn.execute("SELECT balance FROM users WHERE user_id = ?", (match["p1"],)).fetchone()
    u2 = conn.execute("SELECT balance FROM users WHERE user_id = ?", (match["p2"],)).fetchone()
    if u1["balance"] < bet or u2["balance"] < bet:
        await send_clean(callback.bot, callback.message.chat.id, "❌ У одного из игроков недостаточно средств для этой ставки.", reply_markup=back_kb("pvp"))
        PVP_MATCHES.pop(match_id, None)
        return

    change_balance(match["p1"], -bet)
    change_balance(match["p2"], -bet)
    await callback.answer("Ставка подтверждена! Игра начинается.")

    game = match["game"]
    if game == "rps":
        await _start_rps_round(callback.bot, match)
    elif game == "coin":
        await _start_coin_game(callback.bot, match)
    elif game == "dice":
        await _start_dice_game(callback.bot, match)


async def _finish_pvp_match(bot: Bot, match: dict, winner_id: int, summary: str):
    bet = float(match["bet"])
    bank = round(bet * 2, 2)
    change_balance(winner_id, bank)

    p1, p2 = match["p1"], match["p2"]
    s1, s2 = match["scores"][p1], match["scores"][p2]
    log_game(p1, f"pvp_{match['game']}", bet, bank if winner_id == p1 else 0.0, f"vs={p2}, {s1}:{s2} ({summary})")
    log_game(p2, f"pvp_{match['game']}", bet, bank if winner_id == p2 else 0.0, f"vs={p1}, {s2}:{s1} ({summary})")

    PVP_MATCHES.pop(match["id"], None)
    await bot.send_message(p1, f"🏁 {summary}\n🏆 Победитель забирает <b>{bank:.2f} руб.!</b>", reply_markup=back_kb("pvp"), parse_mode="HTML")
    await bot.send_message(p2, f"🏁 {summary}\n🏆 Победитель забирает <b>{bank:.2f} руб.!</b>", reply_markup=back_kb("pvp"), parse_mode="HTML")


async def _start_rps_round(bot: Bot, match: dict):
    match["round"] += 1
    match["moves"] = {}
    rnd = match["round"]
    p1, p2 = match["p1"], match["p2"]

    for uid, mid in list(match["last_msg_ids"].items()):
        try:
            await bot.delete_message(uid, mid)
        except Exception:
            pass
    match["last_msg_ids"] = {}

    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✊ Камень", callback_data=f"rps_mv:{match['id']}:{rnd}:rock"),
        InlineKeyboardButton(text="✌️ Ножницы", callback_data=f"rps_mv:{match['id']}:{rnd}:scissors"),
        InlineKeyboardButton(text="🖐 Бумага", callback_data=f"rps_mv:{match['id']}:{rnd}:paper"),
    ]])
    header = (
        f"✊✌️🖐 <b>Камень, ножницы, бумага — Раунд {rnd}</b>\n"
        f"Счёт: {match['scores'][p1]} : {match['scores'][p2]} (до 5 побед)\n"
        f"⏱ У вас 10 секунд на выбор!"
    )
    m1 = await bot.send_message(p1, header, reply_markup=kb, parse_mode="HTML")
    m2 = await bot.send_message(p2, header, reply_markup=kb, parse_mode="HTML")
    match["last_msg_ids"] = {p1: m1.message_id, p2: m2.message_id}

    async def timer_check(expected_round: int):
        await asyncio.sleep(10)
        cur_match = PVP_MATCHES.get(match["id"])
        if not cur_match or cur_match["round"] != expected_round:
            return
        if len(cur_match["moves"]) < 2:
            await bot.send_message(p1, "🔄 Время вышло или выбрал только один — раунд переигрывается!")
            await bot.send_message(p2, "🔄 Время вышло или выбрал только один — раунд переигрывается!")
            await _start_rps_round(bot, cur_match)

    asyncio.create_task(timer_check(rnd))


@router.callback_query(F.data.startswith("rps_mv:"))
async def cb_rps_mv(callback: CallbackQuery):
    _, match_id, rnd_s, move = callback.data.split(":")
    match = PVP_MATCHES.get(match_id)
    if not match or match["round"] != int(rnd_s):
        await callback.answer("Раунд уже завершён", show_alert=True)
        return

    uid = callback.from_user.id
    if uid not in (match["p1"], match["p2"]):
        return
    if uid in match["moves"]:
        await callback.answer("Вы уже сделали выбор", show_alert=True)
        return

    match["moves"][uid] = move
    await callback.answer("Выбор принят!")

    if len(match["moves"]) == 2:
        p1, p2 = match["p1"], match["p2"]
        m1, m2 = match["moves"][p1], match["moves"][p2]
        beats = {"rock": "scissors", "scissors": "paper", "paper": "rock"}
        names = {"rock": "✊ Камень", "scissors": "✌️ Ножницы", "paper": "🖐 Бумага"}

        if m1 == m2:
            res_txt = f"Ничья ({names[m1]} vs {names[m2]}). Раунд переигрывается!"
        elif beats[m1] == m2:
            match["scores"][p1] += 1
            res_txt = f"{names[m1]} бьёт {names[m2]}! Очко игроку 1."
        else:
            match["scores"][p2] += 1
            res_txt = f"{names[m2]} бьёт {names[m1]}! Очко игроку 2."

        await callback.bot.send_message(p1, res_txt)
        await callback.bot.send_message(p2, res_txt)

        if match["scores"][p1] >= 5:
            await _finish_pvp_match(callback.bot, match, p1, f"Победа по КМН со счётом {match['scores'][p1]}:{match['scores'][p2]}")
        elif match["scores"][p2] >= 5:
            await _finish_pvp_match(callback.bot, match, p2, f"Победа по КМН со счётом {match['scores'][p2]}:{match['scores'][p1]}")
        else:
            await _start_rps_round(callback.bot, match)


async def _start_coin_game(bot: Bot, match: dict):
    chooser = random.choice([match["p1"], match["p2"]])
    match["chooser"] = chooser
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🦅 Орёл", callback_data=f"coin_side:{match['id']}:heads"),
        InlineKeyboardButton(text="🌕 Решка", callback_data=f"coin_side:{match['id']}:tails"),
    ]])
    await bot.send_message(chooser, "🪙 Рандом выбрал вас! Выберите сторону монетки:", reply_markup=kb)
    other = match["p2"] if chooser == match["p1"] else match["p1"]
    await bot.send_message(other, "🪙 Соперник выбирает сторону монетки...")


@router.callback_query(F.data.startswith("coin_side:"))
async def cb_coin_side(callback: CallbackQuery):
    _, match_id, side = callback.data.split(":")
    match = PVP_MATCHES.get(match_id)
    if not match or callback.from_user.id != match.get("chooser"):
        return
    await callback.answer()

    msg = await callback.message.answer("🪙 Подбрасываем монетку...")
    for frame in ("🪙 /", "🪙 —", "🪙 \\", "🪙 |"):
        await asyncio.sleep(0.35)
        try:
            await msg.edit_text(f"{frame} Подбрасываем...")
        except Exception:
            pass

    outcome = random.choice(["heads", "tails"])
    side_ru = {"heads": "Орёл", "tails": "Решка"}
    chooser = match["chooser"]
    other = match["p2"] if chooser == match["p1"] else match["p1"]
    winner = chooser if outcome == side else other
    await _finish_pvp_match(callback.bot, match, winner, f"Выпало: {side_ru[outcome]} (выбор: {side_ru[side]})")


async def _start_dice_game(bot: Bot, match: dict):
    chooser = random.choice([match["p1"], match["p2"]])
    match["chooser"] = chooser
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎲 Диапазон 1–3", callback_data=f"dice_rng:{match['id']}:3"),
        InlineKeyboardButton(text="🎲 Диапазон 1–4", callback_data=f"dice_rng:{match['id']}:4"),
    ]])
    await bot.send_message(chooser, "🎲 Рандом выбрал вас! Выберите диапазон 1-3 или 1-4:", reply_markup=kb)
    other = match["p2"] if chooser == match["p1"] else match["p1"]
    await bot.send_message(other, "🎲 Соперник выбирает диапазон кубика...")


@router.callback_query(F.data.startswith("dice_rng:"))
async def cb_dice_rng(callback: CallbackQuery):
    _, match_id, rng_s = callback.data.split(":")
    rng_max = int(rng_s)
    match = PVP_MATCHES.get(match_id)
    if not match or callback.from_user.id != match.get("chooser"):
        return
    await callback.answer()

    msg = await callback.message.answer("🎲 Бросаем кубик...")
    for _ in range(3):
        await asyncio.sleep(0.35)
        try:
            await msg.edit_text(f"🎲 Выпадает число: {random.randint(1, 6)}...")
        except Exception:
            pass

    roll = random.randint(1, 6)
    chooser = match["chooser"]
    other = match["p2"] if chooser == match["p1"] else match["p1"]
    winner = chooser if roll <= rng_max else other
    await _finish_pvp_match(callback.bot, match, winner, f"Выпало {roll} при диапазоне 1–{rng_max}")


# ==============================================================================
# 9. ОДИНОЧНЫЕ ИГРЫ: РУЛЕТКА, UPGRADER (С АНИМАЦИЕЙ), РАКЕТА (С АНИМАЦИЕЙ И СТОПОМ)
# ==============================================================================

async def _open_single_games(bot: Bot, chat_id: int, uid: int):
    if get_setting("lock_single", "0") == "1" and not is_admin(uid):
        await send_clean(bot, chat_id, "🔒 Одиночные игры временно заблокированы.", reply_markup=back_kb("main"))
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎡 Рулетка", callback_data="sg_info:roulette")],
        [InlineKeyboardButton(text="⚡ Upgrader", callback_data="sg_info:upgrader")],
        [InlineKeyboardButton(text="🚀 Ракета", callback_data="sg_info:rocket")],
        [back_btn("main")],
    ])
    await send_clean(bot, chat_id, "🎰 <b>Одиночные игры levin</b>\nВыберите игру:", reply_markup=kb)


@router.message(F.text == "Одиночные игры")
async def menu_single_games(message: Message):
    await _open_single_games(message.bot, message.chat.id, message.from_user.id)


@router.callback_query(F.data.startswith("sg_info:"))
async def cb_sg_info(callback: CallbackQuery):
    game = callback.data.split(":")[1]
    texts = {
        "roulette": (
            "🎡 <b>Рулетка</b>\n"
            "Инструкция: выберите цвет (Красное, Чёрное или Зелёное) и введите ставку. "
            "Колесо прокрутится и определит исход!"
        ),
        "upgrader": (
            "⚡ <b>Upgrader</b>\n"
            "Инструкция: выберите сумму ставки и укажите желаемую сумму выигрыша. "
            "Шанс зависит от соотношения ставки к цели!"
        ),
        "rocket": (
            "🚀 <b>Ракета</b>\n"
            "Инструкция: сделайте ставку и следите за полётом ракеты. Множитель растёт от 1.1x до 3.0x — "
            "нажмите «Забрать выигрыш» до взрыва!"
        ),
    }
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶️ Играть", callback_data=f"sg_play:{game}")],
        [back_btn("single")],
    ])
    await send_clean(callback.bot, callback.message.chat.id, texts[game], reply_markup=kb)
    await callback.answer()


# --- РУЛЕТКА ---
@router.callback_query(F.data == "sg_play:roulette")
async def cb_play_roulette(callback: CallbackQuery, state: FSMContext):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🔴 Красное", callback_data="rl_col:red"),
            InlineKeyboardButton(text="⚫ Чёрное", callback_data="rl_col:black"),
            InlineKeyboardButton(text="🟢 Зелёное", callback_data="rl_col:green"),
        ],
        [back_btn("single")],
    ])
    await send_clean(callback.bot, callback.message.chat.id, "Выберите цвет:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("rl_col:"))
async def cb_rl_col(callback: CallbackQuery, state: FSMContext):
    color = callback.data.split(":")[1]
    await state.update_data(rl_color=color)
    await state.set_state(BotStates.single_roulette_bet)
    await send_clean(callback.bot, callback.message.chat.id, "Введите сумму ставки:", reply_markup=back_kb("single"))
    await callback.answer()


@router.message(BotStates.single_roulette_bet)
async def fsm_rl_bet(message: Message, state: FSMContext):
    try:
        bet = round(float((message.text or "").replace(",", ".")), 2)
        if bet <= 0:
            raise ValueError
    except ValueError:
        await send_clean(message.bot, message.chat.id, "❌ Введите сумму больше 0.", reply_markup=back_kb("single"))
        return

    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()
    if user["balance"] < bet:
        await state.clear()
        await send_clean(message.bot, message.chat.id, "❌ Недостаточно средств.", reply_markup=back_kb("single"))
        return

    data = await state.get_data()
    pick = data["rl_color"]
    await state.clear()
    change_balance(message.from_user.id, -bet)

    circle_frames = [
        "🔴 ➡️ ⚫ ➡️ 🟢 ➡️ ⚫ ➡️ 🔴",
        "⚫ ➡️ 🟢 ➡️ ⚫ ➡️ 🔴 ➡️ ⚫",
        "🟢 ➡️ ⚫ ➡️ 🔴 ➡️ ⚫ ➡️ 🟢",
        "⚫ ➡️ 🔴 ➡️ ⚫ ➡️ 🟢 ➡️ 🔴",
    ]
    anim_msg = await send_clean(message.bot, message.chat.id, f"🎡 Крутим рулетку...\n{circle_frames[0]}")
    for f_txt in circle_frames[1:]:
        await asyncio.sleep(0.35)
        try:
            await anim_msg.edit_text(f"🎡 Крутим рулетку...\n{f_txt}")
        except Exception:
            pass

    colors = ["black", "red", "green"]
    weights = [ROULETTE_WEIGHTS["black"], ROULETTE_WEIGHTS["red"], ROULETTE_WEIGHTS["green"]]
    out = random.choices(colors, weights=weights, k=1)[0]
    emoji_map = {"red": "🔴 Красное", "black": "⚫ Чёрное", "green": "🟢 Зелёное"}

    payout = round(bet * ROULETTE_MULTS[out], 2) if out == pick else 0.0
    if payout > 0:
        change_balance(message.from_user.id, payout)
    log_game(message.from_user.id, "roulette", bet, payout, f"pick={pick}, out={out}")

    res_line = f"🎉 Вы выиграли <b>{payout:.2f} руб.!</b>" if payout > 0 else "😢 Вы проиграли ставку."
    kb_after = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Играть ещё", callback_data="sg_play:roulette")],
        [back_btn("single")],
    ])
    await anim_msg.edit_text(f"Выпало: <b>{emoji_map[out]}</b>\n{res_line}", reply_markup=kb_after, parse_mode="HTML")


# --- UPGRADER (С АНИМАЦИЕЙ) ---
@router.callback_query(F.data == "sg_play:upgrader")
async def cb_play_upgrader(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.single_upgrader_bet)
    await send_clean(callback.bot, callback.message.chat.id, "⚡ Введите сумму ставки:", reply_markup=back_kb("single"))
    await callback.answer()


@router.message(BotStates.single_upgrader_bet)
async def fsm_upgrader_bet(message: Message, state: FSMContext):
    try:
        bet = round(float((message.text or "").replace(",", ".")), 2)
        if bet <= 0:
            raise ValueError
    except ValueError:
        await send_clean(message.bot, message.chat.id, "❌ Введите сумму больше 0.", reply_markup=back_kb("single"))
        return

    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()
    if user["balance"] < bet:
        await state.clear()
        await send_clean(message.bot, message.chat.id, "❌ Недостаточно средств.", reply_markup=back_kb("single"))
        return

    await state.update_data(upg_bet=bet)
    await state.set_state(BotStates.single_upgrader_target)
    await send_clean(message.bot, message.chat.id, "🎯 Сколько вы хотите получить (целевая сумма выигрыша в руб.)?", reply_markup=back_kb("single"))


def _upgrader_bar(pos_pct: float, win_zone_pct: float) -> str:
    slots = 10
    win_slots = max(1, min(slots, round((win_zone_pct / 100.0) * slots)))
    pointer_idx = max(0, min(slots - 1, int((pos_pct / 100.0) * slots)))
    bar = []
    for i in range(slots):
        in_win = i < win_slots
        if i == pointer_idx:
            bar.append("🎯")
        elif in_win:
            bar.append("🟩")
        else:
            bar.append("🟥")
    return "".join(bar)


@router.message(BotStates.single_upgrader_target)
async def fsm_upgrader_target(message: Message, state: FSMContext):
    try:
        target = round(float((message.text or "").replace(",", ".")), 2)
        if target <= 0:
            raise ValueError
    except ValueError:
        await send_clean(message.bot, message.chat.id, "❌ Введите корректную сумму.", reply_markup=back_kb("single"))
        return

    data = await state.get_data()
    bet = float(data["upg_bet"])
    await state.clear()

    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()
    if user["balance"] < bet:
        await send_clean(message.bot, message.chat.id, "❌ Недостаточно средств.", reply_markup=back_kb("single"))
        return

    if target <= bet:
        await send_clean(message.bot, message.chat.id, "❌ Желаемая сумма должна быть больше ставки.", reply_markup=back_kb("single"))
        return

    change_balance(message.from_user.id, -bet)
    final_chance = min(89.5, max(1.0, (bet / target) * 90.0))

    roll = random.uniform(0, 100)
    won = roll <= final_chance
    payout = target if won else 0.0
    if won:
        change_balance(message.from_user.id, payout)

    log_game(message.from_user.id, "upgrader", bet, payout, f"target={target:.2f}, chance={final_chance:.1f}%")

    anim_msg = await send_clean(
        message.bot,
        message.chat.id,
        f"⚡ <b>Запуск Upgrader...</b>\n"
        f"Цель: <b>{target:.2f} руб.</b> | Шанс: <b>{final_chance:.1f}%</b>\n"
        f"{_upgrader_bar(10.0, final_chance)}",
    )

    anim_positions = [22.0, 54.0, 81.0, roll]
    for idx, pos in enumerate(anim_positions):
        await asyncio.sleep(0.4)
        status_label = "Завершаем прокрут..." if idx == len(anim_positions) - 1 else "Наводим шкалу..."
        try:
            await anim_msg.edit_text(
                f"⚡ <b>{status_label}</b>\n"
                f"Цель: <b>{target:.2f} руб.</b> | Шанс: <b>{final_chance:.1f}%</b>\n"
                f"{_upgrader_bar(pos, final_chance)}",
                parse_mode="HTML",
            )
        except Exception:
            pass

    kb_after = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Играть ещё", callback_data="sg_play:upgrader")],
        [back_btn("single")],
    ])
    if won:
        await anim_msg.edit_text(
            f"⚡ <b>Успех!</b> Шанс был {final_chance:.1f}% (выпало {roll:.1f}%).\n"
            f"Вы получили <b>{payout:.2f} руб.!</b>\n"
            f"{_upgrader_bar(roll, final_chance)}",
            reply_markup=kb_after,
            parse_mode="HTML",
        )
    else:
        await anim_msg.edit_text(
            f"💥 <b>Неудача!</b> Шанс был {final_chance:.1f}% (выпало {roll:.1f}%).\n"
            f"Ставка сгорела.\n"
            f"{_upgrader_bar(roll, final_chance)}",
            reply_markup=kb_after,
            parse_mode="HTML",
        )


# --- РАКЕТА (ТЕЛЕМЕТРИЯ + РАБОЧАЯ КНОПКА «СТОП / ЗАБРАТЬ») ---
@router.callback_query(F.data == "sg_play:rocket")
async def cb_play_rocket(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.single_rocket_bet)
    await send_clean(callback.bot, callback.message.chat.id, "🚀 Введите сумму ставки:", reply_markup=back_kb("single"))
    await callback.answer()


def _rocket_telemetry_bar(mult: float, crashed: bool = False, stopped: bool = False) -> str:
    ratio = max(0.0, min(1.0, (mult - ROCKET_MIN_MULT) / (ROCKET_MAX_MULT - ROCKET_MIN_MULT)))
    filled = max(1, min(10, round(ratio * 10)))
    if crashed:
        head = "💥"
    elif stopped:
        head = "🛑"
    else:
        head = "🚀"
    track = "🔥" * (filled - 1) + head + "·" * (10 - filled)
    alt_km = round(ratio * 100, 1)
    return f"Высота: <b>{alt_km} км</b>\n<code>[{track}]</code>"


@router.message(BotStates.single_rocket_bet)
async def fsm_rocket_bet(message: Message, state: FSMContext):
    try:
        bet = round(float((message.text or "").replace(",", ".")), 2)
        if bet <= 0:
            raise ValueError
    except ValueError:
        await send_clean(message.bot, message.chat.id, "❌ Введите сумму больше 0.", reply_markup=back_kb("single"))
        return

    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()
    if user["balance"] < bet:
        await state.clear()
        await send_clean(message.bot, message.chat.id, "❌ Недостаточно средств.", reply_markup=back_kb("single"))
        return

    await state.clear()
    change_balance(message.from_user.id, -bet)

    tier_range = random.choices([t[0] for t in ROCKET_TIERS], weights=[t[1] for t in ROCKET_TIERS], k=1)[0]
    crash_mult = round(random.uniform(tier_range[0], tier_range[1]), 1)
    crash_mult = min(ROCKET_MAX_MULT, max(ROCKET_MIN_MULT, crash_mult))

    state_holder = {
        "cashed_out": False,
        "cash_mult": None,
        "cur_mult": ROCKET_MIN_MULT,
    }
    rocket_id = f"{message.from_user.id}_{int(time.time() * 1000)}"
    ACTIVE_ROCKETS[rocket_id] = state_holder

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛑 Забрать выигрыш", callback_data=f"rkt_cash:{rocket_id}")],
    ])
    msg = await send_clean(
        message.bot,
        message.chat.id,
        f"🚀 <b>Ракета в полёте!</b>\n"
        f"Множитель: <b>{ROCKET_MIN_MULT:.1f}x</b> | Потенциал: <b>{bet * ROCKET_MIN_MULT:.2f} руб.</b>\n"
        f"{_rocket_telemetry_bar(ROCKET_MIN_MULT)}",
        reply_markup=kb,
    )

    cur = ROCKET_MIN_MULT
    while cur <= crash_mult + 0.001:
        if state_holder["cashed_out"]:
            break
        state_holder["cur_mult"] = cur
        try:
            await msg.edit_text(
                f"🚀 <b>Ракета в полёте!</b>\n"
                f"Множитель: <b>{cur:.1f}x</b> | Потенциал: <b>{bet * cur:.2f} руб.</b>\n"
                f"{_rocket_telemetry_bar(cur)}",
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception:
            pass
        await asyncio.sleep(0.45)
        cur = round(cur + 0.2, 1)

    ACTIVE_ROCKETS.pop(rocket_id, None)

    kb_after = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Играть ещё", callback_data="sg_play:rocket")],
        [back_btn("single")],
    ])
    if state_holder["cashed_out"] and state_holder["cash_mult"] is not None:
        win_mult = float(state_holder["cash_mult"])
        payout = round(bet * win_mult, 2)
        change_balance(message.from_user.id, payout)
        log_game(message.from_user.id, "rocket", bet, payout, f"stop={win_mult:.1f}x (crash={crash_mult:.1f}x)")
        await msg.edit_text(
            f"🛑 <b>Вы забрали выигрыш на {win_mult:.1f}x!</b>\n"
            f"Выплата: <b>{payout:.2f} руб.</b> (взрыв был на {crash_mult:.1f}x)\n"
            f"{_rocket_telemetry_bar(win_mult, stopped=True)}",
            reply_markup=kb_after,
            parse_mode="HTML",
        )
    else:
        log_game(message.from_user.id, "rocket", bet, 0.0, f"crash={crash_mult:.1f}x")
        await msg.edit_text(
            f"💥 <b>Ракета взорвалась на {crash_mult:.1f}x!</b>\n"
            f"Ставка <b>{bet:.2f} руб.</b> сгорела.\n"
            f"{_rocket_telemetry_bar(crash_mult, crashed=True)}",
            reply_markup=kb_after,
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("rkt_cash:"))
async def cb_rkt_cash(callback: CallbackQuery):
    rocket_id = callback.data.split(":")[1]
    holder = ACTIVE_ROCKETS.get(rocket_id)
    if not holder or holder["cashed_out"]:
        await callback.answer("Уже поздно или уже забрано!", show_alert=True)
        return
    mult_val = float(holder.get("cur_mult") or ROCKET_MIN_MULT)
    holder["cashed_out"] = True
    holder["cash_mult"] = mult_val
    await callback.answer(f"Забрано на {mult_val:.1f}x!")


# ==============================================================================
# 10. ДРУЗЬЯ, ПРОМОКОДЫ, ПОПОЛНЕНИЕ И ПРОФИЛЬ (РЕФЕРАЛЫ + ВЫВОД)
# ==============================================================================

@router.message(F.text == "Добавить в друзья")
async def menu_add_friend(message: Message, state: FSMContext):
    await state.set_state(BotStates.add_friend_username)
    await send_clean(message.bot, message.chat.id, "👥 Введите @username пользователя, которого хотите добавить в друзья:", reply_markup=back_kb("main"))


@router.message(BotStates.add_friend_username)
async def fsm_add_friend_username(message: Message, state: FSMContext):
    target = get_user_by_username(message.text or "")
    await state.clear()
    if not target:
        await send_clean(message.bot, message.chat.id, "❌ Пользователь не найден.", reply_markup=back_kb("main"))
        return
    if target["user_id"] == message.from_user.id:
        await send_clean(message.bot, message.chat.id, "❌ Нельзя добавить самого себя.", reply_markup=back_kb("main"))
        return

    conn.execute(
        "INSERT OR IGNORE INTO friend_requests(from_user_id, to_user_id, status) VALUES (?, ?, 'pending')",
        (message.from_user.id, target["user_id"]),
    )
    conn.commit()
    req_row = conn.execute(
        "SELECT id FROM friend_requests WHERE from_user_id = ? AND to_user_id = ?",
        (message.from_user.id, target["user_id"]),
    ).fetchone()

    sender_row = conn.execute("SELECT * FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()
    uname = format_username(sender_row, message.from_user.id)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Согласиться", callback_data=f"fr_resp:{req_row['id']}:yes"),
        InlineKeyboardButton(text="❌ Отказаться", callback_data=f"fr_resp:{req_row['id']}:no"),
    ]])
    try:
        await message.bot.send_message(target["user_id"], f"вас хочет добавить в друзья {uname}", reply_markup=kb)
        await send_clean(message.bot, message.chat.id, "📨 Запрос в друзья отправлен!", reply_markup=back_kb("main"))
    except Exception:
        await send_clean(message.bot, message.chat.id, "⚠️ Не удалось отправить уведомление пользователю.", reply_markup=back_kb("main"))


@router.callback_query(F.data.startswith("fr_resp:"))
async def cb_fr_resp(callback: CallbackQuery):
    _, req_id_s, choice = callback.data.split(":")
    req = conn.execute("SELECT * FROM friend_requests WHERE id = ?", (int(req_id_s),)).fetchone()
    if not req:
        await callback.answer("Запрос не найден", show_alert=True)
        return
    if choice == "yes":
        conn.execute("INSERT OR IGNORE INTO friends(user_id, friend_id) VALUES (?, ?)", (req["from_user_id"], req["to_user_id"]))
        conn.execute("INSERT OR IGNORE INTO friends(user_id, friend_id) VALUES (?, ?)", (req["to_user_id"], req["from_user_id"]))
        conn.execute("UPDATE friend_requests SET status = 'accepted' WHERE id = ?", (req["id"],))
        conn.commit()
        await callback.bot.send_message(req["from_user_id"], "✅ Пользователь принял ваш запрос в друзья!")
        await send_clean(callback.bot, callback.message.chat.id, "Вы добавили пользователя в друзья.", reply_markup=back_kb("main"))
    else:
        conn.execute("UPDATE friend_requests SET status = 'declined' WHERE id = ?", (req["id"],))
        conn.commit()
        await send_clean(callback.bot, callback.message.chat.id, "Запрос в друзья отклонён.", reply_markup=back_kb("main"))
    await callback.answer()


@router.message(F.text == "Ввести промокод")
async def menu_promo(message: Message, state: FSMContext):
    await state.set_state(BotStates.promo_input)
    await send_clean(message.bot, message.chat.id, "🎁 Введите промокод:", reply_markup=back_kb("main"))


@router.message(BotStates.promo_input)
async def fsm_promo_input(message: Message, state: FSMContext):
    code = (message.text or "").strip().upper()
    await state.clear()
    promo = conn.execute("SELECT * FROM promocodes WHERE UPPER(code) = ? AND active = 1", (code,)).fetchone()
    if not promo:
        await send_clean(message.bot, message.chat.id, "❌ Промокод не найден или неактивен.", reply_markup=back_kb("main"))
        return
    if promo["expires_at"] and time.time() > float(promo["expires_at"]):
        await send_clean(message.bot, message.chat.id, "❌ Срок действия промокода истёк.", reply_markup=back_kb("main"))
        return
    if conn.execute("SELECT 1 FROM promo_uses WHERE user_id = ? AND promo_id = ?", (message.from_user.id, promo["id"])).fetchone():
        await send_clean(message.bot, message.chat.id, "❌ Вы уже использовали этот промокод.", reply_markup=back_kb("main"))
        return

    if promo["is_special"]:
        await send_clean(message.bot, message.chat.id, "этот промокод работает только при пополнеии", reply_markup=back_kb("main"))
        return

    conn.execute("INSERT INTO promo_uses(user_id, promo_id) VALUES (?, ?)", (message.from_user.id, promo["id"]))
    change_balance(message.from_user.id, float(promo["amount"]))
    conn.commit()
    await send_clean(
        message.bot,
        message.chat.id,
        f"🎉 Промокод активирован! На баланс начислено <b>{promo['amount']:.2f} руб.</b>",
        reply_markup=back_kb("main"),
    )


@router.message(F.text == "Пополнить")
async def menu_deposit(message: Message, state: FSMContext):
    await state.set_state(BotStates.deposit_amount)
    await send_clean(
        message.bot,
        message.chat.id,
        f"💳 Введите сумму пополнения (комиссия пополнения {DEPOSIT_FEE_PCT:.0f}%):",
        reply_markup=back_kb("main"),
    )


@router.message(BotStates.deposit_amount)
async def fsm_deposit_amount(message: Message, state: FSMContext):
    try:
        raw_amount = round(float((message.text or "").replace(",", ".")), 2)
        if raw_amount <= 0:
            raise ValueError
    except ValueError:
        await send_clean(message.bot, message.chat.id, "❌ Введите корректную сумму больше 0.", reply_markup=back_kb("main"))
        return

    credited = round(raw_amount * (1.0 - DEPOSIT_FEE_PCT / 100.0), 2)
    cur = conn.execute(
        "INSERT INTO deposits(user_id, amount, status) VALUES (?, ?, 'pending')",
        (message.from_user.id, credited),
    )
    dep_id = cur.lastrowid
    conn.commit()
    await state.clear()

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Я перевел", callback_data=f"dep_paid:{dep_id}"),
         InlineKeyboardButton(text="❌ Отменить пополнение", callback_data=f"dep_cancel:{dep_id}")],
        [back_btn("main")],
    ])
    pay_line = f"Реквизиты для перевода: <code>{PAY_DETAILS}</code>\n" if PAY_DETAILS else ""
    await send_clean(
        message.bot,
        message.chat.id,
        f"💳 Пополнение на сумму <b>{raw_amount:.2f} руб.</b>\n"
        f"{pay_line}"
        f"К зачислению после комиссии {DEPOSIT_FEE_PCT:.0f}%: <b>{credited:.2f} руб.</b>",
        reply_markup=kb,
    )


@router.callback_query(F.data.startswith("dep_cancel:"))
async def cb_dep_cancel(callback: CallbackQuery):
    dep_id = int(callback.data.split(":")[1])
    conn.execute("UPDATE deposits SET status = 'cancelled' WHERE id = ? AND user_id = ?", (dep_id, callback.from_user.id))
    conn.commit()
    await send_clean(callback.bot, callback.message.chat.id, "❌ Пополнение отменено.", reply_markup=back_kb("main"))
    await callback.answer()


@router.callback_query(F.data.startswith("dep_paid:"))
async def cb_dep_paid(callback: CallbackQuery):
    dep_id = int(callback.data.split(":")[1])
    dep = conn.execute("SELECT * FROM deposits WHERE id = ?", (dep_id,)).fetchone()
    if not dep:
        return
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        "запрос отправлен, одобрение может осуществлятся до 30 минут, в редких случаях до нескольких часов",
        reply_markup=back_kb("main"),
    )
    await callback.answer()

    user_row = conn.execute("SELECT * FROM users WHERE user_id = ?", (dep["user_id"],)).fetchone()
    uname = format_username(user_row, dep["user_id"])
    kb_adm = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"adm_dep:{dep_id}:approved"),
        InlineKeyboardButton(text="❌ Отказать", callback_data=f"adm_dep:{dep_id}:declined"),
    ]])
    for aid in ADMIN_IDS:
        try:
            await callback.bot.send_message(
                aid,
                f"💳 Заявка на пополнение #{dep_id}\nПользователь: {uname}\nСумма к зачислению: {dep['amount']:.2f} руб.",
                reply_markup=kb_adm,
            )
        except Exception:
            pass


@router.callback_query(F.data.startswith("adm_dep:"))
async def cb_adm_dep(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Только для админа", show_alert=True)
        return
    _, dep_id_s, action = callback.data.split(":")
    dep = conn.execute("SELECT * FROM deposits WHERE id = ?", (int(dep_id_s),)).fetchone()
    if not dep or dep["status"] != "pending":
        await callback.answer("Заявка уже обработана", show_alert=True)
        return

    conn.execute("UPDATE deposits SET status = ? WHERE id = ?", (action, dep["id"]))
    if action == "approved":
        change_balance(dep["user_id"], float(dep["amount"]))
        await callback.bot.send_message(dep["user_id"], f"✅ Ваш платёж подтверждён! Начислено <b>{dep['amount']:.2f} руб.</b>", reply_markup=back_kb("main"), parse_mode="HTML")
        await callback.message.edit_text(f"✅ Заявка #{dep['id']} подтверждена.")
    else:
        await callback.bot.send_message(
            dep["user_id"],
            f"платеж отклонен, платеж не поступил, если это ошибка - напишите {ADMIN_CONTACT}",
            reply_markup=back_kb("main"),
        )
        await callback.message.edit_text(f"❌ Заявка #{dep['id']} отклонена.")
    conn.commit()
    await callback.answer()


async def _open_profile(bot: Bot, chat_id: int, uid: int):
    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (uid,)).fetchone()
    ref_count = conn.execute("SELECT COUNT(*) AS c FROM users WHERE referrer_id = ? AND registered = 1", (uid,)).fetchone()["c"]
    ref_earned = round(ref_count * REF_REWARD_RUB, 2)

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Реферальная система", callback_data="prof_ref"),
         InlineKeyboardButton(text="💸 Вывод", callback_data="prof_withdraw")],
        [InlineKeyboardButton(text="📜 Правила", callback_data="rules_view")],
        [back_btn("main")],
    ])

    uname_display = format_username(user, uid)
    caption = (
        f"👤 <b>Профиль levin</b>\n"
        f"Пользователь: <b>{uname_display}</b>\n"
        f"Баланс: <b>{user['balance']:.2f} руб.</b>\n"
        f"Рефералов: <b>{ref_count}</b> (заработано: <b>{ref_earned:.2f} руб.</b>)"
    )

    photo_file_id = None
    try:
        photos = await bot.get_user_profile_photos(uid, limit=1)
        if photos.total_count > 0:
            photo_file_id = photos.photos[0][-1].file_id
    except Exception:
        pass

    await send_clean(
        bot=bot,
        chat_id=chat_id,
        text=caption,
        reply_markup=kb,
        photo_file_id=photo_file_id,
    )


@router.message(F.text == "Профиль")
async def menu_profile(message: Message, bot: Bot):
    await _open_profile(bot, message.chat.id, message.from_user.id)


@router.callback_query(F.data == "prof_ref")
async def cb_prof_ref(callback: CallbackQuery):
    uid = callback.from_user.id
    me = await callback.bot.get_me()
    ref_link = f"https://t.me/{me.username}?start={uid}"
    ref_count = conn.execute("SELECT COUNT(*) AS c FROM users WHERE referrer_id = ? AND registered = 1", (uid,)).fetchone()["c"]
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        f"👥 <b>Реферальная система</b>\n"
        f"1 приглашённый = <b>{REF_REWARD_RUB:.0f} руб.</b>\n"
        f"Приглашено: <b>{ref_count}</b>\n"
        f"Ваша ссылка: <code>{ref_link}</code>",
        reply_markup=back_kb("profile"),
    )
    await callback.answer()


@router.callback_query(F.data == "prof_withdraw")
async def cb_prof_withdraw(callback: CallbackQuery, state: FSMContext):
    if get_setting("withdrawals_enabled", "1") != "1" and not is_admin(callback.from_user.id):
        await callback.answer("⏸ Вывод средств временно поставлен на паузу.", show_alert=True)
        return
    await state.set_state(BotStates.withdraw_amount)
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        f"💸 Введите сумму вывода (минимум {MIN_WITHDRAWAL:.0f} руб.):",
        reply_markup=back_kb("profile"),
    )
    await callback.answer()


@router.message(BotStates.withdraw_amount)
async def fsm_withdraw_amount(message: Message, state: FSMContext):
    try:
        amount = round(float((message.text or "").replace(",", ".")), 2)
        if amount < MIN_WITHDRAWAL:
            raise ValueError
    except ValueError:
        await send_clean(message.bot, message.chat.id, f"❌ Сумма вывода должна быть не меньше {MIN_WITHDRAWAL:.0f} руб.", reply_markup=back_kb("profile"))
        return

    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()
    if user["balance"] < amount:
        await state.clear()
        await send_clean(message.bot, message.chat.id, "❌ Недостаточно средств на балансе.", reply_markup=back_kb("profile"))
        return

    await state.update_data(wd_amount=amount)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 На карту", callback_data="wd_method:card"),
         InlineKeyboardButton(text="⭐ Звёздами", callback_data="wd_method:stars")],
        [back_btn("profile")],
    ])
    await send_clean(message.bot, message.chat.id, "Выберите способ вывода:", reply_markup=kb)


@router.callback_query(F.data.startswith("wd_method:"))
async def cb_wd_method(callback: CallbackQuery, state: FSMContext):
    method = callback.data.split(":")[1]
    data = await state.get_data()
    amount = float(data["wd_amount"])
    await state.clear()

    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (callback.from_user.id,)).fetchone()
    if user["balance"] < amount:
        await send_clean(callback.bot, callback.message.chat.id, "❌ Недостаточно средств.", reply_markup=back_kb("profile"))
        return

    if method == "stars":
        stars_count = round(amount / STAR_RATE_RUB, 2)
        change_balance(callback.from_user.id, -amount)
        conn.execute(
            "INSERT INTO withdrawals(user_id, amount, phone, bank, status) VALUES (?, ?, ?, ?, 'pending')",
            (callback.from_user.id, amount, "Telegram Stars", f"{stars_count}⭐ (курс {STAR_RATE_RUB})"),
        )
        conn.commit()
        await send_clean(
            callback.bot,
            callback.message.chat.id,
            f"⭐ Заявка на вывод <b>{amount:.2f} руб.</b> (~<b>{stars_count} звёзд</b> по курсу 1⭐ = {STAR_RATE_RUB} руб.) отправлена!",
            reply_markup=back_kb("profile"),
        )
    else:
        await state.update_data(wd_amount=amount)
        await state.set_state(BotStates.withdraw_phone)
        await send_clean(callback.bot, callback.message.chat.id, "Введите ваш номер телефона для вывода:", reply_markup=back_kb("profile"))
    await callback.answer()


@router.message(BotStates.withdraw_phone)
async def fsm_withdraw_phone(message: Message, state: FSMContext):
    await state.update_data(wd_phone=(message.text or "").strip())
    await state.set_state(BotStates.withdraw_bank)
    await send_clean(message.bot, message.chat.id, "Введите ваш банк для вывода:", reply_markup=back_kb("profile"))


@router.message(BotStates.withdraw_bank)
async def fsm_withdraw_bank(message: Message, state: FSMContext):
    bank = (message.text or "").strip()
    data = await state.get_data()
    amount = float(data["wd_amount"])
    phone = data["wd_phone"]
    await state.clear()

    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()
    if user["balance"] < amount:
        await send_clean(message.bot, message.chat.id, "❌ Недостаточно средств.", reply_markup=back_kb("profile"))
        return

    change_balance(message.from_user.id, -amount)
    conn.execute(
        "INSERT INTO withdrawals(user_id, amount, phone, bank, status) VALUES (?, ?, ?, ?, 'pending')",
        (message.from_user.id, amount, phone, bank),
    )
    conn.commit()
    await send_clean(
        message.bot,
        message.chat.id,
        f"✅ Заявка на вывод <b>{amount:.2f} руб.</b> ({bank}, {phone}) создана!",
        reply_markup=back_kb("profile"),
    )


# ==============================================================================
# 11. МОДЕР МЕНЮ И АДМИН МЕНЮ (ПО @USERNAME + НАЗАД)
# ==============================================================================

def _mod_header() -> str:
    reg_cnt = conn.execute("SELECT COUNT(*) AS c FROM users WHERE registered = 1").fetchone()["c"]
    escrow = get_escrow_total()
    return (
        f"🛡 <b>Модер меню levin</b>\n"
        f"Зарегистрировано пользователей: <b>{reg_cnt}</b>\n"
        f"На защищённом счёте (эскроу): <b>{escrow:.2f} руб.</b>"
    )


def _mod_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💰 Балансы всех", callback_data="mod_balances"),
         InlineKeyboardButton(text="🎮 История игр", callback_data="mod_game_logs")],
        [InlineKeyboardButton(text="💳 История транзакций", callback_data="mod_tx_logs"),
         InlineKeyboardButton(text="📊 Статистика игрока", callback_data="mod_player_stats")],
        [InlineKeyboardButton(text="🔨 Бан / Разбан", callback_data="mod_ban"),
         InlineKeyboardButton(text="🚫 ЧС регистрации", callback_data="mod_bl")],
        [InlineKeyboardButton(text="📢 Объявление", callback_data="mod_broadcast"),
         InlineKeyboardButton(text="🎯 События (созд/изм/отм)", callback_data="mod_events")],
        [InlineKeyboardButton(text="⚙️ Режимы", callback_data="mod_modes"),
         InlineKeyboardButton(text="💬 Переписки магазинов", callback_data="mod_shop_chats")],
        [back_btn("main")],
    ])


def _admin_kb() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="➕ Выдать модера", callback_data="adm_add_mod"),
         InlineKeyboardButton(text="➖ Снять модера", callback_data="adm_del_mod")],
        [InlineKeyboardButton(text="🎟 Создать промокод", callback_data="adm_promo_create"),
         InlineKeyboardButton(text="🗑 Удалить промокод", callback_data="adm_promo_del")],
        [InlineKeyboardButton(text="📜 Изменить правила", callback_data="adm_rules_edit")],
        [InlineKeyboardButton(text="💸 Заявки на вывод", callback_data="adm_wd")],
    ]
    mod_rows = _mod_kb().inline_keyboard
    for r in mod_rows:
        if r and getattr(r[0], "callback_data", "") == "back:main":
            continue
        rows.append(r)
    rows.append([back_btn("main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == "Модер меню")
async def menu_mod(message: Message):
    if not is_mod(message.from_user.id):
        await send_clean(message.bot, message.chat.id, "⛔ Доступ запрещён.", reply_markup=back_kb("main"))
        return
    await send_clean(message.bot, message.chat.id, _mod_header(), reply_markup=_mod_kb())


@router.callback_query(F.data == "mod_balances")
async def cb_mod_balances(callback: CallbackQuery):
    if not is_mod(callback.from_user.id):
        return
    rows = conn.execute("SELECT user_id, username, balance FROM users ORDER BY balance DESC LIMIT 30").fetchall()
    txt = "\n".join(f"• {format_username(r, r['user_id'])}: <b>{r['balance']:.2f}</b>" for r in rows) or "Пусто"
    await send_clean(callback.bot, callback.message.chat.id, f"💰 <b>Балансы пользователей:</b>\n{txt}", reply_markup=back_kb("mod"))
    await callback.answer()


@router.callback_query(F.data == "mod_game_logs")
async def cb_mod_game_logs(callback: CallbackQuery):
    if not is_mod(callback.from_user.id):
        return
    rows = conn.execute(
        "SELECT g.*, u.username FROM game_logs g LEFT JOIN users u ON u.user_id = g.user_id ORDER BY g.id DESC LIMIT 20"
    ).fetchall()
    txt = "\n".join(
        f"• [{r['created_at']}] {format_username(r, r['user_id'])} {r['game']} bet={r['bet']} out={r['payout']} ({r['details']})"
        for r in rows
    ) or "Логи игр пусты"
    await send_clean(callback.bot, callback.message.chat.id, f"🎮 <b>Последние игры:</b>\n{txt}", reply_markup=back_kb("mod"))
    await callback.answer()


@router.callback_query(F.data == "mod_tx_logs")
async def cb_mod_tx_logs(callback: CallbackQuery):
    if not is_mod(callback.from_user.id):
        return
    deps = conn.execute(
        "SELECT d.*, u.username FROM deposits d LEFT JOIN users u ON u.user_id = d.user_id ORDER BY d.id DESC LIMIT 10"
    ).fetchall()
    wds = conn.execute(
        "SELECT w.*, u.username FROM withdrawals w LEFT JOIN users u ON u.user_id = w.user_id ORDER BY w.id DESC LIMIT 10"
    ).fetchall()
    d_txt = "\n".join(f"• Dep #{d['id']} {format_username(d, d['user_id'])} {d['amount']} [{d['status']}]" for d in deps) or "Нет"
    w_txt = "\n".join(f"• Wd #{w['id']} {format_username(w, w['user_id'])} {w['amount']} [{w['status']}]" for w in wds) or "Нет"
    await send_clean(callback.bot, callback.message.chat.id, f"💳 <b>Пополнения:</b>\n{d_txt}\n\n💸 <b>Выводы:</b>\n{w_txt}", reply_markup=back_kb("mod"))
    await callback.answer()


@router.callback_query(F.data == "mod_player_stats")
async def cb_mod_player_stats(callback: CallbackQuery, state: FSMContext):
    if not is_mod(callback.from_user.id):
        return
    await state.set_state(BotStates.mod_stats_user)
    await send_clean(callback.bot, callback.message.chat.id, "Введите @username игрока:", reply_markup=back_kb("mod"))
    await callback.answer()


@router.message(BotStates.mod_stats_user)
async def fsm_mod_player_stats(message: Message, state: FSMContext):
    await state.clear()
    row = get_user_by_username(message.text or "")
    if not row:
        await send_clean(message.bot, message.chat.id, "❌ Игрок с таким @username не найден.", reply_markup=back_kb("mod"))
        return
    uid = row["user_id"]
    wins = conn.execute("SELECT COUNT(*) AS c FROM game_logs WHERE user_id = ? AND payout > bet", (uid,)).fetchone()["c"]
    losses = conn.execute("SELECT COUNT(*) AS c FROM game_logs WHERE user_id = ? AND payout <= bet", (uid,)).fetchone()["c"]
    await send_clean(
        message.bot,
        message.chat.id,
        f"📊 <b>Статистика {format_username(row, uid)}</b>\n"
        f"Побед: <b>{wins}</b> | Поражений: <b>{losses}</b>\n"
        f"Баланс: <b>{row['balance']:.2f}</b>",
        reply_markup=back_kb("mod"),
    )


@router.callback_query(F.data == "mod_ban")
async def cb_mod_ban(callback: CallbackQuery, state: FSMContext):
    if not is_mod(callback.from_user.id):
        return
    await state.set_state(BotStates.mod_ban_user)
    await send_clean(callback.bot, callback.message.chat.id, "Введите @username для переключения бан/разбан:", reply_markup=back_kb("mod"))
    await callback.answer()


@router.message(BotStates.mod_ban_user)
async def fsm_mod_ban_user(message: Message, state: FSMContext):
    await state.clear()
    row = get_user_by_username(message.text or "")
    if not row:
        await send_clean(message.bot, message.chat.id, "❌ Пользователь с таким @username не найден.", reply_markup=back_kb("mod"))
        return
    new_b = 0 if row["banned"] else 1
    conn.execute("UPDATE users SET banned = ? WHERE user_id = ?", (new_b, row["user_id"]))
    conn.commit()
    await send_clean(
        message.bot,
        message.chat.id,
        f"✅ Статус бана для {format_username(row, row['user_id'])}: {'ЗАБАНЕН' if new_b else 'РАЗБАНЕН'}.",
        reply_markup=back_kb("mod"),
    )


@router.callback_query(F.data == "mod_bl")
async def cb_mod_bl(callback: CallbackQuery, state: FSMContext):
    if not is_mod(callback.from_user.id):
        return
    await state.set_state(BotStates.mod_bl_user)
    await send_clean(callback.bot, callback.message.chat.id, "Введите @username для добавления/удаления из ЧС регистрации:", reply_markup=back_kb("mod"))
    await callback.answer()


@router.message(BotStates.mod_bl_user)
async def fsm_mod_bl_user(message: Message, state: FSMContext):
    await state.clear()
    clean_u = (message.text or "").strip().lstrip("@")
    if not clean_u:
        await send_clean(message.bot, message.chat.id, "❌ Укажите @username.", reply_markup=back_kb("mod"))
        return
    row = get_user_by_username(clean_u)
    if not row:
        await send_clean(message.bot, message.chat.id, "❌ Пользователь с таким @username не найден в базе.", reply_markup=back_kb("mod"))
        return
    uid = row["user_id"]
    exists = conn.execute("SELECT 1 FROM reg_blacklist WHERE user_id = ?", (uid,)).fetchone()
    if exists:
        conn.execute("DELETE FROM reg_blacklist WHERE user_id = ?", (uid,))
        conn.commit()
        await send_clean(message.bot, message.chat.id, f"✅ @{clean_u} убран из ЧС регистрации.", reply_markup=back_kb("mod"))
    else:
        conn.execute("INSERT OR IGNORE INTO reg_blacklist(user_id, username) VALUES (?, ?)", (uid, clean_u))
        conn.commit()
        await send_clean(message.bot, message.chat.id, f"🚫 @{clean_u} добавлен в ЧС регистрации.", reply_markup=back_kb("mod"))


@router.callback_query(F.data == "mod_broadcast")
async def cb_mod_broadcast(callback: CallbackQuery, state: FSMContext):
    if not is_mod(callback.from_user.id):
        return
    await state.set_state(BotStates.mod_broadcast)
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        "Отправьте фото с подписью или текст в формате:\n<code>Название\nОписание</code>",
        reply_markup=back_kb("mod"),
    )
    await callback.answer()


@router.message(BotStates.mod_broadcast)
async def fsm_mod_broadcast(message: Message, state: FSMContext):
    await state.clear()
    raw = (message.caption if message.photo else message.text) or ""
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    title = lines[0] if lines else "Объявление levin"
    desc = "\n".join(lines[1:]) if len(lines) > 1 else ""
    post_text = f"📢 <b>{title}</b>\n\n{desc}".strip()

    users = conn.execute("SELECT user_id FROM users WHERE registered = 1 AND banned = 0").fetchall()
    sent = 0
    photo_id = message.photo[-1].file_id if message.photo else None
    for u in users:
        try:
            if photo_id:
                await message.bot.send_photo(u["user_id"], photo=photo_id, caption=post_text, parse_mode="HTML")
            else:
                await message.bot.send_message(u["user_id"], post_text, parse_mode="HTML")
            sent += 1
        except Exception:
            pass
    await send_clean(message.bot, message.chat.id, f"✅ Объявление отправлено {sent} пользователям.", reply_markup=back_kb("mod"))


@router.callback_query(F.data == "mod_events")
async def cb_mod_events(callback: CallbackQuery, state: FSMContext):
    if not is_mod(callback.from_user.id):
        return
    evs = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 10").fetchall()
    txt = "\n".join(f"#{e['id']} {e['name']} [{e['status']}]: 1) {e['opt1']} (x{e['coef1']}) | 2) {e['opt2']} (x{e['coef2']})" for e in evs) or "Событий нет"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Создать событие", callback_data="ev_create_start"),
         InlineKeyboardButton(text="✏️ Изменить/Отменить событие", callback_data="ev_edit_start")],
        [back_btn("mod")],
    ])
    await send_clean(callback.bot, callback.message.chat.id, f"🎯 <b>События:</b>\n{txt}", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "ev_create_start")
async def cb_ev_create_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.mod_event_create)
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        "Формат создания события (ровно 2 варианта исхода):\n"
        "<code>Название | Вариант 1 | Коэф 1 | Вариант 2 | Коэф 2</code>\n"
        "Пример: <code>Финал | Команда А | 1.8 | Команда Б | 2.1</code>",
        reply_markup=back_kb("mod"),
    )
    await callback.answer()


@router.message(BotStates.mod_event_create)
async def fsm_ev_create(message: Message, state: FSMContext):
    await state.clear()
    parts = [p.strip() for p in (message.text or "").split("|")]
    if len(parts) != 5:
        await send_clean(message.bot, message.chat.id, "❌ Нужно ровно 5 частей через `|`.", reply_markup=back_kb("mod"))
        return
    name, o1, c1_s, o2, c2_s = parts
    try:
        c1, c2 = float(c1_s), float(c2_s)
        conn.execute(
            "INSERT INTO events(name, opt1, opt2, coef1, coef2, status) VALUES (?, ?, ?, ?, ?, 'open')",
            (name, o1, o2, c1, c2),
        )
        conn.commit()
        await send_clean(message.bot, message.chat.id, f"✅ Событие «{name}» создано!", reply_markup=back_kb("mod"))
    except Exception as exc:
        await send_clean(message.bot, message.chat.id, f"❌ Ошибка создания события: {exc}", reply_markup=back_kb("mod"))


@router.callback_query(F.data == "ev_edit_start")
async def cb_ev_edit_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.mod_event_edit)
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        "Введите ID события и действие:\n"
        "• <code>ID cancel</code> — отменить событие и вернуть ставки\n"
        "• <code>ID win 1</code> или <code>ID win 2</code> — завершить событие и выплатить победителям",
        reply_markup=back_kb("mod"),
    )
    await callback.answer()


@router.message(BotStates.mod_event_edit)
async def fsm_ev_edit(message: Message, state: FSMContext):
    await state.clear()
    parts = (message.text or "").strip().split()
    if len(parts) < 2 or not parts[0].isdigit():
        await send_clean(message.bot, message.chat.id, "❌ Неверный формат.", reply_markup=back_kb("mod"))
        return
    ev_id = int(parts[0])
    ev = conn.execute("SELECT * FROM events WHERE id = ?", (ev_id,)).fetchone()
    if not ev:
        await send_clean(message.bot, message.chat.id, "❌ Событие не найдено.", reply_markup=back_kb("mod"))
        return

    action = parts[1].lower()
    if action == "cancel":
        pending_bets = conn.execute("SELECT * FROM bets WHERE event_id = ? AND status = 'pending'", (ev_id,)).fetchall()
        for b in pending_bets:
            change_balance(b["user_id"], float(b["amount"]))
            conn.execute("UPDATE bets SET status = 'refunded' WHERE id = ?", (b["id"],))
        conn.execute("UPDATE events SET status = 'cancelled' WHERE id = ?", (ev_id,))
        conn.commit()
        await send_clean(message.bot, message.chat.id, f"🚫 Событие #{ev_id} отменено, ставки возвращены.", reply_markup=back_kb("mod"))
    elif action == "win" and len(parts) == 3 and parts[2] in {"1", "2"}:
        win_opt = int(parts[2])
        coef = float(ev["coef1"] if win_opt == 1 else ev["coef2"])
        pending_bets = conn.execute("SELECT * FROM bets WHERE event_id = ? AND status = 'pending'", (ev_id,)).fetchall()
        for b in pending_bets:
            if b["option"] == win_opt:
                payout = round(float(b["amount"]) * coef, 2)
                change_balance(b["user_id"], payout)
                conn.execute("UPDATE bets SET status = 'won' WHERE id = ?", (b["id"],))
            else:
                conn.execute("UPDATE bets SET status = 'lost' WHERE id = ?", (b["id"],))
        conn.execute("UPDATE events SET status = 'closed', winner = ? WHERE id = ?", (win_opt, ev_id))
        conn.commit()
        await send_clean(message.bot, message.chat.id, f"🏆 Событие #{ev_id} завершено! Победил вариант {win_opt}.", reply_markup=back_kb("mod"))
    else:
        await send_clean(message.bot, message.chat.id, "❌ Неизвестная команда.", reply_markup=back_kb("mod"))


@router.callback_query(F.data == "mod_modes")
async def cb_mod_modes(callback: CallbackQuery):
    if not is_mod(callback.from_user.id):
        return
    wd_en = get_setting("withdrawals_enabled", "1") == "1"
    maint = get_setting("maintenance_mode", "0") == "1"
    shops = conn.execute("SELECT * FROM shops").fetchall()

    rows = [
        [InlineKeyboardButton(text=f"💸 Вывод: {'ВКЛ (на паузу)' if wd_en else 'НА ПАУЗЕ (вкл)'}", callback_data="toggle_wd")],
        [InlineKeyboardButton(text=f"🛠 Тех. работы: {'ВКЛ' if maint else 'ВЫКЛ'}", callback_data="toggle_maint")],
    ]
    for s in shops[:10]:
        rows.append([
            InlineKeyboardButton(text=f"{'👁 Показать' if s['hidden'] else '🙈 Скрыть'} «{s['name']}»", callback_data=f"mod_shop_hide:{s['id']}"),
            InlineKeyboardButton(text=f"🗑 Удалить «{s['name']}»", callback_data=f"mod_shop_del:{s['id']}"),
        ])
    rows.append([back_btn("mod")])
    await send_clean(callback.bot, callback.message.chat.id, "⚙️ <b>Режимы модератора:</b>", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@router.callback_query(F.data == "toggle_wd")
async def cb_toggle_wd(callback: CallbackQuery):
    if not is_mod(callback.from_user.id):
        return
    cur = get_setting("withdrawals_enabled", "1")
    set_setting("withdrawals_enabled", "0" if cur == "1" else "1")
    await callback.answer("Режим вывода обновлён!", show_alert=True)


@router.callback_query(F.data == "toggle_maint")
async def cb_toggle_maint(callback: CallbackQuery):
    if not is_mod(callback.from_user.id):
        return
    cur = get_setting("maintenance_mode", "0")
    set_setting("maintenance_mode", "1" if cur == "0" else "0")
    await callback.answer("Режим тех. работ обновлён!", show_alert=True)


@router.callback_query(F.data == "toggle_mode")
@router.callback_query(F.data.startswith("toggle_mode:"))
async def cb_toggle_mode(callback: CallbackQuery):
    if not is_mod(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён.", show_alert=True)
        return
    raw = callback.data or ""
    key = raw.split(":", 1)[1] if ":" in raw else "maintenance_mode"
    allowed = {
        "maintenance_mode",
        "buttons_disabled",
        "withdrawals_enabled",
        "lock_single",
        "lock_pvp",
        "lock_events",
    }
    if key not in allowed:
        await callback.answer("❌ Неизвестный режим.", show_alert=True)
        return
    cur = get_setting(key, "0")
    set_setting(key, "1" if cur == "0" else "0")
    new_val = get_setting(key, "0")
    await callback.answer(
        f"✅ {key}: {'ВКЛ' if new_val == '1' else 'ВЫКЛ'}",
        show_alert=True,
    )


@router.callback_query(F.data.startswith("mod_shop_hide:"))
async def cb_mod_shop_hide(callback: CallbackQuery):
    if not is_mod(callback.from_user.id):
        return
    sid = int(callback.data.split(":")[1])
    s = conn.execute("SELECT hidden FROM shops WHERE id = ?", (sid,)).fetchone()
    if s:
        conn.execute("UPDATE shops SET hidden = ? WHERE id = ?", (0 if s["hidden"] else 1, sid))
        conn.commit()
    await callback.answer("Статус магазина изменён!", show_alert=True)


@router.callback_query(F.data.startswith("mod_shop_del:"))
async def cb_mod_shop_del(callback: CallbackQuery):
    if not is_mod(callback.from_user.id):
        return
    sid = int(callback.data.split(":")[1])
    conn.execute("DELETE FROM shop_products WHERE shop_id = ?", (sid,))
    conn.execute("DELETE FROM shops WHERE id = ?", (sid,))
    conn.commit()
    await callback.answer("Магазин удалён!", show_alert=True)


@router.callback_query(F.data == "mod_shop_chats")
async def cb_mod_shop_chats(callback: CallbackQuery):
    if not is_mod(callback.from_user.id):
        return
    orders = conn.execute(
        "SELECT o.*, u.username FROM shop_orders o LEFT JOIN users u ON u.user_id = o.buyer_id ORDER BY o.id DESC LIMIT 15"
    ).fetchall()
    txt = "\n".join(
        f"• Заказ #{o['id']} | shop={o['shop_id']} {format_username(o, o['buyer_id'])} | {o['product_name']} x{o['quantity']} ({o['total']:.2f}р) [{o['status']}]"
        for o in orders
    ) or "Заказов/переписок нет"
    await send_clean(callback.bot, callback.message.chat.id, f"💬 <b>История заказов и активных сделок магазинов:</b>\n{txt}", reply_markup=back_kb("mod"))
    await callback.answer()


# --- АДМИН МЕНЮ ---
@router.message(F.text == "Админ меню")
async def menu_admin(message: Message):
    if not is_admin(message.from_user.id):
        await send_clean(message.bot, message.chat.id, "⛔ Доступ только для администратора.", reply_markup=back_kb("main"))
        return
    await send_clean(
        message.bot,
        message.chat.id,
        "👑 <b>бот Lewin — Админ меню lebet</b> (включает все функции модератора):",
        reply_markup=_admin_kb(),
    )


@router.callback_query(F.data == "adm_add_mod")
async def cb_adm_add_mod(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(BotStates.admin_add_mod)
    await send_clean(callback.bot, callback.message.chat.id, "Введите @username для выдачи прав модератора:", reply_markup=back_kb("admin"))
    await callback.answer()


@router.message(BotStates.admin_add_mod)
async def fsm_adm_add_mod(message: Message, state: FSMContext):
    await state.clear()
    row = get_user_by_username(message.text or "")
    if not row:
        await send_clean(message.bot, message.chat.id, "❌ Пользователь с таким @username не найден.", reply_markup=back_kb("admin"))
        return
    uid = row["user_id"]
    MODER_IDS.add(uid)
    conn.execute("UPDATE users SET is_helper = 1 WHERE user_id = ?", (uid,))
    conn.commit()
    await send_clean(
        message.bot,
        message.chat.id,
        f"✅ Пользователь {format_username(row, uid)} назначен модератором.",
        reply_markup=back_kb("admin"),
    )


@router.callback_query(F.data == "adm_del_mod")
async def cb_adm_del_mod(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(BotStates.admin_del_mod)
    await send_clean(callback.bot, callback.message.chat.id, "Введите @username для снятия прав модератора:", reply_markup=back_kb("admin"))
    await callback.answer()


@router.message(BotStates.admin_del_mod)
async def fsm_adm_del_mod(message: Message, state: FSMContext):
    await state.clear()
    row = get_user_by_username(message.text or "")
    if not row:
        await send_clean(message.bot, message.chat.id, "❌ Пользователь с таким @username не найден.", reply_markup=back_kb("admin"))
        return
    uid = row["user_id"]
    MODER_IDS.discard(uid)
    conn.execute("UPDATE users SET is_helper = 0 WHERE user_id = ?", (uid,))
    conn.commit()
    await send_clean(
        message.bot,
        message.chat.id,
        f"✅ Права модератора у {format_username(row, uid)} сняты.",
        reply_markup=back_kb("admin"),
    )


@router.callback_query(F.data == "adm_promo_create")
async def cb_adm_promo_create(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(BotStates.admin_promo_create)
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        "Формат промокода:\n"
        "<code>КОД СУММА обычный|спец</code>\n"
        "Пример: <code>LEVIN100 100 обычный</code> или <code>VIP50 50 спец</code>",
        reply_markup=back_kb("admin"),
    )
    await callback.answer()


@router.message(BotStates.admin_promo_create)
async def fsm_adm_promo_create(message: Message, state: FSMContext):
    await state.clear()
    parts = (message.text or "").strip().split()
    if len(parts) < 2:
        await send_clean(message.bot, message.chat.id, "❌ Укажите код и сумму.", reply_markup=back_kb("admin"))
        return
    code = parts[0].upper()
    try:
        amount = float(parts[1])
    except ValueError:
        await send_clean(message.bot, message.chat.id, "❌ Неверная сумма.", reply_markup=back_kb("admin"))
        return
    is_spec = 1 if (len(parts) >= 3 and parts[2].lower() in {"спец", "special", "1"}) else 0
    try:
        conn.execute(
            "INSERT INTO promocodes(code, amount, active, is_special) VALUES (?, ?, 1, ?)",
            (code, amount, is_spec),
        )
        conn.commit()
        await send_clean(
            message.bot,
            message.chat.id,
            f"✅ Промокод <b>{code}</b> ({amount:.2f} руб., {'спец' if is_spec else 'обычный'}) создан!",
            reply_markup=back_kb("admin"),
        )
    except sqlite3.IntegrityError:
        await send_clean(message.bot, message.chat.id, "❌ Такой промокод уже существует.", reply_markup=back_kb("admin"))


@router.callback_query(F.data == "adm_promo_del")
async def cb_adm_promo_del(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(BotStates.admin_promo_del)
    await send_clean(callback.bot, callback.message.chat.id, "Введите КОД промокода для удаления:", reply_markup=back_kb("admin"))
    await callback.answer()


@router.message(BotStates.admin_promo_del)
async def fsm_adm_promo_del(message: Message, state: FSMContext):
    await state.clear()
    code = (message.text or "").strip().upper()
    conn.execute("DELETE FROM promocodes WHERE UPPER(code) = ?", (code,))
    conn.commit()
    await send_clean(message.bot, message.chat.id, f"🗑 Промокод {code} удалён.", reply_markup=back_kb("admin"))


@router.callback_query(F.data == "adm_rules_edit")
async def cb_adm_rules_edit(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return
    await state.set_state(BotStates.admin_rules_edit)
    await send_clean(callback.bot, callback.message.chat.id, "Введите новый текст пользовательского соглашения:", reply_markup=back_kb("admin"))
    await callback.answer()


@router.message(BotStates.admin_rules_edit)
async def fsm_adm_rules_edit(message: Message, state: FSMContext):
    await state.clear()
    new_rules = (message.text or "").strip()
    if new_rules:
        set_setting("rules_text", new_rules)
        await send_clean(message.bot, message.chat.id, "✅ Правила обновлены.", reply_markup=back_kb("admin"))


@router.callback_query(F.data == "adm_wd")
async def cb_adm_wd_list(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Только для админа", show_alert=True)
        return
    rows = conn.execute(
        "SELECT w.*, u.username FROM withdrawals w LEFT JOIN users u ON u.user_id = w.user_id "
        "WHERE w.status = 'pending' ORDER BY w.id DESC LIMIT 20"
    ).fetchall()
    if not rows:
        await send_clean(
            callback.bot,
            callback.message.chat.id,
            "💸 Заявок на вывод средств нет.",
            reply_markup=back_kb("admin"),
        )
        await callback.answer()
        return
    lines = ["💸 <b>Заявки на вывод средств:</b>"]
    buttons = []
    for w in rows:
        lines.append(
            f"• #{w['id']} {format_username(w, w['user_id'])} — <b>{w['amount']:.2f} руб.</b> "
            f"({w['bank']}, {w['phone']})"
        )
        buttons.append([
            InlineKeyboardButton(text=f"✅ #{w['id']}", callback_data=f"adm_wd:{w['id']}:approved"),
            InlineKeyboardButton(text=f"❌ #{w['id']}", callback_data=f"adm_wd:{w['id']}:declined"),
        ])
    buttons.append([back_btn("admin")])
    await send_clean(
        callback.bot,
        callback.message.chat.id,
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adm_wd:"))
async def cb_adm_wd(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Только для админа", show_alert=True)
        return
    _, wd_id_s, action = callback.data.split(":")
    if action not in {"approved", "declined"}:
        await callback.answer("❌ Неверное действие.", show_alert=True)
        return
    wd = conn.execute("SELECT * FROM withdrawals WHERE id = ?", (int(wd_id_s),)).fetchone()
    if not wd or wd["status"] != "pending":
        await callback.answer("Заявка уже обработана", show_alert=True)
        return

    conn.execute("UPDATE withdrawals SET status = ? WHERE id = ?", (action, wd["id"]))
    if action == "approved":
        await callback.bot.send_message(
            wd["user_id"],
            f"✅ Ваша заявка на вывод <b>{wd['amount']:.2f} руб.</b> одобрена!",
            reply_markup=back_kb("main"),
            parse_mode="HTML",
        )
        await callback.message.edit_text(f"✅ Заявка #{wd['id']} на вывод подтверждена.")
    else:
        change_balance(wd["user_id"], float(wd["amount"]))
        await callback.bot.send_message(
            wd["user_id"],
            f"❌ Заявка на вывод отклонена. Средства <b>{wd['amount']:.2f} руб.</b> возвращены на баланс.",
            reply_markup=back_kb("main"),
            parse_mode="HTML",
        )
        await callback.message.edit_text(f"❌ Заявка #{wd['id']} на вывод отклонена, баланс возвращён.")
    conn.commit()
    await callback.answer()


# ==============================================================================
# 12. ЗАПУСК БОТА
# ==============================================================================

async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
