"""إكمال مهام: تفعيل ارشقلي، الانضمام بالقنوات، إضافة قناتي، شحن النقاط بالنجوم.

المكافآت أجزاء من السنت (0.004$)، لذلك تُجمَّع في عدّاد خفي بالألف من الدولار
(task_milli) ويُنقل منه إلى الرصيد كل سنت كامل دون أي فقد.
"""

import html
import math
import re

from telegram import LabeledPrice

from telegram_bot.core import *
from telegram_bot.store import (
    _fetch_partner_status_sync, _is_new_in_partner, _partner_conditions_missing,
    build_partner_link, normalize_partner_api_url, get_task_link_key,
)

# ─── الأسعار (بالألف من الدولار: 10 = 0.01$) ───
TASK_ACTIVATE_MILLI = 10        # مهمة التفعيل: 0.01$
TASK_JOIN_MILLI = 4             # كل قناة ينضم لها العضو: 0.004$
TASK_MEMBER_PRICE_MILLI = 5     # سعر كل عضو لصاحب القناة: 0.005$
TASK_MIN_MEMBERS = 50
TASK_MAX_MEMBERS = 100000
TASK_STAR_CENTS = 1             # كل نجمة = 0.01$
TASK_STARS_MAX = 10000          # حد فاتورة تيليجرام الواحدة

FORCED_MIN_MEMBERS = 50         # الاشتراك الإجباري: أقل عدد
FORCED_MAX_MEMBERS = 1200       # الاشتراك الإجباري: أكبر عدد
FORCED_MISSING_CAP = 20000      # سقف سجل من ظهرت لهم القناة قبل الانضمام

TASKS_DB = DATA_DIR / "task_channels.json"
TOPUP_POLL_SECONDS = 15
TOPUP_POLL_ROUNDS = 20


def _is_forced(obj) -> bool:
    return isinstance(obj, dict) and obj.get("kind") == "forced"


def _limits(obj) -> tuple:
    return (FORCED_MIN_MEMBERS, FORCED_MAX_MEMBERS) if _is_forced(obj) else (TASK_MIN_MEMBERS, TASK_MAX_MEMBERS)


def _usd(milli: int) -> str:
    return f"${milli / 1000:.3f}".rstrip("0").rstrip(".") if milli % 10 else f"${milli / 1000:.2f}"


def _cost_cents(members: int) -> int:
    """تكلفة الحملة بالسنت (تُقرَّب لأعلى سنت): العدد × 0.005$."""
    return int(math.ceil(members * TASK_MEMBER_PRICE_MILLI / 10))


# ==================== التخزين ====================
def _load_tasks() -> dict:
    data = load_json(TASKS_DB)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("next_id", 1)
    data.setdefault("channels", {})
    return data


def _save_tasks(data: dict):
    save_json(TASKS_DB, data)


def _apply_credit(user_data: dict, cents: int, note: str):
    if cents <= 0:
        return
    amount = cents / 100
    user_data["balance"] = clamp_money(float(user_data.get("balance", 0.0) or 0.0) + amount)
    user_data["total_credited_balance"] = clamp_money(
        float(user_data.get("total_credited_balance", 0.0) or 0.0) + amount)
    add_transaction(user_data, "credit", amount, note)


def credit_task_milli(user_id: int, milli: int, note: str) -> int:
    """يضيف مكافأة بالألف من الدولار ويعيد عدد السنتات التي دخلت الرصيد فعلاً."""
    user_data = get_user(user_id)
    total = int(user_data.get("task_milli", 0) or 0) + int(milli)
    cents, remainder = divmod(total, 10)
    user_data["task_milli"] = remainder
    _apply_credit(user_data, cents, note)
    save_user(user_id, user_data)
    return cents


def credit_task_cents(user_id: int, cents: int, note: str):
    user_data = get_user(user_id)
    _apply_credit(user_data, int(cents), note)
    save_user(user_id, user_data)


# ==================== واجهة ====================
async def _show(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, buttons: list):
    markup = kb_vertical(buttons)
    if update.callback_query:
        try:
            await update.callback_query.edit_message_text(
                text, parse_mode=ParseMode.HTML, reply_markup=markup,
                disable_web_page_preview=True)
            return
        except Exception:
            pass
    await context.bot.send_message(
        update.effective_chat.id, text, parse_mode=ParseMode.HTML,
        reply_markup=markup, disable_web_page_preview=True)


def _back_tasks():
    return ("🔙 إكمال مهام", "tasks_menu")


async def _alert(update: Update, text: str):
    try:
        await update.callback_query.answer(text, show_alert=True)
    except Exception:
        pass


def _balance_text(uid: int) -> str:
    return f"${spendable_balance_cents(get_user(uid)) / 100:.2f}"


async def tasks_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    context.user_data.pop("task_flow", None)
    context.user_data.pop("task_skip", None)
    text = (
        "✅ <b>إكمال مهام</b>\n\n"
        "اربح رصيداً بإكمال المهام، أو روّج لقناتك بالأعضاء.\n"
        f"💰 رصيدك: <b>{_balance_text(uid)}</b>"
    )
    await _show(update, context, text, [
        (f"🚀 مهمة تفعيل ارشقلي (+{_usd(TASK_ACTIVATE_MILLI)})", "tasks_activate"),
        (f"📢 الانضمام بالقنوات (+{_usd(TASK_JOIN_MILLI)} لكل قناة)", "tasks_join"),
        ("➕ إضافة قناتي", "tasks_addch"),
        ("🔒 الاشتراك الإجباري", "tasks_forced"),
        ("📊 قنواتي", "tasks_mych"),
        ("💳 شحن نقاط", "tasks_topup"),
        ("🔙 القائمة الرئيسية", "main_menu"),
    ])


