# -*- coding: utf-8 -*-
# ==============================================================================
#  SAMI GLORY — Telegram Bot (Integrated with app.py)
#  Deploy on Render: python telegram_bot.py
# ==============================================================================

import asyncio
import json
import os
import sys
import time
from datetime import datetime
from typing import Optional

# aiogram 3.x
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart, CommandObject
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
)
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest

# aiohttp for web server
from aiohttp import web

# ---- Import existing SAMI backend ----
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app as sami


# ==============================================================================
#  CONFIG (from environment)
# ==============================================================================
TG_TOKEN          = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_IDS         = {int(x) for x in os.environ.get("TELEGRAM_ADMIN_IDS", "").split(",") if x.strip().isdigit()}

# Force-subscribe channels: "@ch1,@ch2,@ch3,@ch4" or private IDs "-100xxx"
_FORCE_RAW        = os.environ.get("FORCE_CHANNELS", "").strip()
FORCE_CHANNELS    = [c.strip() for c in _FORCE_RAW.split(",") if c.strip()]

# Channel display names (optional)
_FORCE_NAMES_RAW  = os.environ.get("FORCE_CHANNEL_NAMES", "").strip()
FORCE_CHANNEL_NAMES = [n.strip() for n in _FORCE_NAMES_RAW.split(",") if n.strip()]

# Channel invite links (for private channels)
_FORCE_LINKS_RAW  = os.environ.get("FORCE_CHANNEL_LINKS", "").strip()
FORCE_CHANNEL_LINKS = [l.strip() for l in _FORCE_LINKS_RAW.split(",") if l.strip()]

LAUNCH_COST       = int(os.environ.get("LAUNCH_COST", "5"))
REFER_BONUS       = int(os.environ.get("REFER_BONUS", "1"))
STARTING_CREDITS  = int(os.environ.get("STARTING_CREDITS", "20"))
DEFAULT_REGION    = os.environ.get("DEFAULT_REGION", "BD").upper()
BOTS_PER_LAUNCH   = int(os.environ.get("BOTS_PER_LAUNCH", "4"))

DB_FILE = os.path.join(sami.CURRENT_DIR, "telegram_users.json")

# Runtime state
_user_states: dict = {}         # {tg_id: {"state": str, "data": dict}}
_launch_lock = asyncio.Lock()


# ==============================================================================
#  DATABASE (JSON file)
# ==============================================================================
def load_db() -> dict:
    if not os.path.exists(DB_FILE):
        return {"users": {}, "created": time.time()}
    try:
        with open(DB_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"users": {}, "created": time.time()}


def save_db(db: dict) -> None:
    tmp = DB_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(db, f, indent=2, ensure_ascii=False)
        os.replace(tmp, DB_FILE)
    except Exception as e:
        print(f"[DB] save error: {e}")


def get_user(db: dict, user_id: int) -> dict:
    uid = str(user_id)
    if uid not in db["users"]:
        db["users"][uid] = {
            "id": user_id,
            "username": "",
            "first_name": "",
            "credits": STARTING_CREDITS,
            "referred_by": None,
            "referrals": [],
            "banned": False,
            "banned_reason": "",
            "joined_at": time.time(),
            "last_seen": time.time(),
            "bots": [],           # [{guild_id, region, group_id, launched_at, uids}]
        }
        save_db(db)
    return db["users"][uid]


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


# ==============================================================================
#  HELPERS — Force Subscribe
# ==============================================================================
def _channel_link(idx: int, ch: str) -> str:
    # Prefer explicit link
    if idx < len(FORCE_CHANNEL_LINKS):
        return FORCE_CHANNEL_LINKS[idx]
    # Else derive for public channel
    if ch.startswith("@"):
        return f"https://t.me/{ch.lstrip('@')}"
    if ch.startswith("-100"):
        return f"https://t.me/c/{ch.replace('-100', '')}"
    return "https://t.me"


def _channel_name(idx: int, ch: str) -> str:
    if idx < len(FORCE_CHANNEL_NAMES):
        return FORCE_CHANNEL_NAMES[idx]
    return ch.lstrip("@") or f"Channel {idx+1}"


async def check_membership(bot: Bot, user_id: int) -> tuple[bool, list]:
    """Returns (all_joined, missing_channels_with_index)"""
    if not FORCE_CHANNELS:
        return True, []
    missing = []
    for idx, ch in enumerate(FORCE_CHANNELS):
        try:
            m = await bot.get_chat_member(chat_id=ch, user_id=user_id)
            if m.status in ("left", "kicked"):
                missing.append((idx, ch))
        except TelegramBadRequest as e:
            # Bot not admin or channel not found — treat as missing to force user action
            print(f"[SUBSCRIBE] Cannot check {ch}: {e}")
            missing.append((idx, ch))
        except Exception as e:
            print(f"[SUBSCRIBE] Error {ch}: {e}")
            missing.append((idx, ch))
    return (len(missing) == 0), missing


