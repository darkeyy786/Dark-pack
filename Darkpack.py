# -*- coding: utf-8 -*-
"""
DarkPack - Telegram Digital Pack Selling Bot
Single-file build | Python 3.10+ | aiogram 3.30+

Features
- /start -> welcome image (optional) + welcome text + user panel
- Force-join channels with re-check button
- Packs created from admin panel
- Pack: name, price, validity, short description
- Multiple delivery items per pack: text/photo/video/document/audio/voice/etc.
- Demo text + multiple demo content items
- Support text
- Manual UPI payment + QR + payment instructions
- Screenshot + UTR submission
- Admin approve/reject -> automatic delivery
- My Orders -> re-delivery of purchased pack
- New-user admin notification
- User/payment/purchase statistics
- Payment/purchase history
- Broadcast any Telegram message type
- Enable/disable/delete packs
- Welcome text and welcome image are independent settings
- Telegram native button styles: primary / success / danger
- SQLite database, automatically created/migrated

Install:
    pip install -U "aiogram>=3.30,<4"

Run:
    python darkpack_bot_rebuilt.py
"""

import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

# ============================================================
# CONFIG
# ============================================================

BOT_TOKEN = "9112855234:AAHKzOg5P6sZGuUrQ57uGV3xhc9b0aBI1ok"
ADMIN_ID = 8273971897
DB_FILE = "darkpack.db"

# ============================================================
# APP
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("DarkPack")

