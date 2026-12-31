"""الدفع بالنجوم لأي خدمة مدفوعة: كل نجمة = 0.01$.

الفكرة: النجوم المدفوعة تُضاف أولاً لرصيد العضو (كالشحن العادي) ثم يُنفَّذ الطلب
بنفس دالة الدفع بالنقاط. فإن تعذر التنفيذ لأي سبب يبقى المبلغ في رصيده ولا يضيع.

callback_data:  sp:<kind>:<mode>
  kind: smm (رشق) | camp (قنواتي/إجباري) | lion (أرقام) | store (خدمات المتجر)
  mode: full (السعر كله نجوم) | rest (رصيده + الباقي نجوم) | pts (نقاط، للمتجر)
"""

import html
import secrets
from types import SimpleNamespace

from telegram import LabeledPrice

from telegram_bot.core import *
from telegram_bot import tasks

FLOW_KEYS = {"smm": "smm_flow", "camp": "task_flow", "lion": "tg_lion_confirmation",
             "ses": "tg_lion_ses_confirmation", "store": "buy_flow"}
_PREFIX = "ebpay:"


# ==================== الأزرار ====================
def stars_needed(spendable: int, cents: int, mode: str) -> int:
    """عدد النجوم المطلوب، أو 0 إن كان هذا الخيار غير متاح."""
    if mode == "full":
        stars = cents if spendable >= 0 else 0          # على العضو دين → «الباقي» فقط
    else:
        stars = cents - spendable if spendable != 0 and spendable < cents else 0
    stars = int(round(stars / tasks.TASK_STAR_CENTS))
    return stars if 0 < stars <= tasks.TASK_STARS_MAX else 0


def pay_buttons(uid: int, kind: str, cents: int, points_callback: str) -> list:
    spendable = spendable_balance_cents(get_user(uid))
    buttons = []
    if spendable >= cents:
        buttons.append((f"💰 ادفع من رصيدك ${cents / 100:.2f}", points_callback))
    full = stars_needed(spendable, cents, "full")
    if full:
        buttons.append((f"⭐ ادفع {full} نجمة", f"sp:{kind}:full"))
    rest = stars_needed(spendable, cents, "rest")
    if rest:
        label = (f"⭐ {rest} نجمة + رصيدك ${spendable / 100:.2f}" if spendable > 0
                 else f"⭐ ادفع {rest} نجمة (تشمل الدين)")
        buttons.append((label, f"sp:{kind}:rest"))
    return buttons


# ==================== قراءة الطلب الحالي ====================
def _current_order(kind: str, context: ContextTypes.DEFAULT_TYPE):
    """(flow, cents, title) للطلب المنتظر الدفع، أو None."""
    flow = context.user_data.get(FLOW_KEYS.get(kind, ""))
    if not isinstance(flow, dict):
        return None
    if kind == "smm" and flow.get("stage") == "confirm":
        return flow, int(flow["stars"]) * tasks.TASK_STAR_CENTS, str(flow.get("name"))
    if kind == "camp" and flow.get("stage") == "confirm" and flow.get("chat_id") and flow.get("count"):
        return flow, tasks._cost_cents(int(flow["count"])), f"حملة @{flow.get('username')}"
    if kind == "lion" and flow.get("expires_at", 0) > time.time():
        return flow, int(flow["price_cents"]), f"رقم {flow.get('code')}"
    if kind == "ses" and flow.get("expires_at", 0) > time.time():
        return flow, int(flow["total_cents"]), f"{flow.get('qty')} حساب {flow.get('code')}"
    if kind == "store" and flow.get("step") == "pay":
        return flow, money_to_cents(flow.get("total", 0)), str(flow.get("service_name"))
    return None


async def _blocker(kind: str, flow: dict, uid: int, context: ContextTypes.DEFAULT_TYPE) -> str:
    """سبب يمنع تنفيذ الطلب (نفحصه قبل أخذ النجوم)، أو نص فارغ."""
    restriction = get_any_restriction_message(get_user(uid))
    if restriction:
        return "لا يمكنك الشراء حالياً، حسابك مقيّد."
    if kind == "camp":
        if not await tasks._bot_is_admin(context, int(flow["chat_id"])):
            return "البوت ليس مشرفاً في القناة."
        if tasks._is_forced(flow) and tasks._forced_slots_left() <= 0:
            return "لا توجد أماكن شاغرة للاشتراك الإجباري حالياً."
        if any(c.get("status") == "active" and int(c.get("chat_id")) == int(flow["chat_id"])
               for c in tasks._load_tasks()["channels"].values()):
            return "هذه القناة لها حملة نشطة بالفعل."
    if kind == "lion":
        if not load_config().get("tg_lion_store_visible", True):
            return "هذا القسم مخفي حالياً."
        if not get_configured_purchase_channels()[1]:
            return "قروب الطلبات غير مضبوط، تواصل مع الإدارة."
    if kind == "ses":
        if not load_config().get("tg_lion_sessions_visible", True):
            return "هذا القسم مخفي حالياً."
        if not get_configured_purchase_channels()[1]:
            return "قروب الطلبات غير مضبوط، تواصل مع الإدارة."
    return ""


