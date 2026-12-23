"""أرخص الأرقام: أسعار ثابتة، أقل طلب 5، والتنفيذ يدوي عبر قروب الطلبات."""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from telegram_bot.core import *
from telegram_bot.store import tg_lion_country_flag, _tg_lion_undo_debit

# أسعار المزوّد قبل الربح (ثابتة، منقولة من الصفحة الأولى في TG-Lion بتاريخ 2026-12-23).
SESSION_PRICES = [
    ("BD", "0.17"),
    ("SA", "0.38"),
    ("RU", "0.64"),
    ("IT", "0.4"),
    ("MX", "0.18"),
    ("KZ", "0.44"),
    ("US", "0.17"),
    ("EG", "0.18"),
    ("IQ", "0.52"),
    ("TR", "0.34"),
    ("VE", "0.32"),
    ("CO", "0.17"),
    ("FR", "0.36"),
    ("AR", "0.28"),
    ("NL", "0.36"),
    ("GB", "0.22"),
    ("TH", "0.22"),
    ("ES", "0.48"),
    ("TN", "0.28"),
    ("MA", "0.17"),
    ("IN", "0.17"),
    ("VN", "0.3"),
    ("AE", "0.6"),
    ("PE", "0.34"),
    ("TZ", "0.17"),
    ("GT", "0.38"),
    ("ID", "0.17"),
    ("KH", "0.28"),
    ("SD", "0.18"),
    ("SZ", "0.24"),
    ("NG", "0.17"),
    ("IL", "0.3"),
    ("PH", "0.18"),
    ("RO", "0.48"),
    ("ET", "0.17"),
    ("NI", "0.4"),
    ("PY", "0.34"),
    ("NP", "0.17"),
    ("CA", "0.17"),
    ("PL", "0.22"),
    ("KE", "0.18"),
    ("MM", "0.17"),
    ("BO", "0.36"),
    ("CR", "0.26"),
    ("JP", "0.32"),
    ("CL", "0.17"),
    ("CU", "0.24"),
    ("PA", "0.34"),
    ("OM", "0.52"),
    ("TD", "0.26"),
    ("DZ", "0.18"),
    ("SG", "1"),
    ("DE", "0.48"),
    ("BR", "0.22"),
    ("DJ", "0.32"),
    ("DO", "0.26"),
    ("HT", "0.4"),
    ("ZA", "0.2"),
    ("CF", "0.18"),
    ("MG", "0.22"),
]
PAGE_SIZE = 48          # الصفحة 1 = القائمة الأولى، الصفحة 2 = الباقي
MIN_QTY = 5
# الربح على كل حساب: 5 سنت إذا سعر المزوّد 1$ أو أقل، و5% إذا أكثر من 1$
FLAT_PROFIT_CENTS = 5
PERCENT_PROFIT = 5
PERCENT_PROFIT_THRESHOLD_CENTS = 100
_HIDDEN = "هذا القسم مخفي حالياً."
_EXPIRED = "انتهت صلاحية الطلب. اختر الدولة مجدداً."


def _visible(config: dict = None) -> bool:
    return (config or load_config()).get("tg_lion_sessions_visible", True)


def _price_cents(code: str):
    price = dict(SESSION_PRICES).get(code)
    if price is None:
        return None
    base = money_to_cents(price)
    if base > PERCENT_PROFIT_THRESHOLD_CENTS:
        return base + (base * PERCENT_PROFIT + 50) // 100   # تقريب لأقرب سنت
    return base + FLAT_PROFIT_CENTS


def _clear(context):
    for key in ("tg_lion_ses_confirmation", "tg_lion_ses_qty_flow", "tg_lion_ses_search_page"):
        context.user_data.pop(key, None)


