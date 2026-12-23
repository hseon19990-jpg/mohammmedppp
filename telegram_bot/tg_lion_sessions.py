"""قسم «أرخص الحسابات» (سابقاً «أرخص الأرقام») — شراء جلسات/حسابات سبام بالجملة
من TG-Lion، مطابق لقائمة «Buy and Sell Session ← شراء جلسات ← الدول المتوفرة
(سبام)» داخل بوت TG-Lion نفسه.

يستخدم بالضبط نفس مصدر الأسعار المستخدم في «🌍 حسابات لكل الدول»
(get_tg_lion_countries من telegram_bot.store، وهي قائمة الدول/الأسعار
المجلوبة من رابط TG-Lion الموحّد action=available_countries)، ونفس صيغة
الربح (tg_lion_final_price_cents: +10 سنت إن كان السعر 1$ فأقل، أو +10%
إن كان أكثر من 1$).

الفرق عن قسم الحسابات:
- لا تُعرض كمية المخزون (qty) للعضو إطلاقاً، لا في القائمة ولا في التأكيد.
- العضو يحدد عدداً (5 فأكثر) قبل الدفع، والسعر الإجمالي = السعر × العدد.
- التنفيذ يدوي أيضاً: يُرسل الطلب لقروب الطلبات بعد الدفع، تماماً كالحسابات —
  لا يوجد اتصال آلي بـTG-Lion لشراء الجلسات فعلياً، فقط السعر مأخوذ عبر API.
"""

import html
import time
from datetime import datetime, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from telegram_bot.core import *
from telegram_bot.store import (
    get_tg_lion_countries, tg_lion_country_flag,
    tg_lion_find_countries_by_calling_code,
)

TG_LION_SES_MIN_QTY = 5
TG_LION_SES_MAX_QTY = 2000


def _visible(config: dict = None) -> bool:
    return (config or load_config()).get("tg_lion_sessions_visible", True)


async def tg_lion_ses_type_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """بعد اختيار «🔢 شراء جلسة» من قائمة النوع: زر واحد لشراء جلسات سبام."""
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    if not _visible():
        if query:
            await query.answer("هذا القسم مخفي حالياً.", show_alert=True)
        return
    if query:
        await query.answer()
        await query.edit_message_text(
            "🔢 <b>أرخص الحسابات</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_column([
                ("📦 الدول المتوفرة (سبام)", "tg_lion_ses_catalog"),
                ("🔙 رجوع", "tg_lion_type_menu"),
            ]))


# ==================== القائمة والتصفّح ====================
def _ses_keyboard(countries: list, page: int):
    page_size = 14
    total_pages = max(1, (len(countries) + page_size - 1) // page_size)
    page = max(0, min(page, total_pages - 1))
    start = page * page_size
    rows = []
    page_items = countries[start:start + page_size]
    for index in range(0, len(page_items), 2):
        row = []
        for country in page_items[index:index + 2]:
            flag = country.get("flag") or tg_lion_country_flag(country["code"])
            label = f"{flag} {country['code']} | {cents_to_money(country['price_cents']):.2f}$"
            row.append(InlineKeyboardButton(label[:64], callback_data=f"tg_lion_ses_country:{country['code']}:{page}"))
        rows.append(row)
    for start_page in range(0, total_pages, 7):
        rows.append([
            InlineKeyboardButton(
                f"[{page_num + 1}]" if page_num == page else str(page_num + 1),
                callback_data=f"tg_lion_ses_page:{page_num}",
            )
            for page_num in range(start_page, min(start_page + 7, total_pages))
        ])
    rows.append([InlineKeyboardButton("🔎 بحث عن الدولة", callback_data=f"tg_lion_ses_search_start:{page}")])
    return InlineKeyboardMarkup(rows), total_pages


async def tg_lion_ses_catalog(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    if not _visible():
        if query:
            await query.answer("هذا القسم مخفي حالياً.", show_alert=True)
        return
    if query:
        await query.answer()
    countries, status = await get_tg_lion_countries()
    if status != "ok" or countries is None:
        if query:
            await query.edit_message_text("⚠️ الخدمة غير متاحة حالياً. يرجى التواصل مع الإدارة.")
        return
    if not countries:
        if query:
            await query.edit_message_text("📭 لا توجد دول متاحة حالياً.")
        return
    keyboard, total_pages = _ses_keyboard(countries, page)
    if query:
        await query.edit_message_text(
            f"🔢 <b>أرخص الحسابات</b>\n\nاختر الدولة (السعر للحساب الواحد، والحد الأدنى للطلب {TG_LION_SES_MIN_QTY} حسابات):",
            parse_mode=ParseMode.HTML, reply_markup=keyboard)


async def tg_lion_ses_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int):
    query = update.callback_query
    if not query:
        return
    if not _visible():
        await query.answer("هذا القسم مخفي حالياً.", show_alert=True)
        return
    await query.answer()
    context.user_data["tg_lion_ses_search_page"] = max(0, page)
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("↩️ الرجوع إلى الدول", callback_data=f"tg_lion_ses_search_cancel:{max(0, page)}")
    ]])
    await query.edit_message_text(
        "أرسل رمز الاتصال الدولي للدولة، مثل 964 أو +964.", reply_markup=keyboard)