# ==============================================================================
#  KEYBOARDS
# ==============================================================================
def kb_main(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="🚀 Launch Bot", callback_data="launch")],
        [InlineKeyboardButton(text="👥 Refer", callback_data="refer"),
         InlineKeyboardButton(text="👤 Profile", callback_data="profile")],
        [InlineKeyboardButton(text="🤖 My Bot", callback_data="mybot")],
    ]
    if is_admin(user_id):
        rows.append([InlineKeyboardButton(text="⚙️ Admin Panel", callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_join(missing: list) -> InlineKeyboardMarkup:
    rows = []
    for idx, ch in missing:
        rows.append([InlineKeyboardButton(
            text=f"📢 {_channel_name(idx, ch)}",
            url=_channel_link(idx, ch),
        )])
    rows.append([InlineKeyboardButton(text="✅ Verify Join", callback_data="verify")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_regions() -> InlineKeyboardMarkup:
    regions = ["BD", "IND", "ID", "VN", "TH", "PK", "TW", "RU", "SAC", "BR", "NA", "SG", "US"]
    rows, row = [], []
    for r in regions:
        row.append(InlineKeyboardButton(text=r, callback_data=f"region_{r}"))
        if len(row) == 4:
            rows.append(row); row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="❌ Cancel", callback_data="cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_admin() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Gift Credits", callback_data="admin_gift")],
        [InlineKeyboardButton(text="🚫 Ban / Unban User", callback_data="admin_ban")],
        [InlineKeyboardButton(text="📊 All Users Stats", callback_data="admin_users")],
        [InlineKeyboardButton(text="📈 Global Stats", callback_data="admin_global")],
        [InlineKeyboardButton(text="🔙 Back", callback_data="back_main")],
    ])


def kb_back_main() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Main Menu", callback_data="back_main")]
    ])


def kb_cancel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Cancel", callback_data="cancel")]
    ])


# ==============================================================================
#  MAIN MENU SENDER
# ==============================================================================
async def show_main_menu(bot: Bot, chat_id: int, user_id: int, username: str = ""):
    db = load_db()
    user = get_user(db, user_id)
    text = (
        f"👋 <b>Welcome to SAMI GLORY!</b>\n\n"
        f"👤 <b>User:</b> {user.get('first_name') or username or 'Friend'}\n"
        f"🆔 <b>Telegram ID:</b> <code>{user_id}</code>\n"
        f"💳 <b>Credits:</b> <b>{user['credits']}</b>\n"
        f"👥 <b>Referrals:</b> {len(user['referrals'])}\n"
        f"🤖 <b>Bots Launched:</b> {len(user['bots'])}\n\n"
        f"📌 Select an option below:"
    )
    try:
        await bot.send_message(chat_id, text, reply_markup=kb_main(user_id), parse_mode="HTML")
    except Exception as e:
        print(f"[MENU] send error: {e}")


# ==============================================================================
#  LAUNCH WORKER (background task)
# ==============================================================================
async def _launch_worker(bot: Bot, user_id: int, guild_id: str, region: str):
    """Launches 4 bots via sami.create_four_accounts and monitors completion."""
    try:
        accounts = await sami.create_four_accounts(
            region=region,
            clan_id=guild_id,
            count=BOTS_PER_LAUNCH,
            password_prefix="SAMI",
            owner_username=str(user_id),
        )

        if not accounts:
            # Refund
            db = load_db()
            user = get_user(db, user_id)
            user["credits"] += LAUNCH_COST
            save_db(db)
            await bot.send_message(
                user_id,
                f"❌ <b>Launch Failed</b>\n\n"
                f"{LAUNCH_COST} credits have been refunded to your account.\n"
                f"Please try again later.",
                parse_mode="HTML",
                reply_markup=kb_back_main(),
            )
            return

        # Find group_id
        teams = sami.load_all_team_files()
        matching = [t for t in teams if str(t.get("clan_id")) == str(guild_id)]
        gid = None
        if matching:
            latest = max(matching, key=lambda t: t.get("created_at", 0))
            gid = latest.get("group_id")

        # Record to user
        db = load_db()
        user = get_user(db, user_id)
        user["bots"].append({
            "guild_id": guild_id,
            "region": region,
            "group_id": gid,
            "launched_at": time.time(),
            "uids": [str(a.get("uid")) for a in accounts],
        })
        save_db(db)

        text = (
            f"✅ <b>Launch Successful!</b>\n\n"
            f"🏰 <b>Guild:</b> <code>{guild_id}</code>\n"
            f"🌍 <b>Region:</b> {region}\n"
            f"🤖 <b>Bots Live:</b> {len(accounts)}\n"
            f"🆔 <b>Group ID:</b> <code>{gid or 'default'}</code>\n\n"
            f"⏳ Bots are now joining the BR Rank squad and matchmaking.\n"
            f"Use <b>🤖 My Bot</b> to monitor status."
        )
        await bot.send_message(user_id, text, parse_mode="HTML", reply_markup=kb_back_main())

    except Exception as e:
        print(f"[LAUNCH] Error: {e}")
        # Refund
        try:
            db = load_db()
            user = get_user(db, user_id)
            user["credits"] += LAUNCH_COST
            save_db(db)
        except Exception:
            pass
        try:
            await bot.send_message(
                user_id,
                f"❌ <b>Launch Error</b>\n\n<code>{str(e)[:300]}</code>\n\n"
                f"Credits refunded.",
                parse_mode="HTML",
                reply_markup=kb_back_main(),
            )
        except Exception:
            pass


