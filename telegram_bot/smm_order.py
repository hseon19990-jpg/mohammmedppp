"""طلب خدمات الرشق من قسم «رشق لكل شيء»: الكمية ← الرابط ← السعر ← الدفع ← التنفيذ.

التنفيذ مباشرة على موقع الرشق من هذا البوت (smm_local)، والسعر يُحسب بالنجوم
(كل نجمة = 0.01$) ثم يُخصم من رصيد العضو هنا بالدولار.
"""

import html
import secrets

from telegram_bot.core import *
from telegram_bot.tasks import (
    _alert, _apply_credit, _balance_text, TASK_STAR_CENTS,
)


async def _show(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, buttons: list):
    """نفس عرض tasks._show لكن الأزرار عمودية (زر واحد في كل سطر)."""
    markup = kb_column(buttons)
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
from telegram_bot.smm_local import quote as smm_quote, place_order as smm_place_order, service_price as smm_service_price


def _price_text(stars: int) -> str:
    return f"${stars * TASK_STAR_CENTS / 100:.2f}"


async def smm_buy_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from telegram_bot.store import _get_smm_services
    uid = update.effective_user.id
    try:
        svc_id = int(update.callback_query.data.split(":", 1)[1])
    except (ValueError, IndexError):
        return
    restriction = get_any_restriction_message(get_user(uid))
    if restriction:
        await _show(update, context, restriction, [("🔙 رجوع", "smm_all_menu")])
        return
    data = await _get_smm_services()
    found = None
    back = "smm_all_menu"
    for p in (data or {}).get("platforms", []):
        for c in p.get("categories", []):
            for s in c.get("services", []):
                if s.get("id") == svc_id:
                    found = s
                    back = f"smm_all_c:{p.get('key')}:{c.get('key')}"
    if not found:
        await _show(update, context, "⚠️ هذه الخدمة غير متاحة حالياً.", [("🔙 رجوع", "smm_all_menu")])
        return
    context.user_data["smm_flow"] = {
        "stage": "qty", "svc": svc_id, "name": found.get("name"),
        "min": int(found.get("min") or 0), "max": int(found.get("max") or 0),
        "back": back,
    }
    desc = str(found.get("desc") or "").strip()
    live = await asyncio.to_thread(smm_service_price, svc_id)       # سعر الموقع الآن + 10%
    price_now = float(live if live else (found.get("usd_per_1000") or 0))
    await _show(
        update, context,
        f"🔹 <b>{html.escape(str(found.get('name')))}</b>\n\n"
        + (f"📝 {html.escape(desc)}\n\n" if desc else "")
        + f"📉 الحد الأدنى: {found.get('min')}\n📈 الحد الأعلى: {found.get('max')}\n"
        f"💰 السعر: ${price_now:g} لكل 1000\n\n"
        "✏️ أرسل الكمية المطلوبة:",
        [("🔙 رجوع", back)])


async def smm_handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    flow = context.user_data.get("smm_flow")
    if not isinstance(flow, dict):
        return False
    stage = flow.get("stage")
    text = (update.message.text or "").strip().translate(
        str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))
    reply = update.message.reply_text

    if stage == "qty":
        if not text.isdigit() or not (flow["min"] <= int(text) <= flow["max"]):
            await reply(f"⚠️ أرسل رقماً من {flow['min']} إلى {flow['max']}.")
            return True
        qty = int(text)
        quote = await asyncio.to_thread(smm_quote, flow["svc"], qty, True)   # سعر الموقع الآن
        if not quote.get("ok"):
            await reply("⚠️ تعذر حساب السعر لهذه الكمية. جرّب كمية أخرى.")
            return True
        flow.update(stage="link", qty=qty, stars=int(quote["stars"]))
        await reply(
            f"✅ الكمية: <b>{qty}</b>\n💰 السعر: <b>{_price_text(flow['stars'])}</b>\n\n"
            "🔗 أرسل الآن الرابط المطلوب (القناة أو المنشور أو الحساب):",
            parse_mode=ParseMode.HTML)
        return True

    if stage == "link":
        if not (3 <= len(text) <= 300) or any(ch.isspace() for ch in text):
            await reply("⚠️ أرسل رابطاً صحيحاً بلا مسافات.")
            return True
        flow.update(stage="confirm", link=text)
        flow.pop("pay_token", None)     # أي فاتورة سابقة تصبح لاغية
        uid = update.effective_user.id
        from telegram_bot.star_pay import pay_buttons
        await _show(
            update, context,
            "🧾 <b>تأكيد الطلب</b>\n\n"
            f"🔹 الخدمة: {html.escape(str(flow['name']))}\n"
            f"🔢 الكمية: <b>{flow['qty']}</b>\n"
            f"🔗 الرابط: {html.escape(text)}\n"
            f"💰 السعر: <b>{_price_text(flow['stars'])}</b>\n"
            f"💳 رصيدك: <b>{_balance_text(uid)}</b>",
            pay_buttons(uid, "smm", int(flow["stars"]) * TASK_STAR_CENTS, "smm_buy_ok")
            + [("🔙 إلغاء", "smm_all_menu")])
        return True
    return False