async def tg_lion_ses_catalog(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0):
    if not await check_forced_channel(update, context):
        return
    _clear(context)
    query = update.callback_query
    if not query:
        return
    if not _visible():
        await query.answer(_HIDDEN, show_alert=True)
        return
    await query.answer()
    pages = (len(SESSION_PRICES) + PAGE_SIZE - 1) // PAGE_SIZE
    page = min(max(page, 0), pages - 1)
    buttons = [InlineKeyboardButton(f"{tg_lion_country_flag(code)} {code} {_price_cents(code) / 100:.2f}$",
                                    callback_data=f"tg_lion_ses_country:{code}:{page}")
               for code, _ in SESSION_PRICES[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    if pages > 1:
        rows.append([InlineKeyboardButton(f"[{n + 1}]" if n == page else str(n + 1),
                                          callback_data=f"tg_lion_ses_page:{n}")
                     for n in range(pages)])
    rows.append([InlineKeyboardButton("🔙 رجوع", callback_data="tg_lion_type_menu")])
    try:
        await query.edit_message_text(
            "📋 <b>أرخص الأرقام</b>\n\nاختر الدولة:",
            parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))
    except Exception as exc:
        if "not modified" not in str(exc).lower():
            raise


async def tg_lion_ses_type_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await tg_lion_ses_catalog(update, context)


async def tg_lion_ses_country_menu(update, context, code: str, page: int):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    code = code.upper()
    cents = _price_cents(code)
    if not _visible() or cents is None:
        await query.answer(_HIDDEN if cents is not None else "هذه الدولة غير متاحة.", show_alert=True)
        return
    await query.answer()
    _clear(context)
    context.user_data["tg_lion_ses_qty_flow"] = {
        "code": code, "page": page, "expires_at": time.time() + 600}
    await query.edit_message_text(
        f"{tg_lion_country_flag(code)} <b>{code}</b> — سعر الحساب: <b>{cents / 100:.2f}$</b>\n\n"
        f"أرسل عدد الحسابات التي تريدها (أقل عدد {MIN_QTY}).",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_column([("إلغاء الطلب", f"tg_lion_ses_cancel:{page}")]))


async def tg_lion_ses_handle_text(update, context) -> bool:
    flow = context.user_data.get("tg_lion_ses_qty_flow")
    if not flow or flow["expires_at"] < time.time() or not _visible():
        context.user_data.pop("tg_lion_ses_qty_flow", None)
        return False
    message = update.effective_message
    text = (message.text or "").strip()
    cancel = [("إلغاء الطلب", f"tg_lion_ses_cancel:{flow['page']}")]
    if not text.isdecimal() or len(text) > 5:
        await message.reply_text("⚠️ أرسل رقماً صحيحاً فقط.", reply_markup=kb_column(cancel))
        return True
    qty = int(text)
    if qty < MIN_QTY:
        await message.reply_text(f"❌ لا يمكنك الشراء أقل من {MIN_QTY}. أرسل عدداً آخر.",
                                 reply_markup=kb_column(cancel))
        return True
    code, page = flow["code"], flow["page"]
    total = _price_cents(code) * qty
    context.user_data.pop("tg_lion_ses_qty_flow", None)
    context.user_data["tg_lion_ses_confirmation"] = {
        "code": code, "page": page, "qty": qty, "total_cents": total,
        "expires_at": time.time() + 600}
    from telegram_bot.star_pay import pay_buttons
    buttons = pay_buttons(update.effective_user.id, "ses", total,
                          f"tg_lion_ses_confirm:{code}:{page}")
    note = "" if buttons else "\n\n❌ رصيدك غير كافٍ."
    await message.reply_text(
        f"تأكيد الطلب\n\n{tg_lion_country_flag(code)} الدولة: <b>{code}</b>\n"
        f"🔢 العدد: <b>{qty}</b>\n💰 الإجمالي: <b>{total / 100:.2f}$</b>{note}",
        parse_mode=ParseMode.HTML, reply_markup=kb_column(buttons + cancel))
    return True


# أزرار البحث القديمة في الرسائل السابقة
async def tg_lion_ses_search_start(update, context, page: int):
    await tg_lion_ses_catalog(update, context, page)


async def tg_lion_ses_search_cancel(update, context, page: int):
    await tg_lion_ses_catalog(update, context, page)


async def tg_lion_ses_search_country_input(update, context):
    context.user_data.pop("tg_lion_ses_search_page", None)


async def tg_lion_ses_cancel_order(update, context, page: int):
    await tg_lion_ses_catalog(update, context, page)


async def tg_lion_ses_confirm_order(update, context, code: str, page: int):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    if not query:
        return
    if not _visible():
        _clear(context)
        await query.answer(_HIDDEN, show_alert=True)
        return
    await query.answer()
    _, channel = get_configured_purchase_channels()
    if not channel:
        await query.edit_message_text("⚠️ قروب الطلبات غير مضبوط. لم يتم خصم أي رصيد.")
        return
    code = code.upper()
    async with TG_LION_ORDER_LOCK:
        flow = context.user_data.get("tg_lion_ses_confirmation")
        if (not flow or flow["code"] != code or flow["expires_at"] < time.time()
                or flow["total_cents"] != (_price_cents(code) or 0) * flow["qty"]):
            await query.edit_message_text(_EXPIRED)
            return
        user = update.effective_user
        user_data = get_user(user.id)
        frozen = get_points_freeze_message(user_data)
        if frozen:
            await query.edit_message_text(frozen, parse_mode=ParseMode.HTML)
            return
        restriction = get_any_restriction_message(user_data)
        if restriction:
            await query.edit_message_text(restriction, parse_mode=ParseMode.HTML)
            return
        total, qty = flow["total_cents"], flow["qty"]
        regular_before = money_to_cents(user_data.get("balance", 0))
        admin_before = money_to_cents(user_data.get("admin_received_balance", 0))
        if spendable_balance_cents(user_data) < total or not debit_spendable_balance(user_data, total):
            await query.edit_message_text(
                "❌ رصيدك غير كافٍ. لم يتم تسجيل الطلب.",
                reply_markup=kb_column([("🔙 رجوع", f"tg_lion_ses_cancel:{page}")]))
            return
        regular = regular_before - money_to_cents(user_data.get("balance", 0))
        admin = admin_before - money_to_cents(user_data.get("admin_received_balance", 0))
        add_transaction(user_data, "purchase", cents_to_money(total),
                        f"أرخص الأرقام: {code} × {qty}")
        entry = dict(user_data["transactions"][-1])
        try:
            save_user(user.id, user_data)
        except Exception:
            logger.exception("Sessions debit could not be saved")
            _tg_lion_undo_debit(user.id, total, regular, admin, entry)
            await query.edit_message_text("⚠️ تعذر تسجيل الخصم. حاول مجدداً لاحقاً.")
            return
        order_code = save_order_record({
            "type": "tg_lion_ses", "country_code": code, "country_name": code,
            "user_id": user.id, "user_name": user.full_name or "غير معروف",
            "user_username": user.username or "", "total": cents_to_money(total),
            "price_cents": total, "regular_cents": regular, "admin_cents": admin,
            "quantity": qty, "created_at": datetime.now(timezone.utc).isoformat(),
            "status": "pending", "description": f"{code} × {qty}",
        })
        username = f"@{user.username}" if user.username else "لا يوجد"
        receipt = (
            "📥 <b>طلب جديد — أرخص الأرقام</b>\n\n"
            f"🧾 رقم الطلب: <code>{order_code}</code>\n"
            f"👤 العضو: {html.escape(user.full_name or 'غير معروف')}\n"
            f"🆔 المعرف: {html.escape(username)} | <code>{user.id}</code>\n"
            f"{tg_lion_country_flag(code)} الدولة: <b>{code}</b>\n"
            f"🔢 العدد: <b>{qty}</b>\n"
            f"💵 سعر الحساب: {_price_cents(code) / 100:.2f}$\n"
            f"💳 المخصوم من العضو: {total / 100:.2f}$\n"
            f"⏰ {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
        try:
            await context.bot.send_message(
                chat_id=channel, text=receipt, parse_mode=ParseMode.HTML,
                reply_markup=kb_column([
                    ("✅ اكتمل الطلب", f"complete_order:{order_code}"),
                    ("❌ رفض وإرجاع المبلغ", f"reject_order:{order_code}"),
                ]))
        except Exception as exc:
            _tg_lion_undo_debit(user.id, total, regular, admin, entry)
            delete_order_record(order_code)
            logger.warning("Sessions order receipt failed (%s)", type(exc).__name__)
            await query.edit_message_text("⚠️ تعذر إرسال الطلب؛ أُعيد الرصيد إن أمكن. حاول لاحقاً.")
            return
        context.user_data.pop("tg_lion_ses_confirmation", None)
        await query.edit_message_text(
            f"✅ تم تسجيل طلبك.\n\n🧾 رقم الطلب: <code>{order_code}</code>\n"
            f"🌍 {code} × {qty}\n💰 المخصوم: <b>{total / 100:.2f}$</b>",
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