# ==============================================================================
#  BOT STATUS HELPERS
# ==============================================================================
def _bot_group_status(group_id: str) -> Optional[dict]:
    """Returns live status for a group."""
    teams = sami.load_all_team_files()
    team = next((t for t in teams if str(t.get("group_id")) == str(group_id)), None)
    if not team:
        return None

    accounts_status = []
    total_matches = 0
    alive = 0
    for acc in team.get("accounts", []):
        uid = str(acc.get("uid"))
        live = sami.bot_state.get_account(uid)
        if live:
            st = str(live.get("status", "OFFLINE")).upper()
            paused = bool(live.get("is_paused"))
            matches = int(live.get("matches", 0) or 0)
            total_matches += matches
            if st in ("ONLINE", "IN_MATCH", "SEARCHING", "IN_TEAM", "JOINING") and not paused:
                alive += 1
            accounts_status.append({
                "uid": uid,
                "nickname": live.get("nickname") or acc.get("nickname") or uid[-4:],
                "status": "PAUSED" if paused else st,
                "matches": matches,
                "exp": live.get("current_exp", 0),
            })
        else:
            accounts_status.append({
                "uid": uid,
                "nickname": acc.get("nickname") or uid[-4:],
                "status": "OFFLINE",
                "matches": 0,
                "exp": 0,
            })

    return {
        "group_id": group_id,
        "guild_id": team.get("clan_id"),
        "region": team.get("region"),
        "created_at": team.get("created_at"),
        "accounts": accounts_status,
        "total_matches": total_matches,
        "alive": alive,
        "total": len(accounts_status),
    }


# ==============================================================================
#  HANDLERS — /start, /help, /id, /cancel
# ==============================================================================
dp = Dispatcher()


@dp.message(CommandStart(deep_link=True))
async def start_with_ref(message: Message, command: CommandObject):
    await _handle_start(message, command.args or "")


@dp.message(CommandStart())
async def start_plain(message: Message):
    await _handle_start(message, "")


async def _handle_start(message: Message, payload: str):
    bot = message.bot
    user = message.from_user
    db = load_db()
    u = get_user(db, user.id)
    u["username"] = user.username or ""
    u["first_name"] = user.first_name or ""
    u["last_seen"] = time.time()

    # Referral processing
    if payload and payload.startswith("ref_"):
        try:
            referrer_id = int(payload[4:])
        except ValueError:
            referrer_id = 0
        if referrer_id and referrer_id != user.id and not u.get("referred_by"):
            ref_user = db["users"].get(str(referrer_id))
            if ref_user and not ref_user.get("banned"):
                u["referred_by"] = referrer_id
                ref_user["credits"] = int(ref_user.get("credits", 0)) + REFER_BONUS
                ref_user.setdefault("referrals", []).append(user.id)
                save_db(db)
                try:
                    await bot.send_message(
                        referrer_id,
                        f"🎉 <b>New Referral!</b>\n\n"
                        f"👤 <b>User:</b> {user.first_name or 'Someone'}\n"
                        f"💳 <b>+{REFER_BONUS} credit added!</b>\n"
                        f"💰 <b>Your Balance:</b> {ref_user['credits']}",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass

    save_db(db)

    # Banned check
    if u.get("banned"):
        await message.answer(
            f"🚫 <b>You are banned!</b>\n\n"
            f"Reason: <code>{u.get('banned_reason') or 'Violation of terms'}</code>\n\n"
            f"Contact admin if you believe this is an error.",
            parse_mode="HTML",
        )
        return

    # Force subscribe check
    ok, missing = await check_membership(bot, user.id)
    if not ok:
        text = (
            f"🔐 <b>Join Required Channels</b>\n\n"
            f"To use this bot, you must join <b>{len(missing)}</b> channel(s):\n\n"
            + "\n".join(f"• {_channel_name(i, c)}" for i, c in missing)
            + "\n\n"
            f"👇 Join all channels, then press <b>✅ Verify Join</b>."
        )
        await message.answer(text, reply_markup=kb_join(missing), parse_mode="HTML")
        return

    # All good
    await show_main_menu(bot, message.chat.id, user.id, user.username or "")


@dp.message(Command("cancel"))
async def cmd_cancel(message: Message):
    _user_states.pop(message.from_user.id, None)
    await message.answer("✅ Cancelled.", reply_markup=kb_back_main())


@dp.message(Command("id"))
async def cmd_id(message: Message):
    await message.answer(
        f"🆔 Your Telegram ID: <code>{message.from_user.id}</code>",
        parse_mode="HTML",
    )


@dp.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        "📖 <b>SAMI GLORY — Help</b>\n\n"
        "🚀 <b>Launch Bot</b> — Start a BR Rank squad (costs 5 credits)\n"
        "👥 <b>Refer</b> — Invite friends, earn 1 credit each\n"
        "👤 <b>Profile</b> — Your account info\n"
        "🤖 <b>My Bot</b> — Monitor your live bots\n"
        "⚙️ <b>Admin</b> — Admin panel (admins only)\n\n"
        "Need help? Contact the admin.",
        parse_mode="HTML",
        reply_markup=kb_back_main(),
    )