async def smm_buy_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    flow = context.user_data.get("smm_flow")
    if not isinstance(flow, dict) or flow.get("stage") != "confirm":
        await _show(update, context, "⚠️ انتهت جلسة الطلب، ابدأ من جديد.", [("🔙 رجوع", "smm_all_menu")])
        return
    cents = int(flow["stars"]) * TASK_STAR_CENTS
    user_data = get_user(uid)
    restriction = get_any_restriction_message(user_data)
    if restriction:
        await _show(update, context, restriction, [("🔙 رجوع", "smm_all_menu")])
        return
    if not debit_spendable_balance(user_data, cents):
        await _show(update, context,
                    f"⚠️ رصيدك لا يكفي. السعر {_price_text(flow['stars'])} ورصيدك {_balance_text(uid)}.",
                    [("💳 شحن نقاط", "tasks_topup"), ("🔙 رجوع", "smm_all_menu")])
        return
    add_transaction(user_data, "debit", cents / 100, f"SMM order: {flow['name']} x{flow['qty']}")
    save_user(uid, user_data)
    context.user_data.pop("smm_flow", None)
    ref = f"eb{uid}-{int(time.time())}-{secrets.token_hex(3)}"
    await _show(update, context, "⏳ جاري تنفيذ طلبك...", [])

    result = await asyncio.to_thread(
        smm_place_order, ref, uid, flow["svc"], flow["qty"], flow["link"], flow["stars"])

    back = [("🚀 رشق التطبيقات", "smm_all_menu"), ("🔙 القائمة الرئيسية", "main_menu")]
    if result and result.get("ok"):
        await _show(update, context,
                    "✅ <b>تم تنفيذ طلبك</b>\n\n"
                    f"🔹 {html.escape(str(flow['name']))}\n🔢 الكمية: {flow['qty']}\n"
                    f"🧾 رقم الطلب: <code>{html.escape(str(result.get('order')))}</code>", back)
        return
    if result and result.get("status") == "failed":
        fresh = get_user(uid)
        _apply_credit(fresh, cents, f"SMM order refund: {flow['name']}")
        save_user(uid, fresh)
        if result.get("error") == "panel_funds":
            # رصيدنا لدى موقع الرشق لا يكفي: نخفي السبب عن العضو (المبلغ يُعاد له بصمت)
            await _show(update, context, "حدث خطأ ما، يرجى المحاولة مرة أخرى في وقت لاحق.", back)
            return
        why = ("تغيّر السعر، أعد الطلب." if result.get("error") == "price_changed"
               else "رفض موقع الرشق الطلب، تأكد من الرابط ثم أعد المحاولة.")
        await _show(update, context, f"❌ {why}\n💰 أُعيد المبلغ إلى رصيدك.", back)
        return
    # نتيجة غير مؤكدة: لا نردّ المال تلقائياً حتى لا يتكرر التنفيذ، وننبّه المالك.
    try:
        await context.bot.send_message(
            OWNER_ID,
            f"⚠️ طلب رشق غير مؤكد\nالعضو: {uid}\nالمرجع: {ref}\nالخدمة: {flow['name']} × {flow['qty']}\n"
            f"المبلغ المخصوم: ${cents / 100:.2f}\nراجع الطلب في smm_orders.json وعند موقع الرشق.")
    except Exception:
        pass
    await _show(update, context,
                "⏳ طلبك قيد المعالجة، وسنؤكد حالته قريباً. إن لم يُنفَّذ يُعاد مبلغك.", back)


async def smm_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    data = update.callback_query.data
    if data.startswith("smm_buy:"):
        await smm_buy_start(update, context)
    elif data == "smm_buy_ok":
        await smm_buy_confirm(update, context)


__all__ = [name for name in globals() if not name.startswith("__")]