# ==================== الأزرار ← الفاتورة ====================
async def star_pay_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    chat_id = update.effective_chat.id
    try:
        _, kind, mode = update.callback_query.data.split(":")
    except ValueError:
        return
    order = _current_order(kind, context)
    if not order:
        await context.bot.send_message(chat_id, "⚠️ انتهت جلسة الطلب، ابدأ من جديد.")
        return
    flow, cents, title = order
    if kind == "store" and mode == "pts":
        from telegram_bot.store import _finalize_purchase
        flow.pop("pay_token", None)
        await _finalize_purchase(update, context, flow, from_flow=True)
        return
    if mode not in ("full", "rest"):
        return
    reason = await _blocker(kind, flow, uid, context)
    if reason:
        await context.bot.send_message(chat_id, f"⚠️ {reason}")
        return
    stars = stars_needed(spendable_balance_cents(get_user(uid)), cents, mode)
    if not stars:
        await context.bot.send_message(chat_id, "⚠️ تغيّر رصيدك، أعد الطلب.")
        return
    flow["pay_token"] = secrets.token_hex(6)
    try:
        await context.bot.send_invoice(
            chat_id=chat_id,
            title=title[:32],
            description=f"{title} — السعر ${cents / 100:.2f}، تدفع {stars} نجمة"[:255],
            payload=f"{_PREFIX}{uid}:{kind}:{flow['pay_token']}:{stars}",
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(f"{stars} نجمة", stars)],
        )
    except Exception:
        logger.exception("Failed to send service invoice")
        await context.bot.send_message(chat_id, "⚠️ تعذر إنشاء فاتورة الدفع الآن، حاول بعد قليل.")


def _parse_payload(payload: str):
    """ebpay:<uid>:<kind>:<token>:<stars> → (uid, kind, token, stars) أو None."""
    parts = str(payload or "").split(":")
    if len(parts) != 5 or parts[0] != "ebpay" or not parts[1].isdigit() or not parts[4].isdigit():
        return None
    return int(parts[1]), parts[2], parts[3], int(parts[4])


# ==================== التحقق قبل الدفع ====================
async def star_precheckout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if str(update.pre_checkout_query.invoice_payload).startswith("mms:"):
        from telegram_bot.member_market import market_precheckout
        await market_precheckout(update, context)
        return
    query = update.pre_checkout_query
    if str(query.invoice_payload).startswith("stsell:"):
        from telegram_bot.members import stars_sell_precheckout
        await stars_sell_precheckout(update, context)
        return
    if not str(query.invoice_payload).startswith(_PREFIX):
        await tasks.topup_precheckout(update, context)      # فاتورة شحن عادية
        return
    parsed = _parse_payload(query.invoice_payload)
    error = "فاتورة غير صالحة، أعد الطلب من البوت."
    if (parsed and parsed[0] == query.from_user.id and query.currency == "XTR"
            and int(query.total_amount) == parsed[3]):
        uid, kind, token, stars = parsed
        order = _current_order(kind, context)
        if order and order[0].get("pay_token") == token:
            flow, cents, _ = order
            spendable = spendable_balance_cents(get_user(uid))
            if spendable + stars * tasks.TASK_STAR_CENTS >= cents:
                error = await _blocker(kind, flow, uid, context)
            else:
                error = "تغيّر رصيدك، أعد الطلب."
        else:
            error = "انتهت صلاحية هذه الفاتورة، أعد الطلب."
    if error:
        await query.answer(ok=False, error_message=error)
    else:
        await query.answer(ok=True)