bot = Bot(
    token=BOT_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
dp = Dispatcher(storage=MemoryStorage())
router = Router(name="darkpack")
dp.include_router(router)

# ============================================================
# DATABASE
# ============================================================

db = sqlite3.connect(DB_FILE, check_same_thread=False)
db.row_factory = sqlite3.Row
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA foreign_keys=ON")


def db_exec(sql, params=(), commit=True):
    cur = db.execute(sql, params)
    if commit:
        db.commit()
    return cur


def db_one(sql, params=()):
    return db.execute(sql, params).fetchone()


def db_all(sql, params=()):
    return db.execute(sql, params).fetchall()


def init_db():
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT NOT NULL DEFAULT '',
            first_name TEXT NOT NULL DEFAULT '',
            joined_at TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS force_channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel TEXT UNIQUE NOT NULL
        );

        CREATE TABLE IF NOT EXISTS packs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            price REAL NOT NULL,
            validity_days INTEGER NOT NULL DEFAULT 0,
            short_desc TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS delivery_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pack_id INTEGER NOT NULL,
            source_chat_id INTEGER NOT NULL,
            source_message_id INTEGER NOT NULL,
            item_type TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(pack_id) REFERENCES packs(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS demo_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_chat_id INTEGER NOT NULL,
            source_message_id INTEGER NOT NULL,
            item_type TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            pack_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            payment_method TEXT NOT NULL DEFAULT 'upi',
            utr TEXT NOT NULL DEFAULT '',
            screenshot_file_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            reviewed_at TEXT,
            rejection_reason TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(pack_id) REFERENCES packs(id)
        );

        CREATE TABLE IF NOT EXISTS purchases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            pack_id INTEGER NOT NULL,
            payment_id INTEGER NOT NULL UNIQUE,
            purchased_at TEXT NOT NULL,
            expires_at TEXT,
            FOREIGN KEY(pack_id) REFERENCES packs(id),
            FOREIGN KEY(payment_id) REFERENCES payments(id)
        );

        CREATE INDEX IF NOT EXISTS idx_payments_status
        ON payments(status);

        CREATE INDEX IF NOT EXISTS idx_payments_user
        ON payments(user_id);

        CREATE INDEX IF NOT EXISTS idx_purchases_user
        ON purchases(user_id);

        CREATE INDEX IF NOT EXISTS idx_delivery_pack
        ON delivery_items(pack_id);
        """
    )

    # Backward-compatible migration for existing databases.
    payment_columns = {
        row["name"]
        for row in db.execute("PRAGMA table_info(payments)").fetchall()
    }
    if "payment_method" not in payment_columns:
        db_exec(
            "ALTER TABLE payments ADD COLUMN payment_method TEXT NOT NULL DEFAULT 'upi'"
        )
    if "rejection_reason" not in payment_columns:
        db_exec(
            "ALTER TABLE payments ADD COLUMN rejection_reason TEXT NOT NULL DEFAULT ''"
        )

    defaults = {
        "welcome_text": "👋 <b>Welcome to DarkPack</b>\n\nChoose an option below.",
        "welcome_image_file_id": "",
        "support_text": "🛟 <b>Support</b>\n\nContact the admin for help.",
        "demo_text": "🎬 <b>DEMO EXPERIENCE</b>\n\n✨ Demo content is being prepared.",
        "upi_id": "",
        "payment_note": "Pay the exact amount, then submit your payment screenshot and UTR.",
        "qr_file_id": "",
        "binance_id": "",
        "binance_qr_file_id": "",
    }

    for key, value in defaults.items():
        db_exec(
            "INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",
            (key, value),
        )


init_db()

# ============================================================
# HELPERS
# ============================================================


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def get_setting(key, default=""):
    row = db_one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else default


def set_setting(key, value):
    db_exec(
        """
        INSERT INTO settings(key,value) VALUES(?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """,
        (key, value),
    )


def money(value):
    return f"₹{float(value):.2f}".replace(".00", "")


def is_admin(user_id):
    return int(user_id) == ADMIN_ID


def display_user(user):
    name = user.full_name or user.first_name or "User"
    if user.username:
        return f"{name} (@{user.username})"
    return name


def register_user(user):
    current = now_iso()
    old = db_one("SELECT user_id FROM users WHERE user_id=?", (user.id,))
    db_exec(
        """
        INSERT INTO users(user_id,username,first_name,joined_at,last_seen)
        VALUES(?,?,?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET
            username=excluded.username,
            first_name=excluded.first_name,
            last_seen=excluded.last_seen
        """,
        (
            user.id,
            user.username or "",
            user.first_name or "",
            current,
            current,
        ),
    )
    return old is None


def pack_row(pack_id):
    return db_one("SELECT * FROM packs WHERE id=?", (pack_id,))


def active_packs():
    return db_all(
        "SELECT * FROM packs WHERE active=1 ORDER BY id DESC"
    )


def delivery_count(pack_id):
    row = db_one(
        "SELECT COUNT(*) AS c FROM delivery_items WHERE pack_id=?",
        (pack_id,),
    )
    return int(row["c"])


def has_valid_purchase(user_id, pack_id):
    row = db_one(
        """
        SELECT pu.*, p.name, p.validity_days
        FROM purchases pu
        JOIN packs p ON p.id=pu.pack_id
        WHERE pu.user_id=? AND pu.pack_id=?
        ORDER BY pu.id DESC
        LIMIT 1
        """,
        (user_id, pack_id),
    )
    if not row:
        return None
    if not row["expires_at"]:
        return row
    try:
        if datetime.fromisoformat(row["expires_at"]) > datetime.now(timezone.utc):
            return row
    except Exception:
        return row
    return None


def purchase_valid(row):
    if not row:
        return False
    if not row["expires_at"]:
        return True
    try:
        return datetime.fromisoformat(row["expires_at"]) > datetime.now(timezone.utc)
    except Exception:
        return True


async def answer_callback(callback, text=None, alert=False):
    try:
        await callback.answer(text=text, show_alert=alert)
    except Exception:
        pass


async def safe_delete(message):
    try:
        await message.delete()
    except Exception:
        pass


async def replace_with_message(message, text, reply_markup=None):
    """
    Replace a previous bot message safely.
    A welcome screen may be a photo message, so edit_text() cannot be used
    on it. Deleting the old message and sending a fresh text message works
    for both text and media-origin menus.
    """
    await safe_delete(message)
    return await message.bot.send_message(
        chat_id=message.chat.id,
        text=text,
        reply_markup=reply_markup,
    )


# ============================================================
# BUTTON HELPERS
# Telegram Bot API supports predefined button styles:
# primary = blue, success = green, danger = red.
# ============================================================


def btn(text, callback_data=None, url=None, style=None):
    kwargs = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style is not None:
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)


def user_home_kb():
    # Premium compact layout:
    # Get Videos full-width, Demo + Support side-by-side, My Orders full-width.
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn("🎬  GET VIDEOS HERE", callback_data="packs", style="primary")
            ],
            [
                btn("🎞️  DEMO", callback_data="demo"),
                btn("🛟  SUPPORT", callback_data="support"),
            ],
            [
                btn("📦  MY ORDERS", callback_data="orders", style="success")
            ],
        ]
    )


def packs_kb():
    rows = []
    for pack in active_packs():
        rows.append(
            [
                btn(
                    f"🎁  {pack['name']}  •  {money(pack['price'])}",
                    callback_data=f"pack:{pack['id']}",
                    style="primary",
                )
            ]
        )
    rows.append([btn("⬅️  BACK TO HOME", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def pack_detail_kb(pack_id):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("💳  BUY NOW  •  SECURE YOUR PACK", callback_data=f"buy:{pack_id}", style="success")],
            [btn("⬅️  BACK TO PACKS", callback_data="packs")],
        ]
    )


def payment_methods_kb(pack_id):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn(
                    "💳  UPI / QR",
                    callback_data=f"paymethod:upi:{pack_id}",
                    style="primary",
                )
            ],
            [
                btn(
                    "🪙  BINANCE",
                    callback_data=f"paymethod:binance:{pack_id}",
                    style="primary",
                )
            ],
            [
                btn(
                    "🎁  GIFT CARDS",
                    callback_data=f"paymethod:gift:{pack_id}",
                    style="success",
                )
            ],
            [btn("⬅️  BACK TO PACKS", callback_data="packs")],
        ]
    )


def payment_kb(payment_id):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn(
                    "📤 Submit Payment",
                    callback_data=f"submit:{payment_id}",
                    style="success",
                )
            ],
            [btn("❌ Cancel", callback_data="packs", style="danger")],
        ]
    )


def gift_payment_kb(payment_id):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn(
                    "🎁  SEND GIFT CARD",
                    callback_data=f"sendgift:{payment_id}",
                    style="success",
                )
            ],
            [btn("❌ Cancel", callback_data="packs", style="danger")],
        ]
    )


def gift_submit_kb(payment_id):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn(
                    "📤  SUBMIT GIFT CARD",
                    callback_data=f"submitgift:{payment_id}",
                    style="success",
                )
            ],
            [btn("❌ Cancel", callback_data="packs", style="danger")],
        ]
    )


def admin_home_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn("📦 Packs", callback_data="adm_packs", style="primary"),
                btn("➕ Add Pack", callback_data="adm_add_pack", style="success"),
            ],
            [
                btn("🎬 Demo", callback_data="adm_demo"),
                btn("👋 Welcome", callback_data="adm_welcome"),
            ],
            [
                btn("🛟 Support", callback_data="adm_support"),
                btn("👥 Users & Stats", callback_data="adm_stats"),
            ],
            [
                btn("💰 Payments", callback_data="adm_payments"),
                btn("🛒 Purchases", callback_data="adm_purchases"),
            ],
            [
                btn("📣 Broadcast", callback_data="adm_broadcast"),
                btn("📢 Force Join", callback_data="adm_force"),
            ],
            [
                btn("💳 Payment Settings", callback_data="adm_payment"),
            ],
            [btn("🏠 User Panel", callback_data="home")],
        ]
    )


def admin_back_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[[btn("⬅️ Admin Panel", callback_data="admin")]]
    )


# ============================================================
# FSM
# ============================================================


class AddPack(StatesGroup):
    name = State()
    price = State()
    validity = State()
    description = State()
    delivery = State()


class WelcomeState(StatesGroup):
    text = State()
    image = State()


class SupportState(StatesGroup):
    text = State()


class DemoState(StatesGroup):
    text = State()
    content = State()


class PaymentState(StatesGroup):
    upi = State()
    note = State()
    qr = State()
    binance_id = State()
    binance_qr = State()


class GiftCardState(StatesGroup):
    code = State()
    screenshot = State()
    submit = State()


class ForceState(StatesGroup):
    channel = State()


class BroadcastState(StatesGroup):
    message = State()


class SubmitPayment(StatesGroup):
    screenshot = State()
    utr = State()


class RejectPayment(StatesGroup):
    reason = State()


# ============================================================
# FORCE JOIN
# ============================================================


async def missing_force_channels(user_id):
    rows = db_all(
        "SELECT channel FROM force_channels ORDER BY id"
    )
    missing = []

    for row in rows:
        channel = row["channel"]
        try:
            member = await bot.get_chat_member(channel, user_id)
            status = getattr(member.status, "value", member.status)
            # Only these statuses mean the user is definitely not subscribed.
            # Restricted users can still be members, so they are accepted.
            if status in ("left", "kicked"):
                missing.append(channel)
        except Exception as exc:
            # Configuration/API errors are logged and treated as a failed gate
            # instead of silently allowing users through.
            logger.error(
                "Force-join verification failed for %s: %s",
                channel,
                exc,
            )
            missing.append(channel)

    return missing


def force_join_kb(channels):
    rows = []
    for channel in channels:
        username = channel.lstrip("@")
        label = channel if channel.startswith("@") else f"Channel {channel}"
        if channel.startswith("@"):
            # Compact join button for a cleaner premium gate.
            rows.append(
                [
                    btn(
                        f"📢  JOIN {label.upper()}",
                        url=f"https://t.me/{username}",
                        style="primary",
                    )
                ]
            )
        else:
            rows.append(
                [
                    btn(
                        f"📢  JOIN {label}",
                        callback_data="force_help",
                        style="primary",
                    )
                ]
            )
    rows.append(
        [btn("✅  VERIFY ACCESS", callback_data="checkjoin", style="success")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_force_join_if_needed(chat_id, user_id):
    missing = await missing_force_channels(user_id)
    if not missing:
        return False

    await bot.send_message(
        chat_id,
        "🔐 <b>ACCESS REQUIRED</b>\n\n"
        "Join the required channel below to continue.\n"
        "Then tap <b>Verify Access</b>.\n\n"
        "<i>Your panel unlocks after verification.</i>",
        reply_markup=force_join_kb(missing),
    )
    return True


async def ensure_user_access(callback: CallbackQuery):
    """Return True only when the user has passed the force-join gate."""
    blocked = await send_force_join_if_needed(
        callback.from_user.id,
        callback.from_user.id,
    )
    if blocked:
        await answer_callback(
            callback,
            "Join the required channel to unlock access.",
            True,
        )
        return False
    return True


# ============================================================
# WELCOME
# ============================================================


async def send_welcome(chat_id):
    image_id = get_setting("welcome_image_file_id", "").strip()
    text = get_setting("welcome_text", "").strip()

    if not text:
        text = "👋 <b>WELCOME TO DARKPACK</b>\n✨ Premium content, all in one place."

    # Welcome image + welcome text are configured separately, but are rendered
    # as ONE Telegram media message when both exist: the text becomes the
    # image caption and the main menu sits directly under it.
    if image_id:
        try:
            await bot.send_photo(
                chat_id,
                image_id,
                caption=text,
                reply_markup=user_home_kb(),
            )
            return
        except Exception as exc:
            logger.warning("Welcome image/caption send failed: %s", exc)

    # If no image is configured (or Telegram rejected the stored file_id),
    # gracefully fall back to the text panel.
    await bot.send_message(
        chat_id,
        text,
        reply_markup=user_home_kb(),
    )


# ============================================================
# USER: START / HOME
# ============================================================


@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    # /start is a hard reset of any previous conversation state.
    await state.clear()

    is_new = register_user(message.from_user)

    if is_new:
        try:
            total = db_one("SELECT COUNT(*) AS c FROM users")["c"]
            await bot.send_message(
                ADMIN_ID,
                "✨ <b>NEW USER REGISTERED</b>\n\n"
                f"👤 <b>{escape(display_user(message.from_user))}</b>\n"
                f"🆔 <code>{message.from_user.id}</code>\n"
                f"📈 Community size: <b>{total:,}</b> users",
            )
        except Exception as exc:
            logger.warning("New-user notification failed: %s", exc)

    # HARD GATE: force-join is checked BEFORE the user panel is sent.
    # This fixes the previous behaviour where /start showed the menu first.
    blocked = await send_force_join_if_needed(
        message.chat.id,
        message.from_user.id,
    )
    if blocked:
        return

    await send_welcome(message.chat.id)


@router.message(Command("panel"))
async def panel(message: Message, state: FSMContext):
    await state.clear()
    register_user(message.from_user)
    blocked = await send_force_join_if_needed(
        message.chat.id,
        message.from_user.id,
    )
    if blocked:
        return
    await send_welcome(message.chat.id)


@router.callback_query(F.data == "home")
async def home(callback: CallbackQuery):
    if not await ensure_user_access(callback):
        return
    await answer_callback(callback)
    await safe_delete(callback.message)
    await send_welcome(callback.from_user.id)


@router.callback_query(F.data == "checkjoin")
async def check_join(callback: CallbackQuery):
    missing = await missing_force_channels(callback.from_user.id)
    if missing:
        await answer_callback(
            callback,
            "Access locked. Join the channel and try again.",
            True,
        )
        return

    await answer_callback(callback, "Access verified ✓")
    await safe_delete(callback.message)
    await send_welcome(callback.from_user.id)


@router.callback_query(F.data == "force_help")
async def force_help(callback: CallbackQuery):
    await answer_callback(
        callback,
        "This force-join entry uses a private/numeric channel ID. Ask the admin for its invite link.",
        True,
    )


# ============================================================
# USER: PACKS
# ============================================================


@router.callback_query(F.data == "packs")
async def show_packs(callback: CallbackQuery):
    if not await ensure_user_access(callback):
        return
    await answer_callback(callback)

    packs = active_packs()
    if not packs:
        await replace_with_message(
            callback.message,
            "📦 <b>PACK CATALOG</b>\n\n✨ No packs are available at the moment.\nPlease check again soon.",
            reply_markup=user_home_kb(),
        )
        return

    await replace_with_message(
        callback.message,
        "🎬 <b>DARKPACK • PREMIUM CATALOG</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Choose your pack below to view details, validity and price.",
        reply_markup=packs_kb(),
    )


@router.callback_query(F.data.startswith("pack:"))
async def pack_details(callback: CallbackQuery):
    if not await ensure_user_access(callback):
        return
    try:
        pack_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid pack.", True)
        return

    pack = pack_row(pack_id)
    if not pack or not pack["active"]:
        await answer_callback(callback, "Pack is not available.", True)
        return

    validity = (
        "Lifetime"
        if int(pack["validity_days"]) == 0
        else f"{pack['validity_days']} days"
    )

    text = (
        f"🎁 <b>{escape(pack['name'])}</b>\n\n"
        f"💰 Price: <b>{money(pack['price'])}</b>\n"
        f"⏳ Validity: <b>{validity}</b>\n"
        f"📦 Content items: <b>{delivery_count(pack_id)}</b>\n\n"
        f"📝 {escape(pack['short_desc'] or 'No description')}"
    )

    await answer_callback(callback)
    await callback.message.edit_text(
        text,
        reply_markup=pack_detail_kb(pack_id),
    )


# ============================================================
# USER: DEMO / SUPPORT / ORDERS
# ============================================================


async def copy_stored_item(chat_id, row):
    try:
        await bot.copy_message(
            chat_id=chat_id,
            from_chat_id=row["source_chat_id"],
            message_id=row["source_message_id"],
        )
        return True
    except Exception as exc:
        logger.error(
            "copy_message failed source=%s/%s: %s",
            row["source_chat_id"],
            row["source_message_id"],
            exc,
        )
        return False


@router.callback_query(F.data == "demo")
async def demo(callback: CallbackQuery):
    if not await ensure_user_access(callback):
        return
    await answer_callback(callback)

    text = get_setting("demo_text", "").strip()
    if text:
        await bot.send_message(callback.from_user.id, text)

    items = db_all("SELECT * FROM demo_items ORDER BY id")
    if not items and not text:
        await bot.send_message(
            callback.from_user.id,
            "🎬 Demo content is not configured yet.",
        )

    for item in items:
        await copy_stored_item(callback.from_user.id, item)

    await bot.send_message(
        callback.from_user.id,
        "⬅️ Back to panel:",
        reply_markup=user_home_kb(),
    )


@router.callback_query(F.data == "support")
async def support(callback: CallbackQuery):
    if not await ensure_user_access(callback):
        return
    await answer_callback(callback)
    text = get_setting("support_text", "Support is not configured.")
    await bot.send_message(callback.from_user.id, text)
    await bot.send_message(
        callback.from_user.id,
        "⬅️ Back to panel:",
        reply_markup=user_home_kb(),
    )


@router.callback_query(F.data == "orders")
async def orders(callback: CallbackQuery):
    if not await ensure_user_access(callback):
        return
    rows = db_all(
        """
        SELECT pu.*, p.name, p.price
        FROM purchases pu
        JOIN packs p ON p.id=pu.pack_id
        WHERE pu.user_id=?
        ORDER BY pu.id DESC
        """,
        (callback.from_user.id,),
    )

    await answer_callback(callback)

    if not rows:
        await replace_with_message(
            callback.message,
            "📦 <b>MY ORDERS</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "No purchased packs yet.\n\n"
            "Explore the catalog to unlock premium content.",
            reply_markup=user_home_kb(),
        )
        return

    buttons = []
    for row in rows:
        status = "✅" if purchase_valid(row) else "⌛"
        buttons.append(
            [
                btn(
                    f"{status} {row['name']}",
                    callback_data=f"order:{row['id']}",
                    style="success" if purchase_valid(row) else None,
                )
            ]
        )

    buttons.append([btn("⬅️ Back", callback_data="home")])

    await replace_with_message(
        callback.message,
        "📦 <b>My Orders</b>\n\n"
        "Select a purchased pack:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data.startswith("order:"))
async def order_detail(callback: CallbackQuery):
    if not await ensure_user_access(callback):
        return
    try:
        purchase_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid order.", True)
        return

    row = db_one(
        """
        SELECT pu.*, p.name
        FROM purchases pu
        JOIN packs p ON p.id=pu.pack_id
        WHERE pu.id=? AND pu.user_id=?
        """,
        (purchase_id, callback.from_user.id),
    )

    if not row:
        await answer_callback(callback, "Order not found.", True)
        return

    if not purchase_valid(row):
        await answer_callback(callback, "This pack has expired.", True)
        return

    items = db_all(
        "SELECT * FROM delivery_items WHERE pack_id=? ORDER BY id",
        (row["pack_id"],),
    )

    await answer_callback(callback)
    await bot.send_message(
        callback.from_user.id,
        f"📦 <b>{escape(row['name'])}</b>\n\n"
        f"📅 Purchased: {row['purchased_at'][:10]}\n"
        f"⏳ Expiry: "
        f"{'Lifetime' if not row['expires_at'] else row['expires_at'][:10]}\n\n"
        "📥 <b>Delivering content...</b>",
    )

    delivered = 0
    for item in items:
        if await copy_stored_item(callback.from_user.id, item):
            delivered += 1

    await bot.send_message(
        callback.from_user.id,
        f"✅ <b>Delivery complete</b>\n"
        f"{delivered}/{len(items)} items delivered.",
        reply_markup=user_home_kb(),
    )


# ============================================================
# USER: BUY / PAYMENT
# ============================================================


@router.callback_query(F.data.startswith("buy:"))
async def buy_pack(callback: CallbackQuery):
    if not await ensure_user_access(callback):
        return
    try:
        pack_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid pack.", True)
        return

    pack = pack_row(pack_id)
    if not pack or not pack["active"]:
        await answer_callback(callback, "Pack is unavailable.", True)
        return

    existing = has_valid_purchase(callback.from_user.id, pack_id)
    if existing:
        await answer_callback(
            callback,
            "You already own this pack.",
            True,
        )
        return

    await answer_callback(callback)
    await callback.message.edit_text(
        "💳 <b>CHOOSE PAYMENT METHOD</b>\n\n"
        f"🎁 Pack: <b>{escape(pack['name'])}</b>\n"
        f"💰 Amount: <b>{money(pack['price'])}</b>\n\n"
        "Select how you want to pay:",
        reply_markup=payment_methods_kb(pack_id),
    )


@router.callback_query(F.data.startswith("paymethod:"))
async def choose_payment_method(callback: CallbackQuery):
    if not await ensure_user_access(callback):
        return

    parts = callback.data.split(":")
    if len(parts) != 3:
        await answer_callback(callback, "Invalid payment method.", True)
        return

    method = parts[1].lower()
    try:
        pack_id = int(parts[2])
    except Exception:
        await answer_callback(callback, "Invalid pack.", True)
        return

    if method not in ("upi", "binance", "gift"):
        await answer_callback(callback, "Invalid payment method.", True)
        return

    pack = pack_row(pack_id)
    if not pack or not pack["active"]:
        await answer_callback(callback, "Pack is unavailable.", True)
        return

    existing = has_valid_purchase(callback.from_user.id, pack_id)
    if existing:
        await answer_callback(callback, "You already own this pack.", True)
        return

    pending = db_one(
        """
        SELECT id FROM payments
        WHERE user_id=? AND pack_id=? AND payment_method=? AND status='pending'
        ORDER BY id DESC LIMIT 1
        """,
        (callback.from_user.id, pack_id, method),
    )

    if pending:
        payment_id = pending["id"]
    else:
        cur = db_exec(
            """
            INSERT INTO payments(
                user_id,pack_id,amount,payment_method,status,created_at
            )
            VALUES(?,?,?,?,?,?)
            """,
            (
                callback.from_user.id,
                pack_id,
                pack["price"],
                method,
                "pending",
                now_iso(),
            ),
        )
        payment_id = cur.lastrowid

    await answer_callback(callback)

    if method == "upi":
        upi = get_setting("upi_id", "").strip()
        note = get_setting("payment_note", "").strip()
        qr = get_setting("qr_file_id", "").strip()

        if not upi and not qr:
            await callback.message.answer(
                "❌ <b>UPI / QR is not configured yet.</b>\n\n"
                "Please contact support."
            )
            return

        text = (
            "💳 <b>UPI / QR PAYMENT</b>\n\n"
            f"🎁 Pack: <b>{escape(pack['name'])}</b>\n"
            f"💰 Amount: <b>{money(pack['price'])}</b>\n"
        )
        if upi:
            text += f"📲 UPI ID: <code>{escape(upi)}</code>\n"
        if note:
            text += f"\n{escape(note)}\n"
        text += "\nAfter payment, submit your screenshot + UTR."

        if qr:
            try:
                await bot.send_photo(
                    callback.from_user.id,
                    qr,
                    caption=text,
                    reply_markup=payment_kb(payment_id),
                )
                return
            except Exception as exc:
                logger.warning("Payment QR failed: %s", exc)

        await bot.send_message(
            callback.from_user.id,
            text,
            reply_markup=payment_kb(payment_id),
        )
        return

    if method == "binance":
        binance_id = get_setting("binance_id", "").strip()
        binance_qr = get_setting("binance_qr_file_id", "").strip()

        if not binance_id and not binance_qr:
            await callback.message.answer(
                "❌ <b>Binance is not configured yet.</b>\n\n"
                "Please contact support."
            )
            return

        text = (
            "🪙 <b>BINANCE PAYMENT</b>\n\n"
            f"🎁 Pack: <b>{escape(pack['name'])}</b>\n"
            f"💰 Amount: <b>{money(pack['price'])}</b>\n"
        )
        if binance_id:
            text += f"🆔 Binance ID: <code>{escape(binance_id)}</code>\n"
        text += "\nSend the payment, then submit your screenshot + transaction ID."

        if binance_qr:
            try:
                await bot.send_photo(
                    callback.from_user.id,
                    binance_qr,
                    caption=text,
                    reply_markup=payment_kb(payment_id),
                )
                return
            except Exception as exc:
                logger.warning("Binance QR failed: %s", exc)

        await bot.send_message(
            callback.from_user.id,
            text,
            reply_markup=payment_kb(payment_id),
        )
        return

    await callback.message.answer(
        "🎁 <b>GIFT CARD PAYMENT</b>\n\n"
        f"🎁 Pack: <b>{escape(pack['name'])}</b>\n"
        f"💰 Amount: <b>{money(pack['price'])}</b>\n\n"
        "Tap <b>Send Gift Card</b> and follow the steps.",
        reply_markup=gift_payment_kb(payment_id),
    )


@router.callback_query(F.data.startswith("submit:"))
async def submit_payment(callback: CallbackQuery, state: FSMContext):
    if not await ensure_user_access(callback):
        return
    try:
        payment_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid payment.", True)
        return

    payment = db_one(
        """
        SELECT * FROM payments
        WHERE id=? AND user_id=? AND status='pending'
        """,
        (payment_id, callback.from_user.id),
    )

    if not payment:
        await answer_callback(
            callback,
            "This payment request is no longer active.",
            True,
        )
        return

    method = payment["payment_method"] or "upi"
    if method == "gift":
        await answer_callback(callback, "Use Send Gift Card first.", True)
        return

    await state.clear()
    await state.set_state(SubmitPayment.screenshot)
    await state.update_data(payment_id=payment_id, admin_message_id=callback.message.message_id)

    await answer_callback(callback)
    label = "UTR / transaction ID" if method == "upi" else "Binance transaction ID"
    await callback.message.answer(
        "📸 <b>Step 1/2</b>\n\n"
        "Send your payment screenshot as a photo.\n\n"
        f"Then send your <b>{label}</b>."
    )


@router.callback_query(F.data.startswith("sendgift:"))
async def send_gift_start(callback: CallbackQuery, state: FSMContext):
    if not await ensure_user_access(callback):
        return

    try:
        payment_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid payment.", True)
        return

    payment = db_one(
        """
        SELECT * FROM payments
        WHERE id=? AND user_id=? AND payment_method='gift' AND status='pending'
        """,
        (payment_id, callback.from_user.id),
    )
    if not payment:
        await answer_callback(callback, "Gift card request is no longer active.", True)
        return

    await state.clear()
    await state.set_state(GiftCardState.code)
    await state.update_data(payment_id=payment_id)
    await answer_callback(callback)
    await callback.message.answer(
        "🎁 <b>SEND GIFT CARD</b>\n\n"
        "Send the gift card code/details here."
    )


@router.message(GiftCardState.code)
async def gift_card_code(message: Message, state: FSMContext):
    code = (message.text or "").strip()
    if len(code) < 3:
        await message.answer("❌ Please send a valid gift card.")
        return

    data = await state.get_data()
    payment_id = data.get("payment_id")
    admin_message_id = data.get("admin_message_id")
    payment = db_one(
        "SELECT * FROM payments WHERE id=? AND user_id=? AND payment_method='gift' AND status='pending'",
        (payment_id, message.from_user.id),
    )
    if not payment:
        await state.clear()
        await message.answer("Gift card request is no longer active.")
        return

    await state.update_data(giftcard_code=code)
    await state.set_state(GiftCardState.screenshot)
    await message.answer(
        "📸 <b>Step 2/2</b>\n\n"
        "Now send a screenshot of the gift card."
    )


@router.message(GiftCardState.screenshot)
async def gift_card_screenshot(message: Message, state: FSMContext):
    if not message.photo:
        await message.answer("❌ Please send the gift card screenshot as a photo.")
        return

    data = await state.get_data()
    payment_id = data.get("payment_id")
    payment = db_one(
        "SELECT * FROM payments WHERE id=? AND user_id=? AND payment_method='gift' AND status='pending'",
        (payment_id, message.from_user.id),
    )
    if not payment:
        await state.clear()
        await message.answer("Gift card request is no longer active.")
        return

    await state.update_data(
        screenshot_file_id=message.photo[-1].file_id
    )
    await state.set_state(GiftCardState.submit)
    await message.answer(
        "✅ <b>Gift card details received.</b>\n\n"
        "Review your details and submit.",
        reply_markup=gift_submit_kb(payment_id),
    )


@router.callback_query(F.data.startswith("submitgift:"))
async def submit_gift_card(callback: CallbackQuery, state: FSMContext):
    if not await ensure_user_access(callback):
        return

    try:
        payment_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid payment.", True)
        return

    payment = db_one(
        """
        SELECT * FROM payments
        WHERE id=? AND user_id=? AND payment_method='gift' AND status='pending'
        """,
        (payment_id, callback.from_user.id),
    )
    if not payment:
        await state.clear()
        await answer_callback(callback, "This payment request is no longer active.", True)
        return

    data = await state.get_data()
    code = (data.get("giftcard_code") or "").strip()
    screenshot = data.get("screenshot_file_id", "")
    if not code or not screenshot:
        await answer_callback(callback, "Gift card code and screenshot are required.", True)
        return

    duplicate = db_one(
        """
        SELECT id FROM payments
        WHERE utr=? AND status IN ('pending','approved')
        AND id<>?
        """,
        (code, payment_id),
    )
    if duplicate:
        await answer_callback(callback, "This gift card has already been submitted.", True)
        return

    db_exec(
        """
        UPDATE payments
        SET utr=?, screenshot_file_id=?
        WHERE id=?
        """,
        (code, screenshot, payment_id),
    )

    await state.clear()
    await answer_callback(callback)
    await callback.message.answer(
        "✅ <b>Gift Card Submitted</b>\n\n"
        "Your gift card is waiting for admin verification."
    )

    pay = db_one(
        """
        SELECT pay.*, p.name AS pack_name
        FROM payments pay
        JOIN packs p ON p.id=pay.pack_id
        WHERE pay.id=?
        """,
        (payment_id,),
    )
    if not pay:
        return

    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn(
                    "✅ Approve",
                    callback_data=f"approve:{payment_id}",
                    style="success",
                ),
                btn(
                    "❌ Reject",
                    callback_data=f"reject:{payment_id}",
                    style="danger",
                ),
            ]
        ]
    )

    admin_text = (
        "🎁 <b>New Gift Card Payment</b>\n\n"
        f"👤 User: <b>{escape(display_user(callback.from_user))}</b>\n"
        f"🆔 <code>{callback.from_user.id}</code>\n"
        f"🎁 Pack: <b>{escape(pay['pack_name'])}</b>\n"
        f"💵 Amount: <b>{money(pay['amount'])}</b>\n"
        f"🎟 Gift Card: <code>{escape(code)}</code>\n"
        f"🧾 Payment ID: <code>#{payment_id}</code>"
    )

    try:
        await bot.send_photo(
            ADMIN_ID,
            screenshot,
            caption=admin_text,
            reply_markup=admin_kb,
        )
    except Exception as exc:
        logger.exception("Admin gift card notification failed: %s", exc)


@router.message(SubmitPayment.screenshot)
async def payment_screenshot(message: Message, state: FSMContext):
    if not message.photo:
        await message.answer(
            "❌ Please send the payment screenshot as a photo."
        )
        return

    data = await state.get_data()
    await state.update_data(
        screenshot_file_id=message.photo[-1].file_id
    )
    await state.set_state(SubmitPayment.utr)

    payment_id = data.get("payment_id")
    payment = db_one(
        "SELECT payment_method FROM payments WHERE id=? AND user_id=?",
        (payment_id, message.from_user.id),
    )
    method = payment["payment_method"] if payment else "upi"
    label = "UTR / transaction ID" if method == "upi" else "Binance transaction ID"

    await message.answer(
        "🔢 <b>Step 2/2</b>\n\n"
        f"Now send your <b>{label}</b>."
    )


@router.message(SubmitPayment.utr)
async def payment_utr(message: Message, state: FSMContext):
    utr = (message.text or "").strip()
    if len(utr) < 3:
        await message.answer("❌ Please send a valid transaction ID.")
        return

    data = await state.get_data()
    payment_id = data.get("payment_id")

    if not payment_id:
        await state.clear()
        await message.answer("Payment session expired. Please start again.")
        return

    payment = db_one(
        "SELECT * FROM payments WHERE id=? AND user_id=?",
        (payment_id, message.from_user.id),
    )

    if not payment or payment["status"] != "pending":
        await state.clear()
        await message.answer("This payment request is no longer active.")
        return

    duplicate = db_one(
        """
        SELECT id FROM payments
        WHERE utr=? AND status IN ('pending','approved')
        AND id<>?
        """,
        (utr, payment_id),
    )

    if duplicate:
        await message.answer(
            "❌ This transaction ID has already been submitted. "
            "Please check the transaction ID."
        )
        return

    db_exec(
        """
        UPDATE payments
        SET utr=?, screenshot_file_id=?
        WHERE id=?
        """,
        (
            utr,
            data.get("screenshot_file_id", ""),
            payment_id,
        ),
    )

    await state.clear()

    method_label = "UPI" if (payment["payment_method"] or "upi") == "upi" else "Binance"
    await message.answer(
        "✅ <b>Payment Submitted</b>\n\n"
        f"Method: <b>{method_label}</b>\n"
        "Your payment is waiting for admin verification."
    )

    pay = db_one(
        """
        SELECT pay.*, p.name AS pack_name
        FROM payments pay
        JOIN packs p ON p.id=pay.pack_id
        WHERE pay.id=?
        """,
        (payment_id,),
    )

    if not pay:
        return

    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn(
                    "✅ Approve",
                    callback_data=f"approve:{payment_id}",
                    style="success",
                ),
                btn(
                    "❌ Reject",
                    callback_data=f"reject:{payment_id}",
                    style="danger",
                ),
            ]
        ]
    )

    admin_text = (
        "💰 <b>New Payment</b>\n\n"
        f"👤 User: <b>{escape(display_user(message.from_user))}</b>\n"
        f"🆔 <code>{message.from_user.id}</code>\n"
        f"🎁 Pack: <b>{escape(pay['pack_name'])}</b>\n"
        f"💵 Amount: <b>{money(pay['amount'])}</b>\n"
        f"💳 Method: <b>{'UPI / QR' if (pay['payment_method'] or 'upi') == 'upi' else 'Binance'}</b>\n"
        f"🔢 Transaction ID: <code>{escape(utr)}</code>\n"
        f"🧾 Payment ID: <code>#{payment_id}</code>"
    )

    try:
        if pay["screenshot_file_id"]:
            await bot.send_photo(
                ADMIN_ID,
                pay["screenshot_file_id"],
                caption=admin_text,
                reply_markup=admin_kb,
            )
        else:
            await bot.send_message(
                ADMIN_ID,
                admin_text,
                reply_markup=admin_kb,
            )
    except Exception as exc:
        logger.exception("Admin payment notification failed: %s", exc)


# ============================================================
# ADMIN: ACCESS
# ============================================================


@router.message(Command("admin"))
async def admin_command(message: Message, state: FSMContext):
    await state.clear()

    if not is_admin(message.from_user.id):
        return

    await message.answer(
        "🛠 <b>DarkPack Admin Panel</b>",
        reply_markup=admin_home_kb(),
    )


@router.callback_query(F.data == "admin")
async def admin_panel(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await answer_callback(callback, "Not authorized.", True)
        return

    await state.clear()
    await answer_callback(callback)

    try:
        await callback.message.edit_text(
            "🛠 <b>DarkPack Admin Panel</b>",
            reply_markup=admin_home_kb(),
        )
    except Exception:
        await bot.send_message(
            callback.from_user.id,
            "🛠 <b>DarkPack Admin Panel</b>",
            reply_markup=admin_home_kb(),
        )


# ============================================================
# ADMIN: PACKS
# ============================================================


@router.callback_query(F.data == "adm_packs")
async def admin_packs(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    rows = db_all("SELECT * FROM packs ORDER BY id DESC")

    if not rows:
        text = "📦 <b>Packs</b>\n\nNo packs created yet."
    else:
        lines = ["📦 <b>Packs</b>\n"]
        for row in rows:
            status = "🟢 ON" if row["active"] else "🔴 OFF"
            lines.append(
                f"#{row['id']} • <b>{escape(row['name'])}</b>\n"
                f"💰 {money(row['price'])} • "
                f"⏳ {row['validity_days']} days • "
                f"📥 {delivery_count(row['id'])} items • {status}"
            )
        text = "\n\n".join(lines)

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("➕ Add Pack", callback_data="adm_add_pack", style="success")],
            [btn("🔧 Manage Pack", callback_data="adm_manage_packs")],
            [btn("⬅️ Admin Panel", callback_data="admin")],
        ]
    )

    await answer_callback(callback)
    await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "adm_add_pack")
async def admin_add_pack(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(AddPack.name)
    await answer_callback(callback)
    await callback.message.answer(
        "📦 <b>Create Pack</b>\n\n"
        "<b>Step 1/5</b>\n"
        "Send pack name."
    )


@router.message(AddPack.name)
async def add_pack_name(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    name = (message.text or "").strip()
    if not name:
        await message.answer("❌ Pack name cannot be empty.")
        return

    await state.update_data(name=name)
    await state.set_state(AddPack.price)
    await message.answer(
        "<b>Step 2/5</b>\n"
        "Send price in ₹. Example: <code>99</code>"
    )


@router.message(AddPack.price)
async def add_pack_price(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    try:
        price = float((message.text or "").strip())
        if price <= 0:
            raise ValueError
    except Exception:
        await message.answer("❌ Enter a valid positive price.")
        return

    await state.update_data(price=price)
    await state.set_state(AddPack.validity)
    await message.answer(
        "<b>Step 3/5</b>\n"
        "Send validity in days.\n"
        "Use <code>0</code> for Lifetime."
    )


@router.message(AddPack.validity)
async def add_pack_validity(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    try:
        days = int((message.text or "").strip())
        if days < 0:
            raise ValueError
    except Exception:
        await message.answer(
            "❌ Enter a whole number like 30 or 0."
        )
        return

    await state.update_data(validity_days=days)
    await state.set_state(AddPack.description)
    await message.answer(
        "<b>Step 4/5</b>\n"
        "Send the short description."
    )


@router.message(AddPack.description)
async def add_pack_description(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    description = message.html_text or message.text or ""
    await state.update_data(description=description)
    await state.set_state(AddPack.delivery)

    await message.answer(
        "<b>Step 5/5 — Delivery Content</b>\n\n"
        "Now send content messages one by one.\n"
        "Supported: text, photo, video, document, audio, voice, "
        "animation, sticker and other copyable Telegram messages.\n\n"
        "When finished, send <code>DONE</code>."
    )


@router.message(AddPack.delivery)
async def add_pack_delivery(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    if (message.text or "").strip().upper() == "DONE":
        data = await state.get_data()
        items = data.get("delivery_items", [])

        if not items:
            await message.answer(
                "❌ Add at least one delivery item before DONE."
            )
            return

        cur = db_exec(
            """
            INSERT INTO packs(
                name,price,validity_days,short_desc,active,created_at
            )
            VALUES(?,?,?,?,1,?)
            """,
            (
                data["name"],
                data["price"],
                data["validity_days"],
                data["description"],
                now_iso(),
            ),
        )
        pack_id = cur.lastrowid

        for item in items:
            db_exec(
                """
                INSERT INTO delivery_items(
                    pack_id,source_chat_id,source_message_id,
                    item_type,created_at
                )
                VALUES(?,?,?,?,?)
                """,
                (
                    pack_id,
                    item["chat_id"],
                    item["message_id"],
                    item["type"],
                    now_iso(),
                ),
            )

        await state.clear()

        await message.answer(
            f"✅ <b>Pack Created</b>\n\n"
            f"🎁 {escape(data['name'])}\n"
            f"💰 {money(data['price'])}\n"
            f"📥 Delivery items: {len(items)}",
            reply_markup=admin_home_kb(),
        )
        return

    items = (await state.get_data()).get("delivery_items", [])
    items.append(
        {
            "chat_id": message.chat.id,
            "message_id": message.message_id,
            "type": getattr(message.content_type, "value", "unknown"),
        }
    )
    await state.update_data(delivery_items=items)

    await message.answer(
        f"✅ Delivery item #{len(items)} added.\n"
        "Send another item or <code>DONE</code>."
    )


@router.callback_query(F.data == "adm_manage_packs")
async def admin_manage_packs(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    rows = db_all("SELECT * FROM packs ORDER BY id DESC")
    buttons = [
        [
            btn(
                f"#{row['id']} {row['name']}",
                callback_data=f"manage_pack:{row['id']}",
            )
        ]
        for row in rows
    ]

    buttons.append([btn("⬅️ Back", callback_data="adm_packs")])

    await answer_callback(callback)
    await callback.message.edit_text(
        "🔧 <b>Manage Pack</b>\n\nSelect a pack:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data.startswith("manage_pack:"))
async def manage_pack(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    try:
        pack_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid pack.", True)
        return

    pack = pack_row(pack_id)
    if not pack:
        await answer_callback(callback, "Pack not found.", True)
        return

    toggle_text = (
        "🔴 Disable Pack"
        if pack["active"]
        else "🟢 Enable Pack"
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                btn(
                    toggle_text,
                    callback_data=f"toggle_pack:{pack_id}",
                    style="danger" if pack["active"] else "success",
                )
            ],
            [
                btn(
                    "🗑 Delete Pack",
                    callback_data=f"delete_pack:{pack_id}",
                    style="danger",
                )
            ],
            [btn("⬅️ Back", callback_data="adm_manage_packs")],
        ]
    )

    await answer_callback(callback)
    await callback.message.edit_text(
        f"🔧 <b>{escape(pack['name'])}</b>\n\n"
        f"💰 {money(pack['price'])}\n"
        f"⏳ {pack['validity_days']} days\n"
        f"📥 {delivery_count(pack_id)} delivery items\n"
        f"📌 Status: {'ON' if pack['active'] else 'OFF'}\n\n"
        f"{escape(pack['short_desc'] or '')}",
        reply_markup=kb,
    )


@router.callback_query(F.data.startswith("toggle_pack:"))
async def toggle_pack(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    try:
        pack_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid pack.", True)
        return

    pack = pack_row(pack_id)

    if not pack:
        await answer_callback(callback, "Pack not found.", True)
        return

    db_exec(
        "UPDATE packs SET active=? WHERE id=?",
        (0 if pack["active"] else 1, pack_id),
    )
    await answer_callback(callback, "Updated.")
    await manage_pack(callback)


@router.callback_query(F.data.startswith("delete_pack:"))
async def delete_pack(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    try:
        pack_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid pack.", True)
        return

    pack = pack_row(pack_id)
    if not pack:
        await answer_callback(callback, "Pack not found.", True)
        return

    try:
        db_exec("DELETE FROM packs WHERE id=?", (pack_id,))
        await answer_callback(callback, "Pack deleted.")
    except sqlite3.IntegrityError:
        # Keep payment/purchase history intact instead of letting the
        # callback crash when the pack has already been purchased.
        db_exec("UPDATE packs SET active=0 WHERE id=?", (pack_id,))
        await answer_callback(
            callback,
            "Pack has purchase history, so it was disabled instead.",
            True,
        )

    await admin_manage_packs(callback)


# ============================================================
# ADMIN: WELCOME
# ============================================================


@router.callback_query(F.data == "adm_welcome")
async def admin_welcome(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    text_status = (
        "Configured ✅"
        if get_setting("welcome_text", "").strip()
        else "Empty ❌"
    )
    image_status = (
        "Configured ✅"
        if get_setting("welcome_image_file_id", "").strip()
        else "Not configured ❌"
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("📝 Set Welcome Text", callback_data="set_welcome_text")],
            [btn("🖼 Set Welcome Image", callback_data="set_welcome_image")],
            [btn("🗑 Remove Welcome Image", callback_data="remove_welcome_image", style="danger")],
            [btn("👁 Preview", callback_data="preview_welcome")],
            [btn("⬅️ Admin Panel", callback_data="admin")],
        ]
    )

    await answer_callback(callback)
    await callback.message.edit_text(
        "👋 <b>Welcome Settings</b>\n\n"
        f"📝 Text: <b>{text_status}</b>\n"
        f"🖼 Image: <b>{image_status}</b>\n\n"
        "Text and image are independent.",
        reply_markup=kb,
    )


@router.callback_query(F.data == "set_welcome_text")
async def set_welcome_text_start(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(WelcomeState.text)
    await answer_callback(callback)
    await callback.message.answer(
        "📝 <b>Welcome Text</b>\n\n"
        "Send the text users should receive on /start.\n"
        "HTML formatting is supported."
    )


@router.message(WelcomeState.text)
async def save_welcome_text(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    text = message.html_text or message.text or ""
    if not text.strip():
        await message.answer("❌ Welcome text cannot be empty.")
        return

    set_setting("welcome_text", text)
    await state.clear()
    await message.answer(
        "✅ Welcome text saved.",
        reply_markup=admin_home_kb(),
    )


@router.callback_query(F.data == "set_welcome_image")
async def set_welcome_image_start(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(WelcomeState.image)
    await answer_callback(callback)
    await callback.message.answer(
        "🖼 <b>Welcome Image</b>\n\n"
        "Send the image as a photo."
    )


@router.message(WelcomeState.image)
async def save_welcome_image(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    if not message.photo:
        await message.answer("❌ Please send an image as a photo.")
        return

    set_setting(
        "welcome_image_file_id",
        message.photo[-1].file_id,
    )
    await state.clear()
    await message.answer(
        "✅ Welcome image saved.",
        reply_markup=admin_home_kb(),
    )


@router.callback_query(F.data == "remove_welcome_image")
async def remove_welcome_image(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    set_setting("welcome_image_file_id", "")
    await answer_callback(callback, "Welcome image removed.")
    await admin_welcome(callback)


@router.callback_query(F.data == "preview_welcome")
async def preview_welcome(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    await answer_callback(callback)
    await send_welcome(callback.from_user.id)


# ============================================================
# ADMIN: SUPPORT
# ============================================================


@router.callback_query(F.data == "adm_support")
async def admin_support(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(SupportState.text)
    await answer_callback(callback)
    await callback.message.answer(
        "🛟 Send the new support text."
    )


@router.message(SupportState.text)
async def save_support(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    text = message.html_text or message.text or ""
    set_setting("support_text", text)
    await state.clear()
    await message.answer(
        "✅ Support text saved.",
        reply_markup=admin_home_kb(),
    )


# ============================================================
# ADMIN: DEMO
# ============================================================


@router.callback_query(F.data == "adm_demo")
async def admin_demo(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("📝 Set Demo Text", callback_data="set_demo_text")],
            [btn("📥 Add Demo Content", callback_data="add_demo_content", style="success")],
            [btn("🗑 Clear Demo Content", callback_data="clear_demo_content", style="danger")],
            [btn("⬅️ Admin Panel", callback_data="admin")],
        ]
    )

    await answer_callback(callback)
    await callback.message.edit_text(
        "🎬 <b>Demo Settings</b>",
        reply_markup=kb,
    )


@router.callback_query(F.data == "set_demo_text")
async def set_demo_text_start(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(DemoState.text)
    await answer_callback(callback)
    await callback.message.answer(
        "📝 Send the demo text."
    )


@router.message(DemoState.text)
async def save_demo_text(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    set_setting(
        "demo_text",
        message.html_text or message.text or "",
    )
    await state.clear()
    await message.answer(
        "✅ Demo text saved.",
        reply_markup=admin_home_kb(),
    )


@router.callback_query(F.data == "add_demo_content")
async def add_demo_content_start(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(DemoState.content)
    await answer_callback(callback)
    await callback.message.answer(
        "📥 Send demo content one message at a time.\n"
        "Text, photo, video, document, audio, voice, animation, sticker, etc.\n\n"
        "Send <code>DONE</code> when finished."
    )


@router.message(DemoState.content)
async def save_demo_content(
    message: Message,
    state: FSMContext,
):
    if not is_admin(message.from_user.id):
        return

    if (message.text or "").strip().upper() == "DONE":
        data = await state.get_data()
        items = data.get("items", [])
        if not items:
            await message.answer("❌ Add at least one demo item before DONE.")
            return

        for item in items:
            db_exec(
                """
                INSERT INTO demo_items(
                    source_chat_id,source_message_id,item_type,created_at
                )
                VALUES(?,?,?,?)
                """,
                (
                    item["chat_id"],
                    item["message_id"],
                    item["type"],
                    now_iso(),
                ),
            )

        await state.clear()
        await message.answer(
            f"✅ Demo content saved. {len(items)} item(s) added.",
            reply_markup=admin_home_kb(),
        )
        return

    items = (await state.get_data()).get("items", [])
    items.append(
        {
            "chat_id": message.chat.id,
            "message_id": message.message_id,
            "type": getattr(message.content_type, "value", "unknown"),
        }
    )
    await state.update_data(items=items)

    await message.answer(
        f"✅ Demo item #{len(items)} added.\n"
        "Send another or DONE."
    )


@router.callback_query(F.data == "clear_demo_content")
async def clear_demo_content(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    db_exec("DELETE FROM demo_items")
    await answer_callback(callback, "Demo content cleared.")
    await admin_demo(callback)


# ============================================================
# ADMIN: STATS
# ============================================================


@router.callback_query(F.data == "adm_stats")
async def admin_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    users = db_one("SELECT COUNT(*) c FROM users")["c"]
    packs = db_one("SELECT COUNT(*) c FROM packs")["c"]
    purchases = db_one("SELECT COUNT(*) c FROM purchases")["c"]
    payments = db_one("SELECT COUNT(*) c FROM payments")["c"]
    pending = db_one(
        "SELECT COUNT(*) c FROM payments WHERE status='pending'"
    )["c"]
    approved = db_one(
        "SELECT COUNT(*) c FROM payments WHERE status='approved'"
    )["c"]
    rejected = db_one(
        "SELECT COUNT(*) c FROM payments WHERE status='rejected'"
    )["c"]
    revenue = db_one(
        "SELECT COALESCE(SUM(amount),0) s "
        "FROM payments WHERE status='approved'"
    )["s"]

    text = (
        "📊 <b>DARKPACK • CONTROL CENTER</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "👥 <b>COMMUNITY</b>\n"
        f"   └─ Registered users: <b>{users:,}</b>\n\n"
        "📦 <b>CATALOG</b>\n"
        f"   └─ Active + archived packs: <b>{packs:,}</b>\n\n"
        "🛒 <b>SALES</b>\n"
        f"   └─ Completed orders: <b>{purchases:,}</b>\n"
        f"   └─ Gross revenue: <b>{money(revenue)}</b>\n\n"
        "💳 <b>PAYMENTS</b>\n"
        f"   ├─ Approved: <b>{approved:,}</b>\n"
        f"   ├─ Pending review: <b>{pending:,}</b>\n"
        f"   ├─ Rejected: <b>{rejected:,}</b>\n"
        f"   └─ Total requests: <b>{payments:,}</b>\n\n"
        "✨ <i>DarkPack system status: operational</i>"
    )

    await answer_callback(callback)
    await callback.message.edit_text(
        text,
        reply_markup=admin_back_kb(),
    )


# ============================================================
# ADMIN: PAYMENTS / PURCHASES
# ============================================================


@router.callback_query(F.data == "adm_payments")
async def admin_payments(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    rows = db_all(
        """
        SELECT pay.id, pay.amount, pay.status, pay.utr,
               pay.payment_method, pay.created_at, u.user_id, u.username,
               p.name
        FROM payments pay
        JOIN users u ON u.user_id=pay.user_id
        JOIN packs p ON p.id=pay.pack_id
        ORDER BY pay.id DESC
        LIMIT 30
        """
    )

    if not rows:
        text = "💰 <b>Payments</b>\n\nNo payment records."
    else:
        lines = ["💰 <b>Latest Payments</b>\n"]
        for row in rows:
            lines.append(
                f"#{row['id']} • {escape(row['name'])} • "
                f"{money(row['amount'])} • <b>{row['status']}</b>\n"
                f"👤 <code>{row['user_id']}</code> • "
                f"Method: <b>{'UPI / QR' if (row['payment_method'] or 'upi') == 'upi' else 'Binance' if row['payment_method'] == 'binance' else 'Gift Card'}</b>\n"
                f"UTR/Code: <code>{escape(row['utr'] or '-')}</code>"
            )
        text = "\n\n".join(lines)

    await answer_callback(callback)
    await callback.message.edit_text(
        text,
        reply_markup=admin_back_kb(),
    )


@router.callback_query(F.data == "adm_purchases")
async def admin_purchases(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    rows = db_all(
        """
        SELECT pu.id, pu.user_id, pu.purchased_at,
               pu.expires_at, p.name, p.price
        FROM purchases pu
        JOIN packs p ON p.id=pu.pack_id
        ORDER BY pu.id DESC
        LIMIT 30
        """
    )

    if not rows:
        text = "🛒 <b>Purchases</b>\n\nNo purchases yet."
    else:
        lines = ["🛒 <b>Latest Purchases</b>\n"]
        for row in rows:
            expiry = (
                "Lifetime"
                if not row["expires_at"]
                else row["expires_at"][:10]
            )
            lines.append(
                f"#{row['id']} • <b>{escape(row['name'])}</b> • "
                f"{money(row['price'])}\n"
                f"👤 <code>{row['user_id']}</code> • "
                f"📅 {row['purchased_at'][:10]} • "
                f"⏳ {expiry}"
            )
        text = "\n\n".join(lines)

    await answer_callback(callback)
    await callback.message.edit_text(
        text,
        reply_markup=admin_back_kb(),
    )


# ============================================================
# ADMIN: APPROVE / REJECT
# ============================================================


@router.callback_query(F.data.startswith("approve:"))
async def approve_payment(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    try:
        payment_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid payment.", True)
        return

    pay = db_one(
        """
        SELECT pay.*, p.name AS pack_name, p.validity_days
        FROM payments pay
        JOIN packs p ON p.id=pay.pack_id
        WHERE pay.id=?
        """,
        (payment_id,),
    )

    if not pay or pay["status"] != "pending":
        await answer_callback(
            callback,
            "Already processed.",
            True,
        )
        return

    existing = db_one(
        "SELECT id FROM purchases WHERE payment_id=?",
        (payment_id,),
    )
    if existing:
        await answer_callback(
            callback,
            "Already delivered.",
            True,
        )
        return

    expires = None
    if int(pay["validity_days"]) > 0:
        expires = (
            datetime.now(timezone.utc)
            + timedelta(days=int(pay["validity_days"]))
        ).isoformat()

    # Commit approval + purchase before attempting delivery.
    db_exec(
        """
        UPDATE payments
        SET status='approved', reviewed_at=?
        WHERE id=?
        """,
        (now_iso(), payment_id),
    )

    db_exec(
        """
        INSERT INTO purchases(
            user_id,pack_id,payment_id,purchased_at,expires_at
        )
        VALUES(?,?,?,?,?)
        """,
        (
            pay["user_id"],
            pay["pack_id"],
            payment_id,
            now_iso(),
            expires,
        ),
    )

    items = db_all(
        "SELECT * FROM delivery_items WHERE pack_id=? ORDER BY id",
        (pay["pack_id"],),
    )

    delivered = 0

    try:
        await bot.send_message(
            pay["user_id"],
            "✅ <b>Payment Approved</b>\n\n"
            f"🎁 Pack: <b>{escape(pay['pack_name'])}</b>\n"
            "📥 Your content is being delivered.",
        )

        for item in items:
            if await copy_stored_item(pay["user_id"], item):
                delivered += 1

        await bot.send_message(
            pay["user_id"],
            "📦 <b>Delivery Complete</b>\n\n"
            f"{delivered}/{len(items)} items delivered.\n\n"
            "You can access the pack again from <b>My Orders</b>.",
            reply_markup=user_home_kb(),
        )

        await answer_callback(
            callback,
            "Approved and delivered.",
        )

    except TelegramForbiddenError:
        await answer_callback(
            callback,
            "Approved, but user blocked the bot.",
            True,
        )
    except Exception as exc:
        logger.exception("Delivery error: %s", exc)
        await answer_callback(
            callback,
            "Payment approved, but delivery encountered an error.",
            True,
        )

    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass


@router.callback_query(F.data.startswith("reject:"))
async def reject_payment(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        return

    try:
        payment_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid payment.", True)
        return

    pay = db_one(
        "SELECT * FROM payments WHERE id=?",
        (payment_id,),
    )

    if not pay or pay["status"] != "pending":
        await answer_callback(
            callback,
            "Already processed.",
            True,
        )
        return

    await state.clear()
    await state.set_state(RejectPayment.reason)
    await state.update_data(payment_id=payment_id)

    await answer_callback(callback)
    await callback.message.answer(
        "❌ <b>Reject Payment</b>\n\n"
        "Please send the <b>reason for rejection</b>.\n"
        "This reason will be shown to the user."
    )


@router.message(RejectPayment.reason)
async def reject_payment_reason(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    reason = (message.text or "").strip()
    if not reason:
        await message.answer("❌ Please send a rejection reason.")
        return

    data = await state.get_data()
    payment_id = data.get("payment_id")
    if not payment_id:
        await state.clear()
        await message.answer("Payment rejection session expired.")
        return

    pay = db_one(
        "SELECT * FROM payments WHERE id=?",
        (payment_id,),
    )

    if not pay or pay["status"] != "pending":
        await state.clear()
        await message.answer("❌ This payment is already processed.")
        return

    db_exec(
        """
        UPDATE payments
        SET status='rejected', reviewed_at=?, rejection_reason=?
        WHERE id=?
        """,
        (now_iso(), reason, payment_id),
    )

    await state.clear()

    try:
        if admin_message_id:
            await bot.edit_message_reply_markup(
                chat_id=ADMIN_ID,
                message_id=admin_message_id,
                reply_markup=None,
            )
    except Exception:
        pass

    try:
        await bot.send_message(
            pay["user_id"],
            "❌ <b>Payment Rejected</b>\n\n"
            f"📝 <b>Reason:</b> {escape(reason)}\n\n"
            "Please correct the issue and submit a new payment.",
            reply_markup=user_home_kb(),
        )
    except Exception:
        pass

    await message.answer(
        "❌ <b>Payment Rejected</b>\n\n"
        f"🧾 Payment ID: <code>#{payment_id}</code>\n"
        f"📝 Reason: <b>{escape(reason)}</b>"
    )


# ============================================================
# ADMIN: BROADCAST
# ============================================================


@router.callback_query(F.data == "adm_broadcast")
async def admin_broadcast(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(BroadcastState.message)
    await answer_callback(callback)
    await callback.message.answer(
        "📣 <b>Broadcast</b>\n\n"
        "Send the message you want to broadcast.\n"
        "Text, photo, video, document, audio, etc. are supported.\n\n"
        "The bot will copy that message to all registered users."
    )


@router.message(BroadcastState.message)
async def do_broadcast(
    message: Message,
    state: FSMContext,
):
    if not is_admin(message.from_user.id):
        return

    await state.clear()

    users = db_all("SELECT user_id FROM users")
    status = await message.answer(
        f"📣 Starting broadcast to {len(users)} users..."
    )

    sent = 0
    failed = 0

    for row in users:
        try:
            await bot.copy_message(
                chat_id=row["user_id"],
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
            sent += 1
        except Exception:
            failed += 1

        await asyncio.sleep(0.05)

    await status.edit_text(
        "✅ <b>Broadcast Complete</b>\n\n"
        f"📤 Sent: <b>{sent}</b>\n"
        f"❌ Failed: <b>{failed}</b>",
        reply_markup=admin_home_kb(),
    )


# ============================================================
# ADMIN: FORCE JOIN
# ============================================================


@router.callback_query(F.data == "adm_force")
async def admin_force(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    rows = db_all(
        "SELECT * FROM force_channels ORDER BY id"
    )

    if rows:
        channel_text = "\n".join(
            f"#{row['id']} • {escape(row['channel'])}"
            for row in rows
        )
    else:
        channel_text = "No force-join channels configured."

    buttons = [
        [btn("➕ Add Channel", callback_data="add_force", style="success")]
    ]

    for row in rows:
        buttons.append(
            [
                btn(
                    f"🗑 Remove #{row['id']}",
                    callback_data=f"remove_force:{row['id']}",
                    style="danger",
                )
            ]
        )

    buttons.append([btn("⬅️ Admin Panel", callback_data="admin")])

    await answer_callback(callback)
    await callback.message.edit_text(
        "📢 <b>Force Join Channels</b>\n\n"
        f"{channel_text}\n\n"
        "For membership checking, the bot must be able to access "
        "the target channel.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data == "add_force")
async def add_force_start(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(ForceState.channel)
    await answer_callback(callback)
    await callback.message.answer(
        "📢 Send the channel username, e.g. <code>@mychannel</code>.\n"
        "For private channels, use the numeric chat ID if available."
    )


@router.message(ForceState.channel)
async def save_force_channel(
    message: Message,
    state: FSMContext,
):
    if not is_admin(message.from_user.id):
        return

    channel = (message.text or "").strip()

    if not channel:
        await message.answer("❌ Send a valid public channel username like <code>@mychannel</code>.")
        return

    if not channel.startswith("@") and not channel.lstrip("-").isdigit():
        channel = "@" + channel

    # Force-join depends on getChatMember. Telegram documents that checking
    # other users is guaranteed when the bot is an administrator in the chat.
    # Validate that requirement at setup time instead of discovering it later.
    try:
        me = await bot.get_me()
        bot_member = await bot.get_chat_member(channel, me.id)
        bot_status = getattr(bot_member.status, "value", bot_member.status)
        if bot_status not in ("administrator", "creator"):
            await message.answer(
                "❌ <b>Force Join Not Ready</b>\n\n"
                "Add the bot as an <b>Administrator</b> in that channel first, "
                "then add the channel again."
            )
            return
    except Exception as exc:
        logger.warning("Force-join channel validation failed for %s: %s", channel, exc)
        await message.answer(
            "❌ <b>Channel verification failed.</b>\n\n"
            "Make sure the channel is correct and the bot is an administrator with "
            "permission to view channel members."
        )
        return

    try:
        db_exec(
            "INSERT INTO force_channels(channel) VALUES(?)",
            (channel,),
        )
    except sqlite3.IntegrityError:
        await message.answer("❌ This channel is already configured.")
        return

    await state.clear()
    await message.answer(
        "✅ <b>Force Join Activated</b>\n\n"
        f"📢 Channel: <code>{escape(channel)}</code>\n"
        "🔐 Membership gate: <b>ON</b>",
        reply_markup=admin_home_kb(),
    )


@router.callback_query(F.data.startswith("remove_force:"))
async def remove_force(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    try:
        channel_id = int(callback.data.split(":", 1)[1])
    except Exception:
        await answer_callback(callback, "Invalid channel.", True)
        return

    db_exec(
        "DELETE FROM force_channels WHERE id=?",
        (channel_id,),
    )

    await answer_callback(callback, "Channel removed.")
    await admin_force(callback)


# ============================================================
# ADMIN: PAYMENT SETTINGS
# ============================================================


@router.callback_query(F.data == "adm_payment")
async def admin_payment(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        return

    upi = get_setting("upi_id", "")
    note = get_setting("payment_note", "")
    qr = get_setting("qr_file_id", "")
    binance_id = get_setting("binance_id", "")
    binance_qr = get_setting("binance_qr_file_id", "")

    text = (
        "💳 <b>Payment Settings</b>\n\n"
        f"<b>UPI / QR</b>\n"
        f"📲 UPI ID: <code>{escape(upi) if upi else 'Not configured'}</code>\n"
        f"🖼 QR: <b>{'Configured ✅' if qr else 'Not configured ❌'}</b>\n\n"
        f"<b>Binance</b>\n"
        f"🆔 Binance ID: <code>{escape(binance_id) if binance_id else 'Not configured'}</code>\n"
        f"🖼 Binance QR: <b>{'Configured ✅' if binance_qr else 'Not configured ❌'}</b>\n\n"
        f"📝 Note: {escape(note) if note else 'Not configured'}\n"
        "🎁 Gift Cards: <b>Manual verification</b>"
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("📲 Set UPI ID", callback_data="set_upi")],
            [btn("🖼 Set UPI / Payment QR", callback_data="set_qr")],
            [btn("🆔 Set Binance ID", callback_data="set_binance_id")],
            [btn("🖼 Set Binance QR", callback_data="set_binance_qr")],
            [btn("📝 Set Payment Note", callback_data="set_note")],
            [btn("⬅️ Admin Panel", callback_data="admin")],
        ]
    )

    await answer_callback(callback)
    await callback.message.edit_text(
        text,
        reply_markup=kb,
    )


@router.callback_query(F.data == "set_upi")
async def set_upi_start(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(PaymentState.upi)
    await answer_callback(callback)
    await callback.message.answer(
        "📲 Send your UPI ID."
    )


@router.message(PaymentState.upi)
async def save_upi(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    upi = (message.text or "").strip()
    if not upi:
        await message.answer("❌ UPI ID cannot be empty.")
        return

    set_setting("upi_id", upi)
    await state.clear()
    await message.answer(
        "✅ UPI ID saved.",
        reply_markup=admin_home_kb(),
    )


@router.callback_query(F.data == "set_binance_id")
async def set_binance_id_start(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(PaymentState.binance_id)
    await answer_callback(callback)
    await callback.message.answer(
        "🆔 Send your Binance ID / payment ID."
    )


@router.message(PaymentState.binance_id)
async def save_binance_id(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    value = (message.text or "").strip()
    if not value:
        await message.answer("❌ Binance ID cannot be empty.")
        return

    set_setting("binance_id", value)
    await state.clear()
    await message.answer(
        "✅ Binance ID saved.",
        reply_markup=admin_home_kb(),
    )


@router.callback_query(F.data == "set_note")
async def set_note_start(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(PaymentState.note)
    await answer_callback(callback)
    await callback.message.answer(
        "📝 Send the payment instructions/note."
    )


@router.message(PaymentState.note)
async def save_note(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    set_setting(
        "payment_note",
        message.html_text or message.text or "",
    )
    await state.clear()
    await message.answer(
        "✅ Payment note saved.",
        reply_markup=admin_home_kb(),
    )


@router.callback_query(F.data == "set_qr")
async def set_qr_start(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(PaymentState.qr)
    await answer_callback(callback)
    await callback.message.answer(
        "🖼 Send the UPI / payment QR as a photo."
    )


@router.message(PaymentState.qr)
async def save_qr(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    if not message.photo:
        await message.answer(
            "❌ Please send the QR as a photo."
        )
        return

    set_setting(
        "qr_file_id",
        message.photo[-1].file_id,
    )
    await state.clear()
    await message.answer(
        "✅ UPI / payment QR saved.",
        reply_markup=admin_home_kb(),
    )


@router.callback_query(F.data == "set_binance_qr")
async def set_binance_qr_start(
    callback: CallbackQuery,
    state: FSMContext,
):
    if not is_admin(callback.from_user.id):
        return

    await state.clear()
    await state.set_state(PaymentState.binance_qr)
    await answer_callback(callback)
    await callback.message.answer(
        "🖼 Send the Binance QR as a photo."
    )


@router.message(PaymentState.binance_qr)
async def save_binance_qr(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    if not message.photo:
        await message.answer(
            "❌ Please send the Binance QR as a photo."
        )
        return

    set_setting(
        "binance_qr_file_id",
        message.photo[-1].file_id,
    )
    await state.clear()
    await message.answer(
        "✅ Binance QR saved.",
        reply_markup=admin_home_kb(),
    )


# ============================================================
# ERROR HANDLING
# ============================================================


@router.errors()
async def router_error_handler(event):
    exc = event.exception
    logger.exception("Unhandled update error: %s", exc)

    try:
        if event.update.callback_query:
            await answer_callback(
                event.update.callback_query,
                "Something went wrong. Please try again.",
                True,
            )
    except Exception:
        pass


# ============================================================
# STARTUP
# ============================================================


async def main():
    logger.info("==========================================")
    logger.info("DarkPack starting...")
    logger.info("Admin ID: %s", ADMIN_ID)
    logger.info("Database: %s", DB_FILE)
    logger.info("==========================================")

    me = await bot.get_me()
    logger.info("Connected as @%s (ID %s)", me.username, me.id)

    # Prevent an old webhook from stopping polling.
    await bot.delete_webhook(drop_pending_updates=True)

    await dp.start_polling(
        bot,
        allowed_updates=dp.resolve_used_update_types(),
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped.")