async def tg_lion_ses_search_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int):
    context.user_data.pop("tg_lion_ses_search_page", None)
    await tg_lion_ses_catalog(update, context, page)


async def tg_lion_ses_search_country_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    page = max(0, int(context.user_data.get("tg_lion_ses_search_page", 0)))
    raw_text = update.message.text.strip()
    candidate = raw_text.replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
    if candidate.startswith("+"):
        candidate = candidate[1:]
    elif candidate.startswith("00"):
        candidate = candidate[2:]
    if not candidate.isascii() or not candidate.isdigit() or not 1 <= len(candidate) <= 4:
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("↩️ الرجوع إلى الدول", callback_data=f"tg_lion_ses_search_cancel:{page}")
        ]])
        await update.message.reply_text(
            "أرسل رمز اتصال دولياً بالأرقام فقط، مثل 964 أو +964.", reply_markup=keyboard)
        return
    countries, status = await get_tg_lion_countries()
    if status != "ok" or countries is None:
        await update.message.reply_text("⚠️ تعذر تحميل قائمة الدول الآن. أعد إرسال الرمز بعد قليل.")
        return
    matches = tg_lion_find_countries_by_calling_code(countries, candidate)
    context.user_data.pop("tg_lion_ses_search_page", None)
    back_keyboard = [[InlineKeyboardButton("↩️ الرجوع إلى الدول", callback_data=f"tg_lion_ses_search_cancel:{page}")]]
    if not matches:
        await update.message.reply_text(
            f"لم أجد دولة متاحة برمز الاتصال +{candidate}.", reply_markup=InlineKeyboardMarkup(back_keyboard))
        return
    rows = []
    for country in matches:
        flag = country.get("flag") or tg_lion_country_flag(country["code"])
        label = f"{flag} {country['name']} | {cents_to_money(country['price_cents']):.2f}$"
        rows.append([InlineKeyboardButton(label[:64], callback_data=f"tg_lion_ses_search_result:{country['code']}:{page}")])
    rows.extend(back_keyboard)
    await update.message.reply_text(
        f"الدول المتاحة لرمز الاتصال +{candidate}:", reply_markup=InlineKeyboardMarkup(rows))


# ==================== اختيار الدولة ← إدخال العدد ====================
async def tg_lion_ses_country_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str, page: int):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    if not _visible():
        if query:
            await query.answer("هذا القسم مخفي حالياً.", show_alert=True)
        return
    if query:
        await query.answer()
    countries, status = await get_tg_lion_countries()
    if status != "ok" or countries is None:
        if query:
            await query.edit_message_text("⚠️ الخدمة غير متاحة حالياً. يرجى التواصل مع الإدارة.")
        return
    country = next((item for item in countries if item["code"] == code.upper()), None)
    if not country:
        if query:
            await query.edit_message_text("⚠️ لم تعد هذه الدولة متاحة. افتح القائمة وحاول مجدداً.")
        return
    context.user_data["tg_lion_ses_qty_flow"] = {
        "code": country["code"], "name": country["name"],
        "price_cents": country["price_cents"], "page": page,
    }
    if query:
        await query.edit_message_text(
            f"🔢 <b>{html.escape(country['name'])}</b>\n\n"
            f"💰 السعر للحساب الواحد: <b>{cents_to_money(country['price_cents']):.2f}$</b>\n\n"
            f"✏️ أرسل عدد الحسابات التي تريد شراءها (الحد الأدنى {TG_LION_SES_MIN_QTY}):",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_single("🔙 رجوع", f"tg_lion_ses_page:{page}"))


async def tg_lion_ses_handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    flow = context.user_data.get("tg_lion_ses_qty_flow")
    if not isinstance(flow, dict):
        return False
    text = (update.message.text or "").strip().translate(
        str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))
    if not text.isdigit() or not (TG_LION_SES_MIN_QTY <= int(text) <= TG_LION_SES_MAX_QTY):
        await update.message.reply_text(
            f"⚠️ أرسل عدداً صحيحاً من {TG_LION_SES_MIN_QTY} إلى {TG_LION_SES_MAX_QTY}.",
            reply_markup=kb_single("🔙 رجوع", f"tg_lion_ses_page:{flow['page']}"))
        return True
    qty = int(text)
    # نتحقق من استمرار توفر الدولة والسعر قبل عرض التأكيد
    countries, status = await get_tg_lion_countries()
    if status != "ok" or countries is None:
        await update.message.reply_text("⚠️ تعذر تحديث السعر الآن. حاول مجدداً بعد قليل.")
        return True
    country = next((item for item in countries if item["code"] == flow["code"]), None)
    if not country:
        context.user_data.pop("tg_lion_ses_qty_flow", None)
        await update.message.reply_text(
            "⚠️ لم تعد هذه الدولة متاحة.", reply_markup=kb_single("🔢 أرخص الحسابات", "tg_lion_ses_catalog"))
        return True
    context.user_data.pop("tg_lion_ses_qty_flow", None)
    await _show_confirmation(update, context, country, qty, flow["page"])
    return True