# ==================== مهمة تفعيل ارشقلي ====================
async def tasks_activate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    user_data = get_user(uid)
    act = user_data.get("task_activate")
    if not isinstance(act, dict):
        act = {}
    if act.get("status") == "paid":
        await _show(update, context, "✅ أنجزت هذه المهمة من قبل وحصلت على مكافأتها.",
                    [_back_tasks()])
        return
    if act.get("status") == "invalid":
        await _show(update, context,
                    "⚠️ هذه المهمة للأعضاء الجدد في ارشقلي فقط، ولا تنطبق على حسابك لأنك مسجّل فيه من قبل.",
                    [_back_tasks()])
        return
    link = build_partner_link(load_config(), uid)
    if not link:
        await _show(update, context, "⚠️ المهمة غير متاحة حالياً.", [_back_tasks()])
        return
    if act.get("status") != "pending":
        act = {"status": "pending", "started_at": datetime.now(timezone.utc).isoformat()}
        user_data["task_activate"] = act
        save_user(uid, user_data)
    text = (
        f"🚀 <b>مهمة تفعيل ارشقلي</b>\n\n"
        f"المكافأة: <b>{_usd(TASK_ACTIVATE_MILLI)}</b>\n\n"
        "1) افتح ارشقلي من الزر أدناه واضغط Start\n"
        "2) أكمل الاشتراك الإجباري والتحقق هناك\n"
        "3) عد واضغط «تحققت»\n\n"
        "⚠️ للأعضاء الجدد فقط: من سبق أن فتح ارشقلي لا تُحتسب له المهمة."
    )
    await _show(update, context, text, [
        InlineKeyboardButton("🚀 فتح ارشقلي", url=link),
        ("✅ تحققت", "tasks_activate_verify"),
        _back_tasks(),
    ])


async def tasks_activate_verify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    user_data = get_user(uid)
    act = user_data.get("task_activate")
    if not isinstance(act, dict) or act.get("status") != "pending":
        await _alert(update, "ابدأ المهمة أولاً من زر «مهمة تفعيل».")
        return
    try:
        await update.callback_query.answer("⏳ جاري التحقق...")
    except Exception:
        pass
    status = await asyncio.to_thread(_fetch_partner_status_sync, uid)
    if status is None:
        await _alert(update, "⚠️ تعذر الاتصال بارشقلي الآن، حاول بعد قليل.")
        return
    if not status.get("started"):
        await _alert(update, "لم نجد تفعيلاً بعد. افتح ارشقلي من الزر واضغط Start ثم عد.")
        return
    if not _is_new_in_partner(status, act):
        fresh = get_user(uid)
        if isinstance(fresh.get("task_activate"), dict) and fresh["task_activate"].get("status") == "pending":
            fresh["task_activate"]["status"] = "invalid"
            save_user(uid, fresh)
        await _show(update, context,
                    "⚠️ كنت مسجلاً في ارشقلي من قبل، لذلك لا تُحتسب هذه المهمة.", [_back_tasks()])
        return
    missing = _partner_conditions_missing(status)
    if missing:
        await _alert(update, "⚠️ " + missing)
        return
    # الدفع مرة واحدة: نحفظ الحالة «مدفوع» قبل أي انتظار آخر.
    fresh = get_user(uid)
    cur = fresh.get("task_activate")
    if not isinstance(cur, dict) or cur.get("status") != "pending":
        return
    cur.update({"status": "paid", "paid_at": datetime.now(timezone.utc).isoformat()})
    fresh["task_activate"] = cur
    save_user(uid, fresh)
    credit_task_milli(uid, TASK_ACTIVATE_MILLI, "Task: activate Arshqli bot")
    await _show(update, context, f"🎉 تم التحقق! أُضيفت لك مكافأة <b>{_usd(TASK_ACTIVATE_MILLI)}</b>.",
                [_back_tasks()])


# ==================== الانضمام بالقنوات ====================
def _available_channels(uid: int, skip=()) -> list:
    out = []
    for ch in _load_tasks()["channels"].values():
        if _is_forced(ch):
            continue
        if ch.get("status") != "active" or int(ch.get("joined", 0)) >= int(ch.get("target", 0)):
            continue
        if int(ch.get("owner", 0)) == uid or uid in (ch.get("joined_users") or []):
            continue
        if ch.get("id") in skip:
            continue
        out.append(ch)
    out.sort(key=lambda c: int(c["id"]))
    return out