# ==============================================================================
#  CALLBACK HANDLERS
# ==============================================================================
@dp.callback_query(F.data == "verify")
async def cb_verify(cb: CallbackQuery):
    bot = cb.bot
    uid = cb.from_user.id

    db = load_db()
    u = get_user(db, uid)
    if u.get("banned"):
        await cb.answer("You are banned.", show_alert=True)
        return

    ok, missing = await check_membership(bot, uid)
    if not ok:
        await cb.answer(f"❌ Still missing {len(missing)} channel(s)!", show_alert=True)
        try:
            await cb.message.edit_text(
                f"❌ <b>Not Joined Yet</b>\n\n"
                f"Please join all {len(missing)} channels and try again:",
                reply_markup=kb_join(missing),
                parse_mode="HTML",
            )
        except Exception:
            pass
        return

    await cb.answer("✅ Verified!")
    try:
        await cb.message.delete()
    except Exception:
        pass
    await show_main_menu(bot, cb.message.chat.id, uid, cb.from_user.username or "")


@dp.callback_query(F.data == "back_main")
async def cb_back_main(cb: CallbackQuery):
    _user_states.pop(cb.from_user.id, None)
    await cb.answer()
    try:
        await cb.message.delete()
    except Exception:
        pass
    await show_main_menu(cb.bot, cb.message.chat.id, cb.from_user.id, cb.from_user.username or "")


@dp.callback_query(F.data == "cancel")
async def cb_cancel(cb: CallbackQuery):
    _user_states.pop(cb.from_user.id, None)
    await cb.answer("Cancelled")
    try:
        await cb.message.delete()
    except Exception:
        pass
    await show_main_menu(cb.bot, cb.message.chat.id, cb.from_user.id, cb.from_user.username or "")


@dp.callback_query(F.data == "profile")
async def cb_profile(cb: CallbackQuery):
    db = load_db()
    u = get_user(db, cb.from_user.id)
    ref_link = f"https://t.me/{(await cb.bot.me()).username}?start=ref_{cb.from_user.id}"
    text = (
        f"👤 <b>Your Profile</b>\n\n"
        f"🆔 <b>Telegram ID:</b> <code>{cb.from_user.id}</code>\n"
        f"👤 <b>Name:</b> {u.get('first_name') or 'N/A'}\n"
        f"📛 <b>Username:</b> @{u.get('username') or 'N/A'}\n"
        f"💳 <b>Credits:</b> {u['credits']}\n"
        f"👥 <b>Referrals:</b> {len(u['referrals'])}\n"
        f"🤖 <b>Bots Launched:</b> {len(u['bots'])}\n"
        f"📅 <b>Joined:</b> {datetime.fromtimestamp(u['joined_at']).strftime('%Y-%m-%d')}\n"
        f"🔗 <b>Your Referral Link:</b>\n<code>{ref_link}</code>"
    )
    await cb.answer()
    try:
        await cb.message.edit_text(text, reply_markup=kb_back_main(), parse_mode="HTML")
    except Exception:
        await cb.message.answer(text, reply_markup=kb_back_main(), parse_mode="HTML")


@dp.callback_query(F.data == "refer")
async def cb_refer(cb: CallbackQuery):
    me = await cb.bot.me()
    db = load_db()
    u = get_user(db, cb.from_user.id)
    ref_link = f"https://t.me/{me.username}?start=ref_{cb.from_user.id}"
    text = (
        f"👥 <b>Refer & Earn</b>\n\n"
        f"Invite friends and earn <b>{REFER_BONUS} credit</b> per referral!\n\n"
        f"🔗 <b>Your Link:</b>\n<code>{ref_link}</code>\n\n"
        f"📊 <b>Total Referrals:</b> {len(u['referrals'])}\n"
        f"💰 <b>Total Earned:</b> {len(u['referrals']) * REFER_BONUS} credits\n\n"
        f"<i>Share this link with friends. When they join via your link, "
        f"you'll get {REFER_BONUS} credit automatically!</i>"
    )
    await cb.answer()
    try:
        await cb.message.edit_text(text, reply_markup=kb_back_main(), parse_mode="HTML")
    except Exception:
        await cb.message.answer(text, reply_markup=kb_back_main(), parse_mode="HTML")