async def _show_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE,
                              country: dict, qty: int, page: int, price_changed: bool = False):
    price_cents = country["price_cents"]
    total_cents = price_cents * qty
    context.user_data["tg_lion_ses_confirmation"] = {
        "code": country["code"], "name": country["name"], "qty": qty,
        "price_cents": price_cents, "total_cents": total_cents,
        "page": page, "expires_at": time.time() + 600,
    }
    change_note = "⚠️ تغيّر السعر؛ راجعه ثم أكّد الطلب مجدداً.\n\n" if price_changed else ""
    text = (
        f"{change_note}تأكيد طلب <b>{qty}</b> حساب من <b>{html.escape(country['name'])}</b>\n\n"
        f"💰 السعر للحساب الواحد: {cents_to_money(price_cents):.2f}$\n"
        f"🧾 الإجمالي: <b>{cents_to_money(total_cents):.2f}$</b>\n\n"
        "ادفع من رصيدك أو بالنجوم، ثم يُرسل الطلب إلى قروب الطلبات للتنفيذ اليدوي."
    )
    from telegram_bot.star_pay import pay_buttons
    keyboard = kb_column(
        pay_buttons(update.effective_user.id, "ses", total_cents, f"tg_lion_ses_confirm:{country['code']}:{page}")
        + [("إلغاء الطلب", f"tg_lion_ses_cancel:{page}")])
    reply = update.callback_query.edit_message_text if update.callback_query else update.message.reply_text
    await reply(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)


async def tg_lion_ses_cancel_order(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int):
    context.user_data.pop("tg_lion_ses_confirmation", None)
    context.user_data.pop("tg_lion_ses_qty_flow", None)
    await tg_lion_ses_catalog(update, context, page)