async def tasks_join(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    skip = context.user_data.get("task_skip") or []
    channels = _available_channels(uid, skip)
    if not channels and skip:
        context.user_data["task_skip"] = []
        channels = _available_channels(uid)
    if not channels:
        await _show(update, context, "📭 لا توجد قنوات متاحة للانضمام الآن. عد لاحقاً.", [_back_tasks()])
        return
    ch = channels[0]
    title = html.escape(str(ch.get("title") or ch.get("username")))
    text = (
        f"📢 <b>{title}</b>\n\n"
        f"انضم للقناة ثم اضغط «تحققت» لتحصل على <b>{_usd(TASK_JOIN_MILLI)}</b>."
    )
    await _show(update, context, text, [
        InlineKeyboardButton("📢 فتح القناة", url=f"https://t.me/{ch['username']}"),
        ("✅ تحققت", f"tasks_join_ok:{ch['id']}"),
        ("⏭ التالي", f"tasks_join_next:{ch['id']}"),
        _back_tasks(),
    ])


async def tasks_join_next(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        cid = int(update.callback_query.data.split(":", 1)[1])
    except (ValueError, IndexError):
        cid = -1
    skip = context.user_data.setdefault("task_skip", [])
    if cid not in skip:
        skip.append(cid)
    await tasks_join(update, context)


async def tasks_join_ok(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    try:
        cid = int(update.callback_query.data.split(":", 1)[1])
    except (ValueError, IndexError):
        return
    ch = _load_tasks()["channels"].get(str(cid))
    if not ch or ch.get("status") != "active" or int(ch.get("joined", 0)) >= int(ch.get("target", 0)):
        await _alert(update, "هذه القناة لم تعد متاحة.")
        await tasks_join(update, context)
        return
    if uid in (ch.get("joined_users") or []):
        await _alert(update, "حصلت على مكافأة هذه القناة من قبل.")
        return
    try:
        member = await context.bot.get_chat_member(ch["chat_id"], uid)
    except Exception:
        await _alert(update, "⚠️ تعذر التحقق الآن، حاول بعد قليل.")
        return
    is_in = member.status in ("member", "administrator", "creator") or (
        member.status == "restricted" and bool(getattr(member, "is_member", False)))
    if not is_in:
        await _alert(update, "لم نجدك منضماً للقناة. انضم أولاً ثم اضغط «تحققت».")
        return
    # كل ما يلي بلا انتظار حتى لا تتكرر المكافأة.
    data = _load_tasks()
    ch = data["channels"].get(str(cid))
    if (not ch or ch.get("status") != "active" or uid in (ch.get("joined_users") or [])
            or int(ch.get("joined", 0)) >= int(ch.get("target", 0))):
        await _alert(update, "هذه القناة لم تعد متاحة.")
        return
    ch.setdefault("joined_users", []).append(uid)
    data.setdefault("claims", {})[f"{cid}:{uid}"] = {
        "at": datetime.now(timezone.utc).isoformat(), "milli": TASK_JOIN_MILLI}
    ch["joined"] = int(ch.get("joined", 0)) + 1
    finished = ch["joined"] >= int(ch["target"])
    if finished:
        ch["status"] = "completed"
        ch["completed_at"] = datetime.now(timezone.utc).isoformat()
    _save_tasks(data)
    credit_task_milli(uid, TASK_JOIN_MILLI, f"Task: joined channel @{ch['username']}")
    try:
        await update.callback_query.answer(f"✅ +{_usd(TASK_JOIN_MILLI)}")
    except Exception:
        pass
    if finished:
        try:
            await context.bot.send_message(
                int(ch["owner"]),
                f"🎉 اكتملت حملة قناتك @{ch['username']} ({ch['target']} عضو).")
        except Exception:
            pass
    await tasks_join(update, context)


# ==================== إضافة قناتي ====================
def _parse_channel_ref(text: str) -> Optional[str]:
    t = (text or "").strip()
    m = re.match(r"^(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z][A-Za-z0-9_]{3,})/?(?:\?.*)?$", t)
    name = m.group(1) if m else None
    if not name and re.match(r"^@?[A-Za-z][A-Za-z0-9_]{3,}$", t):
        name = t.lstrip("@")
    if not name or name.lower() in {"joinchat", "addstickers", "c"}:
        return None
    return "@" + name


async def tasks_addch(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    restriction = get_any_restriction_message(get_user(uid))
    if restriction:
        await _show(update, context, restriction, [_back_tasks()])
        return
    context.user_data["task_flow"] = {"stage": "awaiting_channel"}
    bot_name = getattr(context.bot, "username", "") or ""
    text = (
        "➕ <b>إضافة قناتي</b>\n\n"
        f"1) أضف البوت {('@' + bot_name) if bot_name else ''} <b>مشرفاً</b> في قناتك (قناة عامة).\n"
        "2) أرسل هنا رابط القناة أو @اسم_القناة.\n\n"
        f"💵 كل عضو = <b>{_usd(TASK_MEMBER_PRICE_MILLI)}</b> · أقل عدد <b>{TASK_MIN_MEMBERS}</b> عضو.\n"
        "⚠️ إن أزلت البوت من الإشراف تُلغى الحملة."
    )
    await _show(update, context, text, [_back_tasks()])


def _forced_slots_left() -> int:
    """كم قناة اشتراك إجباري مدفوعة يمكن إضافتها الآن دون تجاوز حد القنوات الإجبارية."""
    active = sum(1 for c in _load_tasks()["channels"].values()
                 if _is_forced(c) and c.get("status") == "active")
    return MAX_FORCED_CHANNELS - len(get_forced_channels()) - active


async def tasks_forced(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    restriction = get_any_restriction_message(get_user(uid))
    if restriction:
        await _show(update, context, restriction, [_back_tasks()])
        return
    if _forced_slots_left() <= 0:
        await _show(update, context,
                    "⚠️ لا توجد أماكن شاغرة للاشتراك الإجباري حالياً. حاول لاحقاً.", [_back_tasks()])
        return
    context.user_data["task_flow"] = {"stage": "awaiting_channel", "kind": "forced"}
    bot_name = getattr(context.bot, "username", "") or ""
    text = (
        "🔒 <b>الاشتراك الإجباري</b>\n\n"
        "تصبح قناتك شرطاً للدخول: كل عضو جديد في البوت يجب أن ينضم إليها قبل استخدامه.\n"
        "تنتهي الحملة تلقائياً عند اكتمال العدد المطلوب.\n\n"
        f"1) أضف البوت {('@' + bot_name) if bot_name else ''} <b>مشرفاً</b> في قناتك (قناة عامة).\n"
        "2) أرسل هنا رابط القناة أو @اسم_القناة.\n\n"
        f"💵 كل عضو = <b>{_usd(TASK_MEMBER_PRICE_MILLI)}</b> (العضوان = نجمة واحدة = سنت).\n"
        f"👥 من <b>{FORCED_MIN_MEMBERS}</b> إلى <b>{FORCED_MAX_MEMBERS:,}</b> عضو.\n"
        "⚠️ إن أزلت البوت من الإشراف تُلغى الحملة."
    )
    await _show(update, context, text, [_back_tasks()])


async def _restart_flow(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if _is_forced(context.user_data.get("task_flow")):
        await tasks_forced(update, context)
    else:
        await tasks_addch(update, context)


async def _show_count_screen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    flow = context.user_data.get("task_flow") or {}
    flow["stage"] = "choose_count"
    context.user_data["task_flow"] = flow
    uid = update.effective_user.id
    lo, hi = _limits(flow)
    sizes = (50, 100, 200, 500, 1200) if _is_forced(flow) else (50, 100, 200, 500, 1000)
    buttons = [(f"👥 {n} عضو — ${_cost_cents(n) / 100:.2f}", f"tasks_addch_count:{n}")
               for n in sizes]
    buttons.append(("🔢 عدد آخر", "tasks_addch_custom"))
    buttons.append(_back_tasks())
    text = (
        f"✅ القناة: <b>{html.escape(str(flow.get('title') or flow.get('username')))}</b>\n\n"
        f"اختر عدد الأعضاء المطلوب (كل عضو {_usd(TASK_MEMBER_PRICE_MILLI)}، من {lo} إلى {hi:,}).\n"
        f"💰 رصيدك: <b>{_balance_text(uid)}</b>"
    )
    await _show(update, context, text, buttons)


async def _show_confirm_screen(update: Update, context: ContextTypes.DEFAULT_TYPE, count: int):
    flow = context.user_data.get("task_flow") or {}
    flow["stage"] = "confirm"
    flow["count"] = int(count)
    context.user_data["task_flow"] = flow
    uid = update.effective_user.id
    cost = _cost_cents(count)
    text = (
        f"🧾 <b>{'تأكيد الاشتراك الإجباري' if _is_forced(flow) else 'تأكيد الحملة'}</b>\n\n"
        f"📢 القناة: {html.escape(str(flow.get('title') or flow.get('username')))}\n"
        f"👥 الأعضاء: <b>{count}</b>\n"
        f"💵 التكلفة: <b>${cost / 100:.2f}</b>\n"
        f"💰 رصيدك: <b>{_balance_text(uid)}</b>"
    )
    await _show(update, context, text, [
        ("✅ تأكيد ودفع", "tasks_addch_pay"),
        ("🔢 تغيير العدد", "tasks_addch_again"),
        _back_tasks(),
    ])


async def tasks_addch_again(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not (context.user_data.get("task_flow") or {}).get("chat_id"):
        await _restart_flow(update, context)
        return
    await _show_count_screen(update, context)


async def tasks_addch_count(update: Update, context: ContextTypes.DEFAULT_TYPE):
    flow = context.user_data.get("task_flow") or {}
    if not flow.get("chat_id"):
        await _restart_flow(update, context)
        return
    try:
        count = int(update.callback_query.data.split(":", 1)[1])
    except (ValueError, IndexError):
        return
    lo, hi = _limits(flow)
    if not (lo <= count <= hi):
        await _alert(update, f"العدد من {lo} إلى {hi:,}.")
        return
    await _show_confirm_screen(update, context, count)


async def tasks_addch_custom(update: Update, context: ContextTypes.DEFAULT_TYPE):
    flow = context.user_data.get("task_flow") or {}
    if not flow.get("chat_id"):
        await _restart_flow(update, context)
        return
    flow["stage"] = "awaiting_count"
    context.user_data["task_flow"] = flow
    lo, hi = _limits(flow)
    await _show(update, context,
                f"🔢 أرسل عدد الأعضاء المطلوب (من {lo} إلى {hi:,}).",
                [("🔙 رجوع", "tasks_addch_again")])


async def _bot_is_admin(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> bool:
    try:
        member = await context.bot.get_chat_member(chat_id, context.bot.id)
        return member.status == "administrator"
    except Exception:
        return False


async def tasks_addch_pay(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    flow = context.user_data.get("task_flow") or {}
    if flow.get("stage") != "confirm" or not flow.get("chat_id") or not flow.get("count"):
        await _restart_flow(update, context)
        return
    forced = _is_forced(flow)
    count = int(flow["count"])
    lo, hi = _limits(flow)
    if not (lo <= count <= hi):
        await _alert(update, f"العدد من {lo} إلى {hi:,}.")
        return
    if forced and _forced_slots_left() <= 0:
        await _show(update, context,
                    "⚠️ لا توجد أماكن شاغرة للاشتراك الإجباري حالياً. حاول لاحقاً.", [_back_tasks()])
        return
    cost = _cost_cents(count)
    if not await _bot_is_admin(context, int(flow["chat_id"])):
        await _alert(update, "⚠️ البوت ليس مشرفاً في القناة. أضفه مشرفاً ثم أعد المحاولة.")
        return
    # الدفع وإنشاء الحملة بلا انتظار بينهما.
    user_data = get_user(uid)
    restriction = get_any_restriction_message(user_data)
    if restriction:
        await _show(update, context, restriction, [_back_tasks()])
        return
    data = _load_tasks()
    if any(c.get("status") == "active" and int(c.get("chat_id")) == int(flow["chat_id"])
           for c in data["channels"].values()):
        await _show(update, context, "⚠️ هذه القناة لها حملة نشطة بالفعل.", [_back_tasks()])
        return
    if not debit_spendable_balance(user_data, cost):
        await _show(update, context,
                    f"⚠️ رصيدك لا يكفي. التكلفة ${cost / 100:.2f} ورصيدك {_balance_text(uid)}.",
                    [("💳 شحن نقاط", "tasks_topup"), ("🔢 تغيير العدد", "tasks_addch_again"), _back_tasks()])
        return
    add_transaction(user_data, "debit", cost / 100,
                    f"Task: {'forced subscription' if forced else 'promote channel'} @{flow.get('username')} ({count})")
    save_user(uid, user_data)
    cid = int(data["next_id"])
    data["next_id"] = cid + 1
    data["channels"][str(cid)] = {
        "id": cid, "owner": uid, "chat_id": int(flow["chat_id"]),
        "username": flow["username"], "title": flow.get("title") or flow["username"],
        "target": count, "joined": 0, "joined_users": [], "paid_cents": cost,
        "status": "active", "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if forced:
        data["channels"][str(cid)].update({"kind": "forced", "missing_users": []})
    _save_tasks(data)
    context.user_data.pop("task_flow", None)
    if forced:
        await _show(update, context,
                    f"🔒 بدأ الاشتراك الإجباري لقناتك @{html.escape(flow['username'])} لـ <b>{count}</b> عضو.\n"
                    "ستظهر القناة كشرط انضمام لكل عضو جديد في البوت حتى يكتمل العدد.",
                    [("📊 قنواتي", "tasks_mych"), _back_tasks()])
        return
    await _show(update, context,
                f"🚀 بدأت حملة قناتك @{html.escape(flow['username'])} لـ <b>{count}</b> عضو.\n"
                "ستظهر القناة للأعضاء في «الانضمام بالقنوات».",
                [("📊 قنواتي", "tasks_mych"), _back_tasks()])


_STATUS_LABEL = {"active": "🟢 نشطة", "completed": "✅ مكتملة", "cancelled": "❌ ملغاة"}


async def tasks_mych(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    mine = [c for c in _load_tasks()["channels"].values() if int(c.get("owner", 0)) == uid]
    mine.sort(key=lambda c: int(c["id"]), reverse=True)
    if not mine:
        await _show(update, context, "📭 لا توجد لديك قنوات مضافة.", [("➕ إضافة قناتي", "tasks_addch"), _back_tasks()])
        return
    lines = ["📊 <b>قنواتي</b>\n"]
    for c in mine[:10]:
        lines.append(f"• {'🔒 ' if _is_forced(c) else ''}@{html.escape(c['username'])} — {c['joined']}/{c['target']} — "
                     f"{_STATUS_LABEL.get(c['status'], c['status'])}")
    await _show(update, context, "\n".join(lines), [("➕ إضافة قناتي", "tasks_addch"), _back_tasks()])


async def _cancel_campaign(context: ContextTypes.DEFAULT_TYPE, channel_id: int, reason: str):
    """يلغي حملة نشطة ويردّ للمالك تكلفة الأعضاء الذين لم يصلوا."""
    data = _load_tasks()
    ch = data["channels"].get(str(channel_id))
    if not ch or ch.get("status") != "active":
        return
    refund = max(0, int(ch.get("paid_cents", 0)) - int(math.ceil(int(ch.get("joined", 0)) / 2)))
    ch["status"] = "cancelled"
    ch["cancelled_at"] = datetime.now(timezone.utc).isoformat()
    ch["cancel_reason"] = reason
    ch["refunded_cents"] = refund
    _save_tasks(data)
    if refund > 0:
        credit_task_cents(int(ch["owner"]), refund, f"Task: channel @{ch['username']} cancelled, refund")
    try:
        await context.bot.send_message(
            int(ch["owner"]),
            f"❌ أُلغيت حملة قناتك @{ch['username']} لأن البوت لم يعد مشرفاً فيها."
            + (f"\n💰 أُعيد إلى رصيدك ${refund / 100:.2f} عن الأعضاء المتبقين." if refund > 0 else ""))
    except Exception:
        pass


async def task_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """إن أُزيل البوت من الإشراف في قناة لها حملة نشطة تُلغى الحملة."""
    event = update.my_chat_member
    if not event or event.new_chat_member.status == "administrator":
        return
    for ch in list(_load_tasks()["channels"].values()):
        if ch.get("status") == "active" and int(ch["chat_id"]) == int(event.chat.id):
            await _cancel_campaign(context, int(ch["id"]), "bot_removed_from_admins")


async def tasks_channel_health_job(context: ContextTypes.DEFAULT_TYPE):
    """فحص دوري احتياطي إن فاتنا تحديث إزالة الإشراف."""
    for ch in list(_load_tasks()["channels"].values()):
        if ch.get("status") != "active":
            continue
        try:
            member = await context.bot.get_chat_member(int(ch["chat_id"]), context.bot.id)
            removed = member.status != "administrator"
        except Exception as exc:
            msg = str(exc).lower()
            removed = any(k in msg for k in ("kicked", "chat not found", "forbidden", "not a member"))
        if removed:
            await _cancel_campaign(context, int(ch["id"]), "health_check")


# ==================== مغادرة القناة خلال 24 ساعة ====================
LEAVE_WINDOW = timedelta(hours=24)
LEAVE_PENALTY_FACTOR = 2   # يُخصم ضعف المكافأة


def debit_task_milli(user_id: int, milli: int, note: str) -> int:
    """يخصم بالألف من الدولار (لا يهبط الرصيد تحت الصفر). يعيد السنتات المخصومة فعلاً."""
    user_data = get_user(user_id)
    total = int(user_data.get("task_milli", 0) or 0) - int(milli)
    cents, remainder = divmod(total, 10)          # cents ≤ 0
    available = money_to_cents(user_data.get("balance", 0))
    if cents < 0 and available + cents < 0:
        cents = -available
    user_data["task_milli"] = remainder
    user_data["balance"] = cents_to_money(available + cents)
    if cents < 0:
        add_transaction(user_data, "debit", -cents / 100, note)
    save_user(user_id, user_data)
    return -cents


async def _penalize_leave(context: ContextTypes.DEFAULT_TYPE, channel: dict, uid: int, claim_key: str):
    """يخصم ضعف مكافأة الانضمام ممن غادر القناة خلال 24 ساعة (مرة واحدة)."""
    data = _load_tasks()
    claim = data.get("claims", {}).get(claim_key)
    if not claim or claim.get("penalized"):
        return
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(claim["at"])
    except (KeyError, ValueError):
        return
    if age > LEAVE_WINDOW:
        return
    claim["penalized"] = True
    _save_tasks(data)
    penalty = int(claim.get("milli", TASK_JOIN_MILLI)) * LEAVE_PENALTY_FACTOR
    debit_task_milli(uid, penalty, f"Task: left channel @{channel['username']} within 24h (x2)")
    try:
        await context.bot.send_message(
            uid, f"⚠️ غادرت قناة @{channel['username']} خلال 24 ساعة من الانضمام، "
                 f"فخُصم منك ضعف المكافأة ({_usd(penalty)}).")
    except Exception:
        pass


async def task_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """يلتقط مغادرة عضو لقناة عليها حملة (يتطلب أن يكون البوت مشرفاً فيها)."""
    event = update.chat_member
    if not event or event.new_chat_member.status not in ("left", "kicked"):
        return
    uid = event.new_chat_member.user.id
    for ch in list(_load_tasks()["channels"].values()):
        if int(ch["chat_id"]) == int(event.chat.id):
            await _penalize_leave(context, ch, uid, f"{ch['id']}:{uid}")


async def tasks_leave_check_job(context: ContextTypes.DEFAULT_TYPE):
    """فحص احتياطي قرب نهاية الـ24 ساعة لمن فاتتنا مغادرته، وتنظيف السجلات القديمة."""
    data = _load_tasks()
    claims = data.get("claims", {})
    now = datetime.now(timezone.utc)
    stale = []
    todo = []
    for key, claim in claims.items():
        try:
            age = now - datetime.fromisoformat(claim["at"])
        except (KeyError, ValueError):
            stale.append(key)
            continue
        if age > timedelta(hours=36):
            stale.append(key)
        elif (not claim.get("penalized") and not claim.get("final_checked")
              and timedelta(hours=22) <= age <= LEAVE_WINDOW):
            todo.append(key)
    if stale:
        for key in stale:
            claims.pop(key, None)
        _save_tasks(data)
    for key in todo[:150]:
        cid, uid = key.split(":")
        ch = _load_tasks()["channels"].get(cid)
        if not ch:
            continue
        try:
            member = await context.bot.get_chat_member(int(ch["chat_id"]), int(uid))
            gone = member.status in ("left", "kicked")
        except Exception:
            continue
        fresh = _load_tasks()
        if key in fresh.get("claims", {}):
            fresh["claims"][key]["final_checked"] = True
            _save_tasks(fresh)
        if gone:
            await _penalize_leave(context, ch, int(uid), key)
        await asyncio.sleep(0.1)


# ==================== شحن النقاط (داخل ارشقلي) ====================
def _strat_bot_base() -> str:
    link = build_partner_link(load_config())
    m = re.search(r"t\.me/([A-Za-z0-9_]+)", link or "")
    return f"https://t.me/{m.group(1)}" if m else ""


def _topup_api_sync(path: str, params: dict, timeout: int = 15) -> Optional[dict]:
    api = normalize_partner_api_url(str(load_config().get("ref2_api_url") or ""))
    key = get_task_link_key()
    if not api or not key:
        return None
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"{api}{path}?{query}",
        headers={"X-Partner-Key": key, "Accept": "application/json",
                 "User-Agent": "mohammmedppp-bot"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read(65536).decode("utf-8"))
    except Exception as exc:
        logger.warning("Top-up request failed (%s)", type(exc).__name__)
        return None
    return payload if isinstance(payload, dict) else None


async def claim_topups(context: ContextTypes.DEFAULT_TYPE, uid: int) -> int:
    """يجلب دفعات النجوم الجديدة من ارشقلي ويضيفها للرصيد. يعيد النجوم المضافة، أو -1 عند تعذر الاتصال."""
    listing = await asyncio.to_thread(_topup_api_sync, "/partner/topups", {"uid": uid})
    if listing is None or not isinstance(listing.get("topups"), list):
        return -1
    items = [t for t in listing["topups"] if isinstance(t, dict) and str(t.get("id", "")).isdigit()]
    if not items:
        return 0
    # بلا انتظار من قراءة المستخدم حتى حفظه، فلا تُضاف الدفعة مرتين.
    user_data = get_user(uid)
    seen = [int(x) for x in (user_data.get("topup_ids") or [])]
    refunded_ids = {int(x) for x in (user_data.get("topup_refund_ids") or [])}
    new = [t for t in items if int(t["id"]) not in seen and int(t["id"]) not in refunded_ids]
    stars = sum(max(0, int(t.get("stars", 0))) for t in new)
    if new:
        user_data["topup_ids"] = (seen + [int(t["id"]) for t in new])[-300:]
        _apply_credit(user_data, stars * TASK_STAR_CENTS, f"Top-up {stars} stars via Arshqli")
        save_user(uid, user_data)
    ids = ",".join(str(int(t["id"])) for t in items)
    await asyncio.to_thread(_topup_api_sync, "/partner/topup-ack", {"uid": uid, "ids": ids})
    return stars

async def topup_refund_job(context: ContextTypes.DEFAULT_TYPE):
    """يسحب من الرصيد ما استُرجعت نجومه في ارشقلي (بقدر ما يتوفر في الرصيد)."""
    listing = await asyncio.to_thread(_topup_api_sync, "/partner/topup-refunds", {})
    if not listing or not isinstance(listing.get("refunds"), list):
        return
    done = []
    for item in listing["refunds"]:
        try:
            tid, uid, stars = int(item["id"]), int(item["uid"]), int(item["stars"])
        except (KeyError, ValueError, TypeError):
            continue
        user_data = get_user(uid)
        credited = tid in {int(x) for x in (user_data.get("topup_ids") or [])}
        marked = {int(x) for x in (user_data.get("topup_refund_ids") or [])}
        if tid not in marked:
            taken = 0
            if credited:
                available = money_to_cents(user_data.get("balance", 0))
                taken = min(available, stars * TASK_STAR_CENTS)
                user_data["balance"] = cents_to_money(available - taken)
                if taken > 0:
                    add_transaction(user_data, "debit", taken / 100, f"Top-up refunded ({stars} stars)")
            user_data["topup_refund_ids"] = (list(marked) + [tid])[-300:]
            save_user(uid, user_data)
            if taken > 0:
                try:
                    await context.bot.send_message(
                        uid, f"↩️ استُرجعت نجومك في ارشقلي، فخُصم ${taken / 100:.2f} من رصيدك هنا.")
                except Exception:
                    pass
        done.append(str(tid))
    if done:
        await asyncio.to_thread(_topup_api_sync, "/partner/topup-ack",
                                {"kind": "refund", "ids": ",".join(done)})



async def tasks_topup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "💳 <b>شحن نقاط</b>\n\n"
        f"كل ⭐ نجمة = <b>${TASK_STAR_CENTS / 100:.2f}</b>.\n"
        "الدفع بالنجوم يتم هنا داخل البوت، ويُضاف الرصيد إليك فور نجاح الدفع.\n"
        "⚠️ لا يوجد استرجاع للنجوم بعد الدفع.\n\n"
        "اختر عدد النجوم:"
    )
    buttons = [(f"⭐ {n} ← ${n * TASK_STAR_CENTS / 100:.2f}", f"tasks_topup_n:{n}") for n in (10, 50, 100, 500)]
    buttons.append(("🔢 عدد آخر", "tasks_topup_custom"))
    buttons.append(_back_tasks())
    await _show(update, context, text, buttons)


async def _show_topup_link(update: Update, context: ContextTypes.DEFAULT_TYPE, stars: int):
    """يرسل فاتورة نجوم تيليجرام من هذا البوت نفسه (دون أي بوت آخر)."""
    uid = update.effective_user.id
    if not (1 <= stars <= TASK_STARS_MAX):
        await _show(update, context, "⚠️ عدد النجوم غير صالح.", [_back_tasks()])
        return
    usd = stars * TASK_STAR_CENTS / 100
    await _show(update, context,
                f"💳 فاتورة شحن <b>{stars}</b> ⭐ = <b>${usd:.2f}</b>\n\n"
                "اضغط زر الدفع في الفاتورة أدناه. يُضاف الرصيد تلقائياً بعد نجاح الدفع.\n"
                "⚠️ لا يوجد استرجاع للنجوم بعد الدفع.",
                [("🔙 رجوع", "tasks_topup")])
    try:
        await context.bot.send_invoice(
            chat_id=update.effective_chat.id,
            title="شحن نقاط",
            description=f"شحن رصيد ${usd:.2f} مقابل {stars} نجمة",
            payload=f"ebtopup:{uid}:{stars}",
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(f"{stars} نجمة", stars)],
        )
    except Exception:
        logger.exception("Failed to send top-up invoice")
        await context.bot.send_message(
            update.effective_chat.id, "⚠️ تعذر إنشاء فاتورة الدفع الآن، حاول بعد قليل.")


def _parse_topup_payload(payload: str):
    """ebtopup:<uid>:<stars> → (uid, stars) أو None."""
    parts = str(payload or "").split(":")
    if len(parts) != 3 or parts[0] != "ebtopup" or not parts[1].isdigit() or not parts[2].isdigit():
        return None
    return int(parts[1]), int(parts[2])


async def topup_precheckout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.pre_checkout_query
    parsed = _parse_topup_payload(query.invoice_payload)
    ok = bool(
        parsed
        and parsed[0] == query.from_user.id
        and 1 <= parsed[1] <= TASK_STARS_MAX
        and query.currency == "XTR"
        and int(query.total_amount) == parsed[1]
    )
    if ok:
        await query.answer(ok=True)
    else:
        await query.answer(ok=False, error_message="فاتورة غير صالحة، أعد المحاولة من البوت.")


async def topup_successful_payment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    payment = update.message.successful_payment
    parsed = _parse_topup_payload(payment.invoice_payload)
    uid = update.effective_user.id
    if not parsed or parsed[0] != uid or payment.currency != "XTR" or int(payment.total_amount) != parsed[1]:
        logger.warning("Unexpected successful_payment payload for user %s", uid)
        return
    stars = parsed[1]
    charge_id = str(payment.telegram_payment_charge_id)
    user_data = get_user(uid)
    seen = [str(x) for x in (user_data.get("topup_charge_ids") or [])]
    if charge_id in seen:
        return  # دفعة مكررة: لا تُضاف مرتين
    user_data["topup_charge_ids"] = (seen + [charge_id])[-300:]
    _apply_credit(user_data, stars * TASK_STAR_CENTS, f"Top-up {stars} stars (in-bot)")
    save_user(uid, user_data)
    try:
        from telegram_bot.referral_guard import record_topup_payment
        record_topup_payment(uid, charge_id, stars)
    except Exception:
        logger.exception("Could not record top-up payment for refunds")
    await update.message.reply_text(
        f"✅ وصلت دفعتك: {stars} نجمة. أُضيف <b>${stars * TASK_STAR_CENTS / 100:.2f}</b> إلى رصيدك.\n"
        f"💰 رصيدك: <b>{_balance_text(uid)}</b>",
        parse_mode=ParseMode.HTML)


async def tasks_topup_n(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        stars = int(update.callback_query.data.split(":", 1)[1])
    except (ValueError, IndexError):
        return
    if not (1 <= stars <= TASK_STARS_MAX):
        return
    await _show_topup_link(update, context, stars)


async def tasks_topup_custom(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["task_flow"] = {"stage": "awaiting_stars"}
    await _show(update, context, f"🔢 أرسل عدد النجوم (من 1 إلى {TASK_STARS_MAX:,}).",
                [("🔙 رجوع", "tasks_topup")])


async def tasks_topup_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        await update.callback_query.answer()
    except Exception:
        pass
    await _show(update, context, f"💰 رصيدك: <b>{_balance_text(update.effective_user.id)}</b>",
                [("💳 شحن نقاط", "tasks_topup"), _back_tasks()])


# ==================== بوابة الاشتراك الإجباري المدفوع ====================
def get_paid_forced_channels() -> list:
    """القنوات الإجبارية المدفوعة النشطة بصيغة get_forced_channels مع معرّف الحملة."""
    out = []
    for ch in _load_tasks()["channels"].values():
        if (_is_forced(ch) and ch.get("status") == "active"
                and int(ch.get("joined", 0)) < int(ch.get("target", 0)) and ch.get("username")):
            out.append({"channel": f"@{ch['username']}", "link": f"https://t.me/{ch['username']}",
                        "_campaign": int(ch["id"])})
    return out


def paid_forced_record(campaign_id: int, uid: int, joined: bool) -> bool:
    """يسجّل نتيجة فحص عضو. يُحتسب فقط من ظهرت له القناة وهو غير منضم ثم انضم لاحقاً.

    يعيد True إذا اكتملت الحملة بهذا العضو.
    """
    data = _load_tasks()
    ch = data["channels"].get(str(campaign_id))
    if not _is_forced(ch) or ch.get("status") != "active":
        return False
    missing = ch.setdefault("missing_users", [])
    if uid in (ch.get("joined_users") or []):
        return False
    if not joined:
        if uid not in missing and len(missing) < FORCED_MISSING_CAP:
            missing.append(uid)
            _save_tasks(data)
        return False
    if uid not in missing:
        return False  # كان منضماً قبل الحملة: لا يُحتسب
    missing.remove(uid)
    ch.setdefault("joined_users", []).append(uid)
    ch["joined"] = int(ch.get("joined", 0)) + 1
    done = ch["joined"] >= int(ch["target"])
    if done:
        ch["status"] = "completed"
        ch["completed_at"] = datetime.now(timezone.utc).isoformat()
        ch["missing_users"] = []
    _save_tasks(data)
    return done


async def paid_forced_notify_done(context: ContextTypes.DEFAULT_TYPE, campaign_id: int):
    ch = _load_tasks()["channels"].get(str(campaign_id)) or {}
    try:
        await context.bot.send_message(
            int(ch["owner"]),
            f"✅ اكتمل الاشتراك الإجباري لقناتك @{ch['username']}: {ch['joined']}/{ch['target']} عضو.")
    except Exception:
        pass


# ==================== النصوص ====================
async def task_handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    flow = context.user_data.get("task_flow")
    if not isinstance(flow, dict):
        return False
    stage = flow.get("stage")
    text = (update.message.text or "").strip()
    uid = update.effective_user.id
    reply = update.message.reply_text

    if stage == "awaiting_channel":
        ref = _parse_channel_ref(text)
        if not ref:
            await reply("⚠️ أرسل رابط قناة عامة (t.me/اسم_القناة) أو @اسم_القناة.")
            return True
        try:
            chat = await context.bot.get_chat(ref)
        except Exception:
            await reply("⚠️ لم أجد هذه القناة. تأكد من الرابط وأن القناة عامة.")
            return True
        if chat.type not in ("channel", "supergroup") or not chat.username:
            await reply("⚠️ يجب أن تكون قناة عامة لها اسم مستخدم.")
            return True
        if not await _bot_is_admin(context, chat.id):
            await reply("⚠️ البوت ليس مشرفاً في هذه القناة. أضفه مشرفاً ثم أرسل الرابط من جديد.")
            return True
        try:
            owner_member = await context.bot.get_chat_member(chat.id, uid)
            is_owner = owner_member.status in ("creator", "administrator")
        except Exception:
            is_owner = False
        if not is_owner:
            await reply("⚠️ يجب أن تكون مالك القناة أو أحد مشرفيها.")
            return True
        if any(c.get("status") == "active" and int(c.get("chat_id")) == int(chat.id)
               for c in _load_tasks()["channels"].values()):
            await reply("⚠️ هذه القناة لها حملة نشطة بالفعل.")
            return True
        new_flow = {
            "stage": "choose_count", "chat_id": int(chat.id),
            "username": chat.username, "title": chat.title or chat.username}
        if _is_forced(flow):
            new_flow["kind"] = "forced"
        context.user_data["task_flow"] = new_flow
        await _show_count_screen(update, context)
        return True

    if stage == "awaiting_count":
        lo, hi = _limits(flow)
        if not text.isdigit() or not (lo <= int(text) <= hi):
            await reply(f"⚠️ أرسل رقماً من {lo} إلى {hi:,}.")
            return True
        await _show_confirm_screen(update, context, int(text))
        return True

    if stage == "awaiting_stars":
        if not text.isdigit() or not (1 <= int(text) <= TASK_STARS_MAX):
            await reply(f"⚠️ أرسل رقماً من 1 إلى {TASK_STARS_MAX:,}.")
            return True
        context.user_data.pop("task_flow", None)
        await _show_topup_link(update, context, int(text))
        return True

    return False


# ==================== التوجيه ====================
async def tasks_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    data = update.callback_query.data
    if data == "tasks_menu":
        await tasks_menu(update, context)
    elif data == "tasks_activate":
        await tasks_activate(update, context)
    elif data == "tasks_activate_verify":
        await tasks_activate_verify(update, context)
    elif data == "tasks_join":
        await tasks_join(update, context)
    elif data.startswith("tasks_join_ok:"):
        await tasks_join_ok(update, context)
    elif data.startswith("tasks_join_next:"):
        await tasks_join_next(update, context)
    elif data == "tasks_addch":
        await tasks_addch(update, context)
    elif data == "tasks_forced":
        await tasks_forced(update, context)
    elif data.startswith("tasks_addch_count:"):
        await tasks_addch_count(update, context)
    elif data == "tasks_addch_custom":
        await tasks_addch_custom(update, context)
    elif data == "tasks_addch_again":
        await tasks_addch_again(update, context)
    elif data == "tasks_addch_pay":
        await tasks_addch_pay(update, context)
    elif data == "tasks_mych":
        await tasks_mych(update, context)
    elif data == "tasks_topup":
        await tasks_topup(update, context)
    elif data.startswith("tasks_topup_n:"):
        await tasks_topup_n(update, context)
    elif data == "tasks_topup_custom":
        await tasks_topup_custom(update, context)
    elif data == "tasks_topup_check":
        await tasks_topup_check(update, context)


__all__ = [name for name in globals() if not name.startswith("__")]