# ==================== بعد نجاح الدفع ====================
class _ReplyQuery:
    """بديل callback_query: أول «تعديل» يرسل رسالة جديدة وما بعده يعدّلها."""

    def __init__(self, bot, chat_id, user):
        self.bot, self.chat_id, self.from_user = bot, chat_id, user
        self.data = ""
        self.message = None

    async def edit_message_text(self, text, **kwargs):
        if self.message is None:
            self.message = await self.bot.send_message(self.chat_id, text, **kwargs)
        else:
            await self.message.edit_text(text, **kwargs)

    async def answer(self, text=None, show_alert=False, **kwargs):
        if text and show_alert:
            await self.bot.send_message(self.chat_id, text)


async def _run_order(kind: str, flow: dict, update: Update, context: ContextTypes.DEFAULT_TYPE):
    if kind == "store":
        from telegram_bot.store import _finalize_purchase
        await _finalize_purchase(update, context, flow, from_flow=True)
        return
    shim = SimpleNamespace(
        update_id=update.update_id,
        effective_user=update.effective_user,
        effective_chat=update.effective_chat,
        effective_message=update.message,
        message=update.message,
        callback_query=_ReplyQuery(context.bot, update.effective_chat.id, update.effective_user),
    )
    if kind == "smm":
        from telegram_bot.smm_order import smm_buy_confirm
        await smm_buy_confirm(shim, context)
    elif kind == "camp":
        await tasks.tasks_addch_pay(shim, context)
    elif kind == "lion":
        from telegram_bot.store import tg_lion_confirm_order
        await tg_lion_confirm_order(shim, context, flow["code"], flow["page"])
    elif kind == "ses":
        from telegram_bot.tg_lion_sessions import tg_lion_ses_confirm_order
        await tg_lion_ses_confirm_order(shim, context, flow["code"], flow["page"])


async def star_successful_payment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if str(update.message.successful_payment.invoice_payload).startswith("mms:"):
        from telegram_bot.member_market import market_star_paid
        await market_star_paid(update, context)
        return
    payment = update.message.successful_payment
    if str(payment.invoice_payload).startswith("stsell:"):
        from telegram_bot.members import stars_sell_paid
        await stars_sell_paid(update, context)
        return
    if not str(payment.invoice_payload).startswith(_PREFIX):
        await tasks.topup_successful_payment(update, context)
        return
    uid = update.effective_user.id
    parsed = _parse_payload(payment.invoice_payload)
    if not parsed or parsed[0] != uid or payment.currency != "XTR" or int(payment.total_amount) != parsed[3]:
        logger.warning("Unexpected successful_payment payload for user %s", uid)
        return
    _, kind, token, stars = parsed
    charge_id = str(payment.telegram_payment_charge_id)

    # 1) إضافة النجوم للرصيد (بلا انتظار، ومرة واحدة لكل عملية دفع).
    user_data = get_user(uid)
    seen = [str(x) for x in (user_data.get("topup_charge_ids") or [])]
    if charge_id in seen:
        return
    user_data["topup_charge_ids"] = (seen + [charge_id])[-300:]
    tasks._apply_credit(user_data, stars * tasks.TASK_STAR_CENTS, f"Service payment {stars} stars")
    save_user(uid, user_data)
    try:
        from telegram_bot.referral_guard import record_topup_payment
        record_topup_payment(uid, charge_id, stars)          # ليظهر في «إرجاع النجوم»
    except Exception:
        logger.exception("Could not record star payment for refunds")

    # 2) تنفيذ الطلب إن كان ما يزال محفوظاً.
    order = _current_order(kind, context)
    # قد تنتهي المهلة أو يُعاد تشغيل البوت بين الفحص والدفع: المبلغ يبقى في رصيده.
    if not order or order[0].get("pay_token") != token:
        await update.message.reply_text(
            f"✅ وصلت دفعتك ({stars} نجمة) وأُضيفت إلى رصيدك.\n"
            "⚠️ انتهت جلسة الطلب، اطلب الخدمة من جديد وادفع من رصيدك.\n"
            f"💰 رصيدك: <b>{tasks._balance_text(uid)}</b>",
            parse_mode=ParseMode.HTML)
        return
    flow = order[0]
    flow.pop("pay_token", None)
    await update.message.reply_text(f"✅ وصلت دفعتك: {stars} ⭐ — جاري تنفيذ طلبك…")
    try:
        await _run_order(kind, flow, update, context)
    except Exception:
        logger.exception("Order after star payment failed for user %s", uid)
        await update.message.reply_text(
            "⚠️ تعذر إتمام الطلب. راجع رصيدك؛ وإن كان المبلغ مخصوماً بلا طلب فتواصل مع الإدارة.")


__all__ = ["pay_buttons", "stars_needed", "star_pay_router", "star_precheckout", "star_successful_payment"]