# ==================== التأكيد والدفع ====================
async def tg_lion_ses_confirm_order(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str, page: int):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    if not query:
        return
    config = load_config()
    if not _visible(config):
        context.user_data.pop("tg_lion_ses_confirmation", None)
        await query.answer("هذا القسم مخفي حالياً.", show_alert=True)
        return
    confirmation = context.user_data.get("tg_lion_ses_confirmation")
    if (not confirmation or confirmation.get("code") != code.upper()
            or confirmation.get("page") != page or confirmation.get("expires_at", 0) < time.time()):
        context.user_data.pop("tg_lion_ses_confirmation", None)
        await query.answer("انتهت صلاحية التأكيد. اختر الدولة مجدداً.", show_alert=True)
        return
    await query.answer()
    qty = int(confirmation["qty"])
    countries, status = await get_tg_lion_countries(force_refresh=True)
    if status != "ok" or countries is None:
        await query.edit_message_text("⚠️ تعذر تحديث قائمة الدول. لم يتم خصم أي رصيد؛ حاول مجدداً لاحقاً.")
        return
    country = next((item for item in countries if item["code"] == code.upper()), None)
    if not country:
        context.user_data.pop("tg_lion_ses_confirmation", None)
        await query.edit_message_text("⚠️ لم تعد هذه الدولة متاحة. لم يتم خصم أي رصيد.")
        return
    if country["price_cents"] != confirmation["price_cents"]:
        await _show_confirmation(update, context, country, qty, page, price_changed=True)
        return
    _, purchase_channel = get_configured_purchase_channels()
    if not purchase_channel:
        await query.edit_message_text("⚠️ قروب الطلبات غير مضبوط. لم يتم خصم أي رصيد؛ تواصل مع الإدارة.")
        return
    from telegram_bot.store import TG_LION_ORDER_LOCK
    async with TG_LION_ORDER_LOCK:
        confirmation = context.user_data.get("tg_lion_ses_confirmation")
        if (not confirmation or confirmation.get("code") != code.upper()
                or confirmation.get("page") != page or confirmation.get("expires_at", 0) < time.time()):
            await query.edit_message_text("انتهت صلاحية هذا الطلب أو تم تسجيله مسبقاً.")
            return
        user = update.effective_user
        user_data = get_user(user.id)
        _frozen = get_points_freeze_message(user_data)
        if _frozen:
            await query.edit_message_text(_frozen, parse_mode=ParseMode.HTML)
            return
        total_cents = int(confirmation["total_cents"])
        if spendable_balance_cents(user_data) < total_cents:
            await query.edit_message_text(
                f"❌ رصيدك غير كافٍ. رصيدك: {cents_to_money(spendable_balance_cents(user_data)):.2f}$، "
                f"الإجمالي: {cents_to_money(total_cents):.2f}$",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء الطلب", callback_data=f"tg_lion_ses_cancel:{page}")]]))
            return
        snapshot = {key: (key in user_data, user_data.get(key))
                    for key in ("balance", "admin_received_balance", "spent_balance", "transactions")}
        if not debit_spendable_balance(user_data, total_cents):
            await query.edit_message_text("❌ رصيدك غير كافٍ. لم يتم تسجيل الطلب.")
            return
        add_transaction(user_data, "purchase", cents_to_money(total_cents),
                        f"أرخص الحسابات: {country['name']} ({country['code']}) × {qty}")
        try:
            save_user(user.id, user_data)
        except Exception:
            for key, (existed, value) in snapshot.items():
                if existed: user_data[key] = value
                else: user_data.pop(key, None)
            try: save_user(user.id, user_data)
            except Exception: pass
            await query.edit_message_text("⚠️ تعذر تسجيل الخصم. لم يتم إرسال الطلب؛ حاول مجدداً لاحقاً.")
            return
        order_record = {
            "type": "tg_lion_sessions",
            "country_code": country["code"],
            "country_name": country["name"],
            "user_id": user.id,
            "user_name": user.full_name or "غير معروف",
            "user_username": user.username or "",
            "total": cents_to_money(total_cents),
            "price_cents": country["price_cents"],
            "total_cents": total_cents,
            "quantity": qty,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "status": "pending",
            "description": f"{country['name']} ({country['code']}) × {qty} حساب",
        }
        order_code = save_order_record(order_record)
        username = f"@{user.username}" if user.username else "لا يوجد"
        order_text = (
            "📥 <b>طلب جديد — أرخص الحسابات</b>\n\n"
            f"🧾 رقم الطلب: <code>{order_code}</code>\n"
            f"👤 العضو: {html.escape(user.full_name or 'غير معروف')}\n"
            f"🆔 المعرف: {html.escape(username)} | <code>{user.id}</code>\n"
            f"🌍 الدولة: <b>{html.escape(country['name'])}</b> (<code>{html.escape(country['code'])}</code>)\n"
            f"🔢 العدد المطلوب: <b>{qty}</b>\n"
            f"💵 سعر المزوّد للحساب الواحد: {cents_to_money(country['base_price_cents']):.2f}$\n"
            f"💳 المخصوم من العضو (الإجمالي): {cents_to_money(total_cents):.2f}$\n"
            "📝 الحالة: بانتظار التنفيذ اليدوي\n"
            f"⏰ {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}"
        )
        try:
            await context.bot.send_message(
                chat_id=purchase_channel, text=order_text, parse_mode=ParseMode.HTML,
                reply_markup=kb_single("✅ اكتمل الطلب", f"complete_order:{order_code}"))
        except Exception:
            for key, (existed, value) in snapshot.items():
                if existed: user_data[key] = value
                else: user_data.pop(key, None)
            try: save_user(user.id, user_data)
            except Exception: pass
            delete_order_record(order_code)
            logger.warning("TG-Lion sessions order receipt delivery failed")
            await query.edit_message_text("⚠️ تعذر إرسال الطلب إلى قروب الطلبات؛ أُعيد الرصيد إن أمكن. حاول مجدداً لاحقاً.")
            return
        context.user_data.pop("tg_lion_ses_confirmation", None)
        await query.edit_message_text(
            f"✅ تم تسجيل طلبك وإرساله إلى قروب الطلبات.\n\n"
            f"🧾 رقم الطلب: <code>{order_code}</code>\n"
            f"🌍 الدولة: <b>{html.escape(country['name'])}</b>\n"
            f"🔢 العدد: <b>{qty}</b>\n"
            f"💰 المخصوم: <b>{cents_to_money(total_cents):.2f}$</b>\n"
            "سيتم تنفيذ الطلب يدوياً من الإدارة.",
            parse_mode=ParseMode.HTML)


# ==================== تبديل الظهور (owner) ====================
async def toggle_tg_lion_sessions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫", show_alert=True)
        return
    config = load_config()
    visible = not _visible(config)
    config["tg_lion_sessions_visible"] = visible
    save_config(config)
    await query.answer("✅ تم إظهار القسم." if visible else "✅ تم إخفاء القسم.")
    from telegram_bot.store import owner_store_section
    await owner_store_section(update, context)


__all__ = [name for name in globals() if not name.startswith("__")]