@dp.callback_query(F.data == "launch")
async def cb_launch(cb: CallbackQuery):
    db = load_db()
    u = get_user(db, cb.from_user.id)
    if u.get("banned"):
        await cb.answer("You are banned.", show_alert=True)
        return
    if u["credits"] < LAUNCH_COST:
        await cb.answer(
            f"❌ Insufficient credits!\nNeed: {LAUNCH_COST}\nHave: {u['credits']}\n\nUse Refer to earn credits.",
            show_alert=True,
        )
        return
    if sami.bot_state.creating:
        await cb.answer("⏳ System busy with another launch. Try again in 30s.", show_alert=True)
        return

    _user_states[cb.from_user.id] = {"state": "waiting_guild_id"}
    await cb.answer()
    try:
        await cb.message.edit_text(
            f"🚀 <b>Launch New Bot</b>\n\n"
            f"💰 <b>Cost:</b> {LAUNCH_COST} credits\n"
            f"🤖 <b>Bots:</b> {BOTS_PER_LAUNCH} per launch\n"
            f"💳 <b>Your Balance:</b> {u['credits']}\n\n"
            f"📝 <b>Send the Guild/Clan ID:</b>\n"
            f"<i>Example: 3101807266</i>",
            reply_markup=kb_cancel(),
            parse_mode="HTML",
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("region_"))
async def cb_region(cb: CallbackQuery):
    uid = cb.from_user.id
    st = _user_states.get(uid)
    if not st or st["state"] != "waiting_region":
        await cb.answer("Session expired. Start again.", show_alert=True)
        return
    region = cb.data.replace("region_", "")
    guild_id = st["data"]["guild_id"]

    # Re-check credits
    db = load_db()
    u = get_user(db, uid)
    if u["credits"] < LAUNCH_COST:
        _user_states.pop(uid, None)
        await cb.answer("❌ Insufficient credits!", show_alert=True)
        return
    if sami.bot_state.creating:
        _user_states.pop(uid, None)
        await cb.answer("⏳ Busy. Try again.", show_alert=True)
        return

    # Deduct credits
    u["credits"] -= LAUNCH_COST
    save_db(db)
    _user_states.pop(uid, None)

    await cb.answer("🚀 Launching...")
    try:
        await cb.message.edit_text(
            f"⏳ <b>Launching {BOTS_PER_LAUNCH} bots...</b>\n\n"
            f"🏰 Guild: <code>{guild_id}</code>\n"
            f"🌍 Region: <b>{region}</b>\n\n"
            f"<i>This may take 30–60 seconds. You'll be notified when ready.</i>",
            parse_mode="HTML",
        )
    except Exception:
        pass

    # Launch in background
    asyncio.create_task(_launch_worker(cb.bot, uid, guild_id, region))


@dp.callback_query(F.data == "mybot")
async def cb_mybot(cb: CallbackQuery):
    db = load_db()
    u = get_user(db, cb.from_user.id)

    if not u["bots"]:
        await cb.answer()
        try:
            await cb.message.edit_text(
                "🤖 <b>My Bots</b>\n\n"
                "You haven't launched any bots yet.\n\n"
                "Use <b>🚀 Launch Bot</b> to start!",
                reply_markup=kb_back_main(),
                parse_mode="HTML",
            )
        except Exception:
            pass
        return

    # Show latest 5 bots
    lines = ["🤖 <b>My Bots</b>\n"]
    total_matches = 0
    total_alive = 0
    for i, b in enumerate(u["bots"][-5:][::-1], 1):
        st = _bot_group_status(b.get("group_id"))
        if st:
            alive = st["alive"]
            total = st["total"]
            matches = st["total_matches"]
            total_matches += matches
            total_alive += alive
            status_emoji = "🟢" if alive > 0 else "🔴"
            lines.append(
                f"\n<b>#{i} · Guild:</b> <code>{b.get('guild_id')}</code>\n"
                f"   🌍 {b.get('region')} | {status_emoji} {alive}/{total} alive\n"
                f"   🎮 Matches: {matches}\n"
                f"   🆔 <code>{b.get('group_id') or 'N/A'}</code>"
            )
        else:
            lines.append(
                f"\n<b>#{i} · Guild:</b> <code>{b.get('guild_id')}</code>\n"
                f"   🌍 {b.get('region')} | ⚫ No team file"
            )

    lines.append(f"\n\n📊 <b>Summary:</b>")
    lines.append(f"• Total Launches: {len(u['bots'])}")
    lines.append(f"• Alive Bots: {total_alive}")
    lines.append(f"• Total Matches: {total_matches}")

    await cb.answer()
    try:
        await cb.message.edit_text("\n".join(lines), reply_markup=kb_back_main(), parse_mode="HTML")
    except Exception:
        await cb.message.answer("\n".join(lines), reply_markup=kb_back_main(), parse_mode="HTML")


# ==============================================================================
#  ADMIN PANEL
# ==============================================================================
@dp.callback_query(F.data == "admin")
async def cb_admin(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        await cb.answer("⛔ Admins only", show_alert=True)
        return
    await cb.answer()
    try:
        await cb.message.edit_text(
            "⚙️ <b>Admin Panel</b>\n\n"
            "Choose an action:",
            reply_markup=kb_admin(),
            parse_mode="HTML",
        )
    except Exception:
        pass


@dp.callback_query(F.data == "admin_gift")
async def cb_admin_gift(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        await cb.answer("⛔", show_alert=True)
        return
    _user_states[cb.from_user.id] = {"state": "admin_gift_id"}
    await cb.answer()
    try:
        await cb.message.edit_text(
            "🎁 <b>Gift Credits</b>\n\n"
            "Send the target <b>Telegram User ID</b>:\n"
            "<i>Example: 123456789</i>",
            reply_markup=kb_cancel(),
            parse_mode="HTML",
        )
    except Exception:
        pass


@dp.callback_query(F.data == "admin_ban")
async def cb_admin_ban(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        await cb.answer("⛔", show_alert=True)
        return
    _user_states[cb.from_user.id] = {"state": "admin_ban_id"}
    await cb.answer()
    try:
        await cb.message.edit_text(
            "🚫 <b>Ban / Unban User</b>\n\n"
            "Send the target <b>Telegram User ID</b>:",
            reply_markup=kb_cancel(),
            parse_mode="HTML",
        )
    except Exception:
        pass


@dp.callback_query(F.data == "admin_users")
async def cb_admin_users(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        await cb.answer("⛔", show_alert=True)
        return
    db = load_db()
    users = db.get("users", {})
    lines = [f"📊 <b>All Users</b> ({len(users)} total)\n"]
    sorted_users = sorted(users.values(), key=lambda x: x.get("joined_at", 0), reverse=True)
    for i, u in enumerate(sorted_users[:20], 1):
        ban_icon = "🚫" if u.get("banned") else "✅"
        lines.append(
            f"\n{i}. {ban_icon} <code>{u.get('id')}</code> — {u.get('first_name') or 'N/A'}\n"
            f"   💳 {u.get('credits', 0)} cr | 👥 {len(u.get('referrals', []))} refs | 🤖 {len(u.get('bots', []))} bots"
        )
    if len(users) > 20:
        lines.append(f"\n... and {len(users) - 20} more users")
    await cb.answer()
    try:
        await cb.message.edit_text("\n".join(lines), reply_markup=kb_admin(), parse_mode="HTML")
    except Exception:
        await cb.message.answer("\n".join(lines), reply_markup=kb_admin(), parse_mode="HTML")


@dp.callback_query(F.data == "admin_global")
async def cb_admin_global(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        await cb.answer("⛔", show_alert=True)
        return
    db = load_db()
    users = db.get("users", {})
    total_users = len(users)
    banned = sum(1 for u in users.values() if u.get("banned"))
    total_bots_launched = sum(len(u.get("bots", [])) for u in users.values())
    total_referrals = sum(len(u.get("referrals", [])) for u in users.values())
    total_credits = sum(int(u.get("credits", 0)) for u in users.values())

    # Live from sami
    live_accounts = len(sami.bot_state.accounts)
    live_matches = sami.bot_state.total_matches
    teams = sami.load_all_team_files()

    text = (
        f"📈 <b>Global Stats</b>\n\n"
        f"👥 <b>Total Users:</b> {total_users}\n"
        f"🚫 <b>Banned:</b> {banned}\n"
        f"✅ <b>Active:</b> {total_users - banned}\n\n"
        f"🤖 <b>Total Launches:</b> {total_bots_launched}\n"
        f"👥 <b>Total Referrals:</b> {total_referrals}\n"
        f"💳 <b>Total Credits (held):</b> {total_credits}\n\n"
        f"<b>Live Status:</b>\n"
        f"• Accounts in memory: {live_accounts}\n"
        f"• Teams saved: {len(teams)}\n"
        f"• Total matches played: {live_matches}\n"
        f"• Creating now: {'✅' if sami.bot_state.creating else '❌'}"
    )
    await cb.answer()
    try:
        await cb.message.edit_text(text, reply_markup=kb_admin(), parse_mode="HTML")
    except Exception:
        await cb.message.answer(text, reply_markup=kb_admin(), parse_mode="HTML")


# ==============================================================================
#  TEXT INPUT HANDLER (state machine)
# ==============================================================================
@dp.message(F.text)
async def handle_text(message: Message):
    uid = message.from_user.id
    st = _user_states.get(uid)
    if not st:
        # not in a state — show main menu again
        ok, missing = await check_membership(message.bot, uid)
        if not ok:
            await message.answer("🔐 Please join channels first:", reply_markup=kb_join(missing))
            return
        await show_main_menu(message.bot, message.chat.id, uid, message.from_user.username or "")
        return

    state = st.get("state")

    # ---- Launch flow: guild ID ----
    if state == "waiting_guild_id":
        text = message.text.strip()
        # Extract digits
        digits = "".join(ch for ch in text if ch.isdigit())
        if not digits or len(digits) < 4:
            await message.answer(
                "❌ Invalid Guild ID.\nPlease send a numeric Guild/Clan ID (e.g. 3101807266):",
                reply_markup=kb_cancel(),
            )
            return

        st["state"] = "waiting_region"
        st["data"] = {"guild_id": digits}
        await message.answer(
            f"✅ Guild ID: <code>{digits}</code>\n\n"
            f"🌍 <b>Now select the Region:</b>",
            reply_markup=kb_regions(),
            parse_mode="HTML",
        )
        return

    # ---- Admin: gift ID ----
    if state == "admin_gift_id":
        if not is_admin(uid):
            _user_states.pop(uid, None); return
        text = message.text.strip()
        if not text.isdigit():
            await message.answer("❌ Send a numeric User ID:", reply_markup=kb_cancel())
            return
        target_id = int(text)
        db = load_db()
        if str(target_id) not in db["users"]:
            await message.answer("❌ User not found in database.", reply_markup=kb_cancel())
            _user_states.pop(uid, None)
            return
        st["state"] = "admin_gift_amount"
        st["data"] = {"target_id": target_id}
        await message.answer(
            f"🎁 Target: <code>{target_id}</code>\n\n"
            f"How many credits to gift?",
            reply_markup=kb_cancel(),
            parse_mode="HTML",
        )
        return

    if state == "admin_gift_amount":
        if not is_admin(uid):
            _user_states.pop(uid, None); return
        text = message.text.strip()
        try:
            amount = int(text)
            if amount <= 0 or amount > 100000:
                raise ValueError
        except ValueError:
            await message.answer("❌ Send a valid number (1–100000):", reply_markup=kb_cancel())
            return
        target_id = st["data"]["target_id"]
        db = load_db()
        target = db["users"].get(str(target_id))
        if not target:
            await message.answer("❌ User gone.")
            _user_states.pop(uid, None); return
        target["credits"] = int(target.get("credits", 0)) + amount
        save_db(db)
        _user_states.pop(uid, None)
        await message.answer(
            f"✅ <b>Gifted!</b>\n\n"
            f"👤 User: <code>{target_id}</code>\n"
            f"🎁 Amount: +{amount} credits\n"
            f"💰 New Balance: {target['credits']}",
            parse_mode="HTML",
            reply_markup=kb_back_main(),
        )
        # Notify the recipient
        try:
            await message.bot.send_message(
                target_id,
                f"🎁 <b>Credits Received!</b>\n\n"
                f"Admin gifted you <b>{amount} credits</b>.\n"
                f"💰 New Balance: <b>{target['credits']}</b>",
                parse_mode="HTML",
            )
        except Exception:
            pass
        return

    if state == "admin_ban_id":
        if not is_admin(uid):
            _user_states.pop(uid, None); return
        text = message.text.strip()
        if not text.isdigit():
            await message.answer("❌ Send a numeric User ID:", reply_markup=kb_cancel())
            return
        target_id = int(text)
        db = load_db()
        target = db["users"].get(str(target_id))
        if not target:
            await message.answer("❌ User not found.", reply_markup=kb_cancel())
            _user_states.pop(uid, None); return
        target["banned"] = not target.get("banned", False)
        if target["banned"]:
            target["banned_reason"] = "Banned by admin"
        save_db(db)
        _user_states.pop(uid, None)
        action = "banned" if target["banned"] else "unbanned"
        await message.answer(
            f"✅ User <code>{target_id}</code> has been <b>{action}</b>.",
            parse_mode="HTML",
            reply_markup=kb_back_main(),
        )
        # Notify
        try:
            if target["banned"]:
                await message.bot.send_message(
                    target_id,
                    "🚫 <b>You have been banned by admin.</b>",
                    parse_mode="HTML",
                )
            else:
                await message.bot.send_message(
                    target_id,
                    "✅ <b>You have been unbanned!</b>",
                    parse_mode="HTML",
                )
        except Exception:
            pass
        return

    # Unknown state
    _user_states.pop(uid, None)
    await message.answer("⚠️ Session reset. Use /start to begin again.")


# ==============================================================================
#  AUTO-RESTART BOTS (after Render restart)
# ==============================================================================
async def auto_restart_bots():
    """After a restart, re-launch workers for teams saved on disk."""
    try:
        teams = sami.load_all_team_files()
        print(f"[AUTO-RESTART] Found {len(teams)} teams on disk")
        for t in teams:
            region = t.get("region") or DEFAULT_REGION
            clan = t.get("clan_id")
            gid = t.get("group_id") or "default"
            for acc in t.get("accounts", []):
                uid = str(acc.get("uid"))
                if not uid or not acc.get("password"):
                    continue
                if uid in sami.bot_state.account_workers:
                    continue
                try:
                    task = asyncio.create_task(sami.account_loop_guest(
                        uid, acc["password"],
                        region_override=region,
                        clan_override=clan,
                        group_id=gid,
                    ))
                    sami.bot_state.account_workers[uid] = task
                    print(f"[AUTO-RESTART] Launched {uid}")
                    await asyncio.sleep(0.2)
                except Exception as e:
                    print(f"[AUTO-RESTART] Error {uid}: {e}")
    except Exception as e:
        print(f"[AUTO-RESTART] fatal: {e}")


# ==============================================================================
#  WEB SERVER (aiohttp) — rebuild routes from app.py
# ==============================================================================
def build_web_app() -> web.Application:
    webapp = web.Application(client_max_size=1024 * 1024 * 100)
    r = webapp.router

    # Pages
    r.add_get("/", sami.serve_index)
    r.add_get("/index", sami.serve_index)
    r.add_get("/login", sami.serve_login)
    r.add_get("/dashboard", sami.serve_dashboard)
    r.add_get("/admin", sami.serve_admin)

    # API
    r.add_get("/api/ping", sami.api_ping)
    r.add_get("/api/stats", sami.api_stats)
    r.add_get("/api/state", sami.api_state)
    r.add_get("/api/progress", sami.api_progress)
    r.add_get("/api/logs/clear", sami.api_logs_clear)

    r.add_post("/api/team/create", sami.api_create_team)
    r.add_post("/api/account/add", sami.api_account_add)
    r.add_post("/api/account/delete", sami.api_account_delete)
    r.add_post("/api/account/refresh", sami.api_account_refresh)
    r.add_post("/api/account/pause", sami.api_account_pause)
    r.add_post("/api/account/pause-all", sami.api_account_pause_all)
    r.add_post("/api/account/restart", sami.api_account_restart)

    r.add_post("/api/register", sami.api_register)
    r.add_post("/api/login", sami.api_login)
    r.add_post("/api/logout", sami.api_logout)
    r.add_get("/api/me", sami.api_me)
    r.add_post("/api/redeem", sami.api_redeem)
    r.add_post("/api/start-guild", sami.api_start_guild)
    r.add_get("/api/teams", sami.api_teams)

    # Static assets
    try:
        if os.path.isdir(sami.ASSETS_DIR):
            r.add_static("/assets/", sami.ASSETS_DIR)
        if os.path.isdir(sami.TEMPLATES_DIR):
            r.add_static("/templates/", sami.TEMPLATES_DIR)
    except Exception as e:
        print(f"[WEB] static route error: {e}")

    return webapp


async def start_web_server():
    webapp = build_web_app()
    runner = web.AppRunner(webapp)
    await runner.setup()
    site = web.TCPSite(runner, sami.WEB_HOST, sami.WEB_PORT)
    await site.start()
    print(f"[WEB] Listening on http://{sami.WEB_HOST}:{sami.WEB_PORT}")


# ==============================================================================
#  MAIN
# ==============================================================================
async def main():
    if not TG_TOKEN:
        print("❌ TELEGRAM_BOT_TOKEN is not set!")
        return

    print("=" * 60)
    print("  SAMI GLORY — Telegram Bot")
    print("=" * 60)
    print(f"  Admin IDs:      {ADMIN_IDS or 'NONE'}")
    print(f"  Force Channels: {len(FORCE_CHANNELS)}")
    print(f"  Launch Cost:    {LAUNCH_COST} credits")
    print(f"  Refer Bonus:    {REFER_BONUS} credit")
    print(f"  Default Region: {DEFAULT_REGION}")
    print("=" * 60)

    # Start web server first
    try:
        await start_web_server()
    except Exception as e:
        print(f"[WEB] Failed to start: {e}")

    # Auto-restart saved bots
    asyncio.create_task(auto_restart_bots())

    # Start Telegram bot
    bot = Bot(token=TG_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    me = await bot.me()
    print(f"[TG] Logged in as @{me.username}")

    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[SHUTDOWN] Bye!")
    except Exception as e:
        print(f"[FATAL] {e}")
        import traceback
        traceback.print_exc()