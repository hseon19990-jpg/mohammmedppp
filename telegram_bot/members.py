"""Member-facing menus, account workflows, and leave checks."""

from telegram_bot.core import *
from telegram_bot.invite_sup import invsup_notify_first_sale


# ==================== MAIN MENU ====================
async def main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await maintenance_access_allowed(update):
        return
    if not await check_forced_channel(update, context):
        return
    clear_edit_state(context)
    if str(context.user_data.get("state", "")).startswith("sbuy_"):
        context.user_data.pop("state", None)
    context.user_data.pop("task_flow", None)
    context.user_data.pop("smm_flow", None)
    SESSIONS.pop(update.effective_user.id, None)
    save_sessions()
    user = update.effective_user
    uid = user.id
    user_data = get_user(uid)
    ban_msg = get_active_ban_message(user_data)
    restriction_msg = get_active_restriction_message(user_data)
    prefix = ""
    if ban_msg:
        prefix = ban_msg + "\n\n"
    elif restriction_msg:
        prefix = restriction_msg + "\n\n"

    prices_old = get_tier_prices("old")
    prices_new = get_tier_prices("new")
    welcome_text = t(uid, "welcome",
                     old_price=prices_old["tier_3"],
                     new_price=prices_new["tier_3"])

    buttons = [
        [(t(uid, "btn_ask_ai"), "ask_ai")],   # زر الذكاء الاصطناعي وحده في أعلى القائمة
        (t(uid, "btn_sell_email"), "sell_email_menu"),
        (t(uid, "btn_gifts"), "gifts_menu"),
        (t(uid, "btn_stars_trade"), "stars_trade_menu"),
        # إكمال مهام + شحن نقاط جنباً إلى جنب في صف واحد
        [(t(uid, "btn_tasks"), "tasks_menu"), (t(uid, "btn_topup"), "tasks_topup")],
        (t(uid, "btn_my_accounts"), "my_accounts"),
        (t(uid, "btn_top_sellers"), "top_sellers"),
        (t(uid, "btn_tutorials"), "tutorials"),
        (t(uid, "btn_store"), "withdraw_store"),
        ("📱 الأرقام", "tg_lion_type_menu"),
        ("🚀 رشق التطبيقات", "smm_all_menu"),
        (t(uid, "btn_referral"), "referral_menu"),
        (t(uid, "btn_language"), "language_menu"),
    ]
    if not is_admin(uid) and uid != OWNER_ID:
        buttons.append(("🙋 التطوع لأصبح أدمن", "volunteer_menu"))
    from telegram_bot.invite_sup import is_invite_sup
    if is_invite_sup(uid):
        buttons.append(("🔗 رابط المشرفين", "invsup_panel"))
    elif uid != OWNER_ID:
        buttons.append(("🔝 الترقي لمشرف دعوات", "invsup_promo"))
    if is_admin(uid):
        buttons.append((t(uid, "btn_admin"), "admin_panel"))
    if uid == OWNER_ID:
        buttons.append((t(uid, "btn_owner"), "owner_panel"))

    text = prefix + welcome_text
    if update.callback_query:
        try:
            await update.callback_query.edit_message_text(
                text, parse_mode=ParseMode.HTML,
                reply_markup=member_menu_keyboard(buttons))
        except Exception:
            await update.callback_query.message.reply_text(
                text, parse_mode=ParseMode.HTML,
                reply_markup=member_menu_keyboard(buttons))
    else:
        await update.message.reply_text(
            text, parse_mode=ParseMode.HTML,
            reply_markup=member_menu_keyboard(buttons))


# ==================== SUB MENUS ====================
async def sell_email_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """قسم «بيع الإيميل»: بيع قديم + بيع جديد + استئناف الطلب السابق + تعديل الحسابات."""
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    uid = query.from_user.id
    clear_edit_state(context)
    buttons = [
        (t(uid, "btn_sell_old"), "add_account"),
        (t(uid, "btn_sell_new"), "sell_new_email"),
    ]
    pending_sell = get_pending_sell_sessions(uid)
    if pending_sell:
        buttons.append([(t(uid, "btn_resume_sell", n=len(pending_sell)), "resume_sell_new")])
    buttons.append([(t(uid, "btn_edit_accounts"), "edit_my_accounts")])
    buttons.append([(t(uid, "main_menu"), "main_menu")])
    await _safe_edit(query, t(uid, "sell_menu_title"), parse_mode=ParseMode.HTML,
                     reply_markup=kb_vertical(buttons))


# ==================== بيع وشراء النجوم ====================
STARS_SELL_OPTIONS = (1, 3, 5, 10, 100, 200, 300, 400)
STARS_SELL_MAX = 10000  # أقصى عدد في الفاتورة الواحدة
STARS_SELL_STATE = "stars_sell_amount"


async def stars_trade_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    await _safe_edit(query, t(uid, "stars_menu_title"), parse_mode=ParseMode.HTML,
                     reply_markup=kb_vertical([
                         (t(uid, "btn_stars_sell"), "stars_sell"),
                         (t(uid, "btn_stars_buy"), "stars_buy"),
                         (t(uid, "btn_stars_prices"), "stars_prices"),
                         (t(uid, "main_menu"), "main_menu"),
                     ]))


async def stars_trade_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    data = query.data
    if data == "stars_prices":
        text = t(uid, "stars_prices_title")
        buttons = [
            (t(uid, "btn_stars_price_sell"), "stars_price:sell"),
            (t(uid, "btn_stars_price_buy"), "stars_price:buy"),
            (t(uid, "btn_stars_back"), "stars_trade_menu"),
        ]
    elif data.startswith("stars_price:"):
        kind = data.split(":", 1)[1]
        if kind == "sell":  # سعر البيع ثابت: 100 نجمة = 1$
            text = t(uid, "stars_price_sell", unit=100, price="1.00")
        elif kind == "buy":
            from telegram_bot.stars_buy import buy_prices_text
            text = await buy_prices_text()
        else:
            return
        buttons = [(t(uid, "btn_stars_back"), "stars_prices")]
    elif data == "stars_sell":
        text = t(uid, "stars_sell_choose")
        options = [(f"⭐ {n}", f"stars_sell:{n}") for n in STARS_SELL_OPTIONS]
        buttons = [options[i:i + 2] for i in range(0, len(options), 2)]
        buttons.append([(t(uid, "btn_stars_custom"), "stars_sell_custom")])
        buttons.append((t(uid, "btn_stars_withdraw"), "stars_withdraw"))
        buttons.append((t(uid, "btn_stars_back"), "stars_trade_menu"))
    elif data in ("stars_withdraw", "stars_withdraw:usdt"):
        # قسم سحب خاص بالنجوم: ماستر و USDT فقط
        clear_pending_input(context, uid)
        context.user_data["from_stars"] = True
        restriction = get_any_restriction_message(get_user(uid))
        if restriction:
            text, buttons = restriction, []
        elif data == "stars_withdraw":
            text = t(uid, "stars_withdraw_choose",
                     balance=f"{spendable_balance_cents(get_user(uid)) / 100:.2f}")
            buttons = []
            if get_active_crypto_withdrawals():
                buttons.append(("💵 USDT", "stars_withdraw:usdt"))
            # ماستر وآسيا وأثير (المتاح منها فقط)
            buttons += [(f"{i['emoji']} {i['name']}", f"master_pick:{k}")
                        for k, i in get_active_master_balance_config().items()]
            buttons.append(("🚀 رشق التطبيقات", "smm_all_menu"))
        else:
            text = t(uid, "stars_withdraw_network")
            buttons = [(f"{i['emoji']} {i['name']} | ${i['min']:.2f} | +${i['fee']:.2f}", f"crypto_pick:{k}")
                       for k, i in get_active_crypto_withdrawals().items() if i["symbol"] == "USDT"]
        buttons.append((t(uid, "btn_stars_back"),
                        "stars_withdraw" if data.endswith("usdt") else "stars_sell"))
    elif data == "stars_sell_custom":
        clear_pending_input(context, uid)
        context.user_data["state"] = STARS_SELL_STATE
        text = t(uid, "stars_sell_ask_amount", max=STARS_SELL_MAX)
        buttons = [(t(uid, "btn_stars_back"), "stars_sell")]
    elif data.startswith("stars_sell:"):
        raw = data.split(":", 1)[1]
        if raw.isdigit() and int(raw) in STARS_SELL_OPTIONS:
            await _send_stars_sell_invoice(update, context, int(raw))
        return
    else:
        return
    await _safe_edit(query, text, parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


def _stars_sell_cents(stars: int) -> int:
    """ما يحصل عليه العضو بالسنت: كل نجمة = سنت واحد (ثابت)."""
    return int(stars)


def _parse_stars_sell_payload(payload: str):
    """stsell:<uid>:<stars>:<cents> → (uid, stars, cents) أو None."""
    parts = str(payload or "").split(":")
    if len(parts) != 4 or parts[0] != "stsell" or not all(x.isdigit() for x in parts[1:]):
        return None
    return int(parts[1]), int(parts[2]), int(parts[3])


async def _send_stars_sell_invoice(update: Update, context: ContextTypes.DEFAULT_TYPE, stars: int):
    from telegram import LabeledPrice
    uid = update.effective_user.id
    chat_id = update.effective_chat.id
    restriction = get_any_restriction_message(get_user(uid))
    if restriction:
        await context.bot.send_message(chat_id, restriction, parse_mode=ParseMode.HTML)
        return
    cents = _stars_sell_cents(stars)
    try:
        await context.bot.send_invoice(
            chat_id=chat_id,
            title=t(uid, "stars_invoice_title", stars=stars),
            description=t(uid, "stars_invoice_desc", stars=stars, amount=f"{cents / 100:.2f}"),
            payload=f"stsell:{uid}:{stars}:{cents}",
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(f"⭐ {stars}", stars)],
        )
    except Exception:
        logger.exception("Failed to send stars sell invoice")
        await context.bot.send_message(chat_id, t(uid, "stars_invoice_failed"))


async def handle_stars_sell_text(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    """العدد الذي يكتبه البائع بنفسه (تُقبل الأرقام العربية أيضاً)."""
    uid = update.effective_user.id
    raw = text.strip()
    if not (raw.isdecimal() and len(raw) <= 6 and 1 <= int(raw) <= STARS_SELL_MAX):
        await update.message.reply_text(
            t(uid, "stars_sell_bad_amount", max=STARS_SELL_MAX),
            reply_markup=kb_vertical([(t(uid, "btn_stars_back"), "stars_sell")]))
        return
    context.user_data["state"] = "main_menu"
    await _send_stars_sell_invoice(update, context, int(raw))


async def stars_sell_precheckout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.pre_checkout_query
    parsed = _parse_stars_sell_payload(query.invoice_payload)
    uid = query.from_user.id
    ok = bool(
        parsed
        and parsed[0] == uid
        and 1 <= parsed[1] <= STARS_SELL_MAX
        and query.currency == "XTR"
        and int(query.total_amount) == parsed[1]
        and parsed[2] == _stars_sell_cents(parsed[1])
        and not get_any_restriction_message(get_user(uid))
    )
    if ok:
        await query.answer(ok=True)
    else:
        await query.answer(ok=False, error_message=t(uid, "stars_invoice_expired"))


async def stars_sell_paid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from telegram_bot import tasks
    payment = update.message.successful_payment
    parsed = _parse_stars_sell_payload(payment.invoice_payload)
    uid = update.effective_user.id
    if not parsed or parsed[0] != uid or payment.currency != "XTR" or int(payment.total_amount) != parsed[1]:
        logger.warning("Unexpected stars sell payment for user %s", uid)
        return
    _, stars, cents = parsed
    charge_id = str(payment.telegram_payment_charge_id)
    user_data = get_user(uid)
    seen = [str(x) for x in (user_data.get("topup_charge_ids") or [])]
    if charge_id in seen:
        return  # دفعة مكررة: لا تُضاف مرتين
    user_data["topup_charge_ids"] = (seen + [charge_id])[-300:]
    tasks._apply_credit(user_data, cents, f"Sold {stars} stars")
    save_user(uid, user_data)
    try:
        from telegram_bot.referral_guard import record_topup_payment
        record_topup_payment(uid, charge_id, stars)          # ليظهر في «إرجاع النجوم»
    except Exception:
        logger.exception("Could not record stars sale for refunds")
    await update.message.reply_text(
        t(uid, "stars_sell_done", stars=stars, amount=f"{cents / 100:.2f}"), parse_mode=ParseMode.HTML)
    try:
        await context.bot.send_message(
            OWNER_ID, f"⭐ بيع نجوم\n🆔 {uid}\nالعدد: {stars}\nأُضيف: ${cents / 100:.2f}\nرقم العملية: {charge_id}")
    except Exception:
        pass


async def gifts_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """قسم «الهدايا»: أموالي + سجل المعاملات + الهدية اليومية + الإيميلات المرفوضة."""
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    uid = query.from_user.id
    buttons = [
        (t(uid, "btn_wallet"), "my_wallet"),
        (t(uid, "btn_transactions"), "my_transactions"),
    ]
    if get_daily_gift_config()["enabled"]:
        buttons.append((t(uid, "btn_daily_gift"), "daily_gift_view"))
    buttons.append((t(uid, "btn_rejected"), "rejected_emails"))
    # الصف الأخير فردي (زر الرجوع) فيبقى كاملاً
    buttons.append([(t(uid, "main_menu"), "main_menu")])
    await _safe_edit(query, t(uid, "gifts_menu_title"), parse_mode=ParseMode.HTML,
                     reply_markup=kb_vertical(buttons))


# ==================== DAILY GIFT VIEW ====================
async def daily_gift_view(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    uid = query.from_user.id
    gift = get_daily_gift_config()
    if not gift["enabled"]:
        await query.edit_message_text(
            "🎁 الهدية اليومية غير مفعلة حالياً.",
            reply_markup=kb_single("🔙 القائمة الرئيسية", "main_menu"))
        return
    user_data = get_user(uid)
    progress = check_and_reset_daily_gift_progress(user_data)
    save_user(uid, user_data)
    count = int(progress.get("count", 0))
    claimed = progress.get("claimed", False)
    required = gift["emails_required"]
    reward = gift["reward"]
    remaining = max(0, required - count)

    if claimed:
        text = (f"🎁 <b>الهدية اليومية</b>\n\n"
                f"✅ <b>حصلت على هدية اليوم!</b>\n"
                f"💰 المكافأة: <b>${reward:.2f}</b>\n\n"
                f"📌 تتجدد الهدية تلقائياً في اليوم التالي.")
    else:
        progress_pct = int(count * 100 / required) if required > 0 else 0
        text = (f"🎁 <b>الهدية اليومية</b>\n\n"
                f"📧 <b>الهدف:</b> أكمل <b>{required}</b> إيميل\n"
                f"✅ <b>أكملت اليوم:</b> <b>{count}</b> إيميل\n"
                f"⏳ <b>المتبقي:</b> <b>{remaining}</b> إيميل\n"
                f"💰 <b>المكافأة:</b> <b>${reward:.2f}</b>\n\n"
                f"📊 التقدم: {progress_pct}%\n\n"
                f"<i>يُحتسب التقدم فقط بعد تحويل نقاط كل إيميل إلى رصيدك.</i>")

    await query.edit_message_text(text, parse_mode=ParseMode.HTML,
                                  reply_markup=kb_single("🔙 القائمة الرئيسية", "main_menu"))


# ==================== LANGUAGE MENU ====================
async def language_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    text = t(uid, "choose_language")
    buttons = [
        ("🇮🇶 العربية", "set_language:ar"),
        ("🇬🇧 English", "set_language:en"),
        ("🇷🇺 Русский", "set_language:ru"),
        (t(uid, "main_menu"), "main_menu"),
    ]
    await query.edit_message_text(text, parse_mode=ParseMode.HTML,
                                  reply_markup=kb_vertical(buttons))


async def set_language_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    parts = query.data.split(":", 1)
    lang = parts[1] if len(parts) > 1 else "ar"
    set_user_language(uid, lang)
    await query.answer(t(uid, "language_set"), show_alert=True)
    await main_menu(update, context)


# ==================== TOP SELLERS ====================
async def top_sellers_view(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    uid = query.from_user.id
    top = compute_top_sellers(limit=10)
    back_btn = (("🔙 إعدادات المالك", "owner_panel") if (
        uid == OWNER_ID and query.data == "top_sellers_owner"
    ) else (t(uid, "main_menu"), "main_menu"))
    if not top:
        await query.edit_message_text(
            t(uid, "top_sellers_empty"),
            reply_markup=kb_vertical([back_btn]))
        return
    lines = [t(uid, "top_sellers_title"), ""]
    for idx, item in enumerate(top, 1):
        lines.append(t(uid, "top_sellers_item",
                       idx=idx, uid=item['user_id'], count=item['total']))
    await query.edit_message_text(
        "\n".join(lines), parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([back_btn]))


# ==================== TRANSACTIONS ====================
async def my_transactions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    uid = query.from_user.id
    user_data = get_user(uid)
    transactions = user_data.get("transactions", [])
    if not transactions:
        await query.edit_message_text(t(uid, "transactions_empty"),
                                      reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    kind_icons = {"credit": "➕", "debit": "➖", "hold": "🔒", "release": "🔓",
                  "referral": "🎁", "purchase": "🛒", "admin_bonus": "🛠",
                  "admin_bonus_pending": "⏳", "admin_bonus_release": "✅",
                  "approved_rejection": "❌", "admin_bonus_reversal": "↩️",
                  "crypto_withdraw": "💎", "refund": "↩️"}
    lines = [t(uid, "transactions_title"), ""]
    for tx in transactions[-20:][::-1]:
        icon = kind_icons.get(tx.get("kind", ""), "•")
        amount = float(tx.get("amount", 0))
        when = tx.get("at", "")[:19].replace("T", " ")
        note = tg_html_escape(tx.get("note", ""))[:40]
        email = tg_html_escape(tx.get("email", ""))[:30]
        detail = f" — {note}" if note else ""
        email_part = f"\n   📧 <code>{email}</code>" if email else ""
        lines.append(f"{icon} <b>${amount:.2f}</b>{detail}{email_part}\n   🕐 <code>{when}</code>")
    await query.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML,
                                  reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))


# ==================== MY ACCOUNTS ====================
async def my_accounts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    uid = query.from_user.id
    user_data = get_user(uid)
    approved = sort_records_newest_first(user_data.get("approved_accounts", []) or [])
    pending = sort_records_oldest_first(user_data.get("pending_requests", []) or [])
    rejected = [r for r in sort_records_newest_first(user_data.get("rejected_requests", []) or [])
                if not r.get("superseded")]
    if not approved and not pending and not rejected:
        await query.edit_message_text(t(uid, "accounts_empty"),
                                      reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    msg = t(uid, "accounts_title") + "\n\n"
    if approved:
        msg += t(uid, "accounts_approved_header") + "\n"
        for idx, acc in enumerate(approved, 1):
            leave_status = ""
            if acc.get("rejected_at_24h"):
                leave_status = t(uid, "accounts_leave_rejected")
            elif acc.get("approved_with_leave", False) and not acc.get("leave_confirmed", False):
                leave_status = t(uid, "accounts_leave_hold")
            elif acc.get("approved_with_leave", False) and acc.get("leave_confirmed", False):
                leave_status = t(uid, "accounts_leave_done")
            msg += f"  {idx}. 📧 `{acc.get('email', '')}` ✅{leave_status}\n"
        msg += "\n"
    if pending:
        msg += t(uid, "accounts_pending_header") + "\n"
        for idx, req in enumerate(pending, 1):
            msg += f"  {idx}. 📧 `{req.get('email', '')}` ⏳\n"
        msg += "\n"
    if rejected:
        msg += t(uid, "accounts_rejected_header") + "\n"
        for idx, rej in enumerate(rejected, 1):
            if rej.get("imap_auto_rejected"):
                continue
            reason = rej.get('reject_reason', 'unknown')
            reason_text = REJECT_REASON_LABELS.get(reason, reason)
            msg += f"  {idx}. 📧 `{rej.get('email', '')}` ❌ - {reason_text}\n"
        msg += "\n"
    await query.edit_message_text(msg, parse_mode=ParseMode.MARKDOWN,
                                  reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))


# ==================== REJECTED EMAILS ====================
async def view_member_rejected_emails(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    uid = query.from_user.id
    user_data = get_user(uid)
    rejected = sort_records_newest_first(user_data.get("rejected_requests", []) or [])
    rejected = [r for r in rejected if is_visible_rejected(r)]
    if not rejected and not any(r.get("imap_auto_rejected") or r.get("superseded")
                                for r in user_data.get("rejected_requests", []) or []):
        rejected = [{"email": email, "reject_reason": "unknown"}
                    for email in (user_data.get("rejected_emails", []) or [])]
    if not rejected:
        await query.edit_message_text(t(uid, "rejected_empty"),
                                      reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    reason_map = {
        "email": "الإيميل غير صحيح", "password": "كلمة المرور غير صحيحة",
        "totp": "رمز المصادقة غير صحيح", "app_pass": "كلمة مرور التطبيق غير صحيحة",
        "phone": "يحتاج رقم هاتف", "other": "سبب آخر", "custom": "سبب مخصص",
        "unknown": "غير معروف", "imap_failed_24h": "فشل الفحص الثاني (24 ساعة)",
    }
    lines = [t(uid, "rejected_title"), ""]
    for index, request in enumerate(rejected, 1):
        email = tg_html_escape(str(request.get("email", "غير معروف")))
        password = tg_html_escape(str(request.get("password", "") or "")) or "❌"
        totp = tg_html_escape(str(request.get("totp", "") or "")) or "❌"
        app_pass = tg_html_escape(str(request.get("app_pass", "") or "")) or "❌"
        reason = request.get("reject_reason", "unknown")
        reason_text = request.get("reject_reason_text") or reason_map.get(reason, str(reason))
        lines.append(f"{index}. 📧 <code>{email}</code>")
        lines.append(f"   🔑 {password}")
        lines.append(f"   🔐 {totp}")
        lines.append(f"   🗝 {app_pass}")
        lines.append(f"   📝 {tg_html_escape(str(reason_text))}")
        if index < len(rejected):
            lines.append("")
    await query.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML,
                                  reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))


# ==================== EDIT MY ACCOUNTS ====================
# إصلاحات: (1) الأزرار تعتمد على توكن ثابت للحساب بدل رقم الترتيب الذي يتغيّر عند معالجة المشرفين
# لحسابات أخرى (كان يسبب تعديل حساب خاطئ)، (2) تنظيف كل حالات الإدخال القديمة التي كانت تلتقط
# النص قبل معالج التعديل، (3) تحقق من صحة القيم، (4) تحديث has_totp/has_app_pass والسعر عند الإضافة.
_EDIT_STALE_KEYS = (
    "mode", "store_action", "buy_flow", "crypto_withdraw", "master_balance",
    "mm_flow", "tg_lion_search_page", "ai_notes_step", "ai_key_step", "api_add_step",
    "contest_build_step", "contest_build", "sell_new_email", "account_type",
    "admin_approval_step", "admin_completing_uid", "admin_completing_index",
    "admin_completing_token", "approval_step", "approval_uid", "approval_index",
    "approval_token", "approval_data", "reject_uid", "reject_index", "reject_reason",
    "deduct_uid", "deduct_token", "give_uid", "give_index",
    "reject_approved_uid", "reject_approved_token", "pending_video_type", "setting_tier",
)


def _edit_field_names(uid: int) -> dict:
    return {
        "password": t(uid, "edit_field_password"),
        "totp": t(uid, "edit_field_totp"),
        "app_pass": t(uid, "edit_field_app_pass"),
    }


def _edit_tier_amount(request: dict) -> float:
    prices = get_tier_prices(request.get("account_type", "old"))
    if request.get("has_totp") and request.get("has_app_pass"):
        return float(prices["tier_3"])
    if request.get("has_totp"):
        return float(prices["tier_2"])
    return float(prices["tier_1"])


async def edit_my_accounts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    clear_edit_state(context)
    query = update.callback_query
    uid = query.from_user.id
    user_data = get_user(uid)
    pending = user_data.get("pending_requests", [])
    if not pending:
        await query.edit_message_text(t(uid, "edit_empty"),
                                      reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    buttons = []
    for req in pending:
        buttons.append((f"✏️ {req.get('email', '')}",
                        f"edit_pending:{uid}:{account_callback_token(req.get('email', ''))}"))
    buttons.append((t(uid, "main_menu"), "main_menu"))
    await query.edit_message_text(t(uid, "edit_title"), parse_mode=ParseMode.HTML,
                                  reply_markup=kb_vertical(buttons))


def _edit_guard_owner(uid: int, target_uid: int) -> bool:
    """العضو يعدّل حساباته فقط."""
    return uid == target_uid


async def edit_pending_account(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    clear_edit_state(context)
    query = update.callback_query
    uid = query.from_user.id
    parts = query.data.split(":")
    target_uid = int(parts[1])
    if not _edit_guard_owner(uid, target_uid):
        await query.answer("🚫", show_alert=True)
        return
    user_data = get_user(target_uid)
    match = find_pending_request(user_data, parts[2])
    if match is None:
        await query.edit_message_text(t(uid, "edit_missing"),
                                      reply_markup=kb_single(t(uid, "edit_btn_back"), "edit_my_accounts"))
        return
    _, request = match
    email = request.get("email", "")
    token = account_callback_token(email)
    buttons = [
        (t(uid, "edit_btn_password"), f"edit_field:password:{target_uid}:{token}"),
        (t(uid, "edit_btn_totp"), f"edit_field:totp:{target_uid}:{token}"),
        (t(uid, "edit_btn_app_pass"), f"edit_field:app_pass:{target_uid}:{token}"),
        (t(uid, "edit_btn_delete"), f"delete_pending:{target_uid}:{token}"),
        (t(uid, "edit_btn_back"), "edit_my_accounts"),
    ]
    await query.edit_message_text(
        t(uid, "edit_account_title", email=tg_html_escape(email)),
        parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


async def edit_field(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    clear_edit_state(context)
    query = update.callback_query
    uid = query.from_user.id
    parts = query.data.split(":")
    field = parts[1]
    target_uid = int(parts[2])
    if field not in ("password", "totp", "app_pass") or not _edit_guard_owner(uid, target_uid):
        await query.answer("🚫", show_alert=True)
        return
    user_data = get_user(target_uid)
    match = find_pending_request(user_data, parts[3])
    if match is None:
        await query.edit_message_text(t(uid, "edit_missing"),
                                      reply_markup=kb_single(t(uid, "edit_btn_back"), "edit_my_accounts"))
        return
    email = match[1].get("email", "")
    token = account_callback_token(email)
    # أي حالة إدخال قديمة عالقة كانت تلتقط الرسالة قبل معالج التعديل؛ ننظفها هنا
    for key in _EDIT_STALE_KEYS:
        context.user_data.pop(key, None)
    PENDING_PURCHASES.pop(uid, None)
    context.user_data["editing_field"] = field
    context.user_data["editing_uid"] = target_uid
    context.user_data["editing_token"] = token
    context.user_data["editing_email"] = email
    context.user_data["step"] = "editing_field"
    await query.edit_message_text(
        t(uid, "edit_prompt_value", field=_edit_field_names(uid).get(field, field),
          email=tg_html_escape(email)),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single(t(uid, "btn_cancel"), f"edit_pending:{target_uid}:{token}"))


async def delete_pending_account(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    clear_edit_state(context)
    query = update.callback_query
    uid = query.from_user.id
    parts = query.data.split(":")
    target_uid = int(parts[1])
    if not _edit_guard_owner(uid, target_uid):
        await query.answer("🚫", show_alert=True)
        return
    user_data = get_user(target_uid)
    match = find_pending_request(user_data, parts[2])
    if match is None:
        await query.edit_message_text(t(uid, "edit_missing"),
                                      reply_markup=kb_single(t(uid, "edit_btn_back"), "edit_my_accounts"))
        return
    index, request = match
    pending = user_data.get("pending_requests", [])
    pending.pop(index)
    user_data["pending_requests"] = pending
    user_data["pending_balance"] = clamp_money(
        float(user_data.get("pending_balance", 0.0)) - float(request.get("amount", 0.0)))
    save_user(target_uid, user_data)
    from telegram_bot.email_lookup import log_deleted_email
    log_deleted_email(target_uid, request, source="member_delete", actor_id=uid)
    await query.edit_message_text(
        t(uid, "edit_deleted", email=tg_html_escape(request.get('email', ''))),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single(t(uid, "edit_btn_back"), "edit_my_accounts"))


async def handle_edit_field_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    uid = update.effective_user.id
    field = context.user_data.get("editing_field")
    editing_uid = context.user_data.get("editing_uid")
    token = context.user_data.get("editing_token")
    if not field or editing_uid is None or not token or editing_uid != uid:
        clear_edit_state(context)
        context.user_data.pop("editing_token", None)
        await update.message.reply_text(
            t(uid, "edit_missing"), reply_markup=kb_single(t(uid, "edit_btn_back"), "edit_my_accounts"))
        return
    cancel_kb = kb_single(t(uid, "btn_cancel"), f"edit_pending:{editing_uid}:{token}")
    user_data = get_user(editing_uid)
    match = find_pending_request(user_data, token)
    if match is None:
        clear_edit_state(context)
        context.user_data.pop("editing_token", None)
        await update.message.reply_text(
            t(uid, "edit_missing"), reply_markup=kb_single(t(uid, "edit_btn_back"), "edit_my_accounts"))
        return
    index, request = match

    # ── التحقق من القيمة (يبقى المستخدم في وضع التعديل ليعيد الإرسال) ──
    if field == "totp":
        if not validate_totp_secret(text):
            await update.message.reply_text(t(uid, "add_totp_invalid"), reply_markup=cancel_kb)
            return
        value = text.replace(" ", "").upper()
    elif field == "app_pass":
        if not validate_app_password(text):
            await update.message.reply_text(t(uid, "add_app_pass_invalid"), reply_markup=cancel_kb)
            return
        value = text.replace(" ", "")
        own = str(request.get("app_pass", "") or "").replace(" ", "").upper()
        if value.upper() != own and has_active_app_password(value):
            await update.message.reply_text(t(uid, "add_app_pass_used"), reply_markup=cancel_kb)
            return
    else:
        value = text
        if not value:
            await update.message.reply_text("⚠️", reply_markup=cancel_kb)
            return
        if value != str(request.get("password", "") or "") and has_active_account_password(value):
            await update.message.reply_text(t(uid, "add_password_used"), reply_markup=cancel_kb)
            return

    pending = user_data.get("pending_requests", [])
    rec = pending[index]
    rec[field] = value
    if field == "totp":
        rec["has_totp"] = True
    elif field == "app_pass":
        rec["has_app_pass"] = True
    # تغيير بيانات الحساب يُبطل تحقق بريد الاسترداد السابق (يعيده المشرف على البيانات الجديدة)
    if field == "password" and rec.get("recovery_verified"):
        rec.pop("recovery_verified", None)
        rec.pop("recovery_verified_at", None)
    # رفع المبلغ إذا أضاف العضو مستوى أعلى (2FA أو كلمة مرور التطبيق)
    if field in ("totp", "app_pass"):
        old_amount = float(rec.get("amount", 0.0) or 0.0)
        new_amount = _edit_tier_amount(rec)
        if new_amount > old_amount:
            rec["amount"] = new_amount
            if "requested_amount" in rec:
                rec["requested_amount"] = new_amount
            user_data["pending_balance"] = clamp_money(
                float(user_data.get("pending_balance", 0.0)) + (new_amount - old_amount))
    rec["edited_at"] = datetime.now(timezone.utc).isoformat()
    user_data["pending_requests"] = pending
    save_user(editing_uid, user_data)
    try:
        await update.message.delete()
    except Exception:
        pass
    email = rec.get('email', '')
    clear_edit_state(context)
    context.user_data.pop("editing_token", None)
    await update.message.reply_text(
        t(uid, "edit_success", field=_edit_field_names(uid).get(field, field),
          email=tg_html_escape(email)),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single(t(uid, "edit_btn_back"), "edit_my_accounts"))


# ==================== VERIFICATION WRAPPER ====================
async def _verify_and_handle_failure(update: Update, context: ContextTypes.DEFAULT_TYPE, email: str) -> Tuple[str, Optional[bool], int, bool]:
    uid = update.effective_user.id
    status, exists = await verify_gmail_account_exists_strict(email, context=context)
    if status == "available":
        user_data = get_user(uid)
        remaining, restricted_now = apply_verification_failure(user_data)
        save_user(uid, user_data)
        return status, exists, remaining, restricted_now
    return status, exists, VERIFICATION_FAILURES_THRESHOLD, False


# ==================== ADD ACCOUNT FLOW (OLD EMAIL) ====================
async def add_account_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    uid = update.effective_user.id
    user_data_check = get_user(uid)
    ban_msg = get_active_ban_message(user_data_check)
    if ban_msg:
        try:
            await update.callback_query.answer("🚫", show_alert=True)
        except Exception:
            pass
        await _safe_edit(update.callback_query, ban_msg, parse_mode=ParseMode.HTML,
                         reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    restriction_msg = get_active_restriction_message(user_data_check)
    if restriction_msg:
        try:
            await update.callback_query.answer("🚫", show_alert=True)
        except Exception:
            pass
        await _safe_edit(update.callback_query, restriction_msg, parse_mode=ParseMode.HTML,
                         reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return

    SESSIONS.pop(uid, None)
    save_sessions()
    clear_edit_state(context)
    for key in ("step", "editing_field", "editing_uid", "editing_index",
                "admin_completing_uid", "admin_completing_index",
                "admin_completing_token", "admin_approval_step",
                "approval_uid", "approval_index", "approval_token",
                "approval_data", "approval_step", "approval_with_leave",
                "reject_uid", "reject_index", "reject_reason",
                "deduct_uid", "deduct_token", "give_uid", "give_index",
                "mode", "store_action", "setting_tier", "pending_video_type",
                "contest_build", "contest_build_step",
                "reject_approved_uid", "reject_approved_token",
                "sell_new_email", "account_type"):
        context.user_data.pop(key, None)

    context.user_data["account_type"] = "old"
    SESSIONS[uid] = Session(step="email")
    save_sessions()
    config = load_config()
    prices = get_tier_prices("old")
    has_email_video = config.get("video_email") and Path(config.get("video_email", "")).exists()
    buttons = []
    if has_email_video:
        buttons.append((t(uid, "add_btn_video_email"), "show_video:email"))
    buttons.append((t(uid, "btn_cancel"), "cancel"))
    text = (
        f"{t(uid, 'add_old_title')}\n\n"
        f"{t(uid, 'add_old_pricing')}\n"
        f"{t(uid, 'add_old_tier1', price=prices['tier_1'])}\n"
        f"{t(uid, 'add_old_tier2', price=prices['tier_2'])}\n"
        f"{t(uid, 'add_old_tier3', price=prices['tier_3'])}\n\n"
        f"{t(uid, 'add_old_note')}\n\n"
        f"{t(uid, 'add_old_warning_steps')}\n"
        f"{t(uid, 'add_old_warning_ban')}\n\n"
        f"{t(uid, 'add_step1_email')}"
    )
    await update.callback_query.edit_message_text(
        text, parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


async def show_video_in_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    vtype = query.data.split(":")[1]
    config = load_config()
    path = config.get(f"video_{vtype}")
    if path and Path(path).exists():
        try:
            await context.bot.send_video(chat_id=query.from_user.id, video=open(path, "rb"),
                                         caption="📹", parse_mode=ParseMode.MARKDOWN,
                                         supports_streaming=True)
        except Exception as e:
            logger.error(f"Error sending video: {e}")
            await query.edit_message_text("⚠️",
                                          reply_markup=kb_single(t(query.from_user.id, "btn_back"), "add_account"))
    else:
        await query.edit_message_text("⚠️",
                                      reply_markup=kb_single(t(query.from_user.id, "btn_back"), "add_account"))


async def add_account_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    SESSIONS.pop(uid, None)
    save_sessions()
    clear_edit_state(context)
    context.user_data.pop("account_type", None)
    await update.callback_query.edit_message_text(t(uid, "msg_cancelled"),
                                                  reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))


async def add_account_step(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = update.message.text.strip()
    session = SESSIONS.get(uid)
    if not session or not session.step:
        return
    if context.user_data.get("step") == "editing_field":
        await handle_edit_field_input(update, context)
        return
    config = load_config()
    prices = get_tier_prices("old")

    if session.step == "email":
        user_data_check = get_user(uid)
        restriction_msg = get_active_restriction_message(user_data_check)
        if restriction_msg:
            await update.message.reply_text(restriction_msg, parse_mode=ParseMode.HTML,
                                            reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
            SESSIONS.pop(uid, None); save_sessions()
            return
        first_line = text.splitlines()[0] if text else ""
        # حذف المسافات والرموز المخفية من أول وآخر الإيميل فقط (وليس من الوسط)
        first_line = re.sub(r"^[\s\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u3164\u2800]+|[\s\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u3164\u2800]+$", "", first_line)
        email = clean_email(first_line)          # للتخزين والعرض (كما كتبه العضو)
        email_key = normalize_email(email)       # للمقارنة (النقاط في Gmail مهملة)
        # الإيميل القديم: حروف إنجليزية وأرقام فقط ثم @gmail.com
        if not re.fullmatch(r"[A-Za-z0-9]+@(?i:gmail\.com)", first_line, re.ASCII):
            await update.message.reply_text(t(uid, "add_invalid_email"))
            return
        valid_domain = await asyncio.to_thread(is_valid_email_domain, email)
        if not valid_domain:
            await update.message.reply_text(t(uid, "add_fake_email"))
            return

        if is_email_blocked(email):
            await update.message.reply_text(
                "🚫 هذا الإيميل مرفوض نهائياً (فشل الفحص الثاني) ولا يمكن إدخاله.",
                reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
            SESSIONS.pop(uid, None); save_sessions()
            return

        active_status = get_active_account_status(email)
        if active_status == "approved" or is_email_taken_by_other(email, uid):
            await update.message.reply_text(
                t(uid, "add_email_approved"),
                reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
            SESSIONS.pop(uid, None); save_sessions()
            return
        if active_status == "rejected":
            user_data = get_user(uid)
            rejected_count = sum(
                1 for r in user_data.get("rejected_requests", [])
                if normalize_email(r.get("email", "")) == email_key
                and not r.get("imap_auto_rejected")
            )
            if rejected_count >= 3:
                await update.message.reply_text(
                    t(uid, "add_email_rejected_max", email=tg_html_escape(email)),
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
                SESSIONS.pop(uid, None); save_sessions()
                return
            remaining = 3 - rejected_count
            await update.message.reply_text(
                t(uid, "add_email_rejected_remaining",
                  email=tg_html_escape(email), remaining=remaining),
                parse_mode=ParseMode.HTML)
        if active_status == "pending":
            user_data = get_user(uid)
            pending = user_data.get("pending_requests", [])
            old_amounts = [float(r.get("amount", 0.0)) for r in pending
                           if normalize_email(r.get("email", "")) == email_key]
            new_pending = [r for r in pending
                           if normalize_email(r.get("email", "")) != email_key]
            if len(new_pending) != len(pending):
                user_data["pending_requests"] = new_pending
                user_data["pending_balance"] = clamp_money(
                    float(user_data.get("pending_balance", 0.0)) - sum(old_amounts))
                save_user(uid, user_data)
        session.password = ""
        session.totp = ""
        session.app_pass = ""
        session.has_password = False
        session.has_totp = False
        session.has_app_pass = False
        session.email = email
        session.step = "password"
        save_sessions()
        has_password_video = config.get("video_password") and Path(config.get("video_password", "")).exists()
        buttons = []
        if has_password_video:
            buttons.append((t(uid, "add_btn_video_password"), "show_video:password"))
        buttons.append((t(uid, "btn_cancel"), "cancel"))
        await update.message.reply_text(
            t(uid, "add_step2_password", price=prices['tier_3']),
            parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))

    elif session.step == "password":
        if has_active_account_password(text):
            await update.message.reply_text(
                t(uid, "add_password_used"),
                reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
            SESSIONS.pop(uid, None); save_sessions()
            return
        session.password = text
        session.has_password = True
        session.step = "choose_pass"
        save_sessions()
        await update.message.reply_text(
            t(uid, "old_pass_received_choice", email=tg_html_escape(session.email),
              p1=prices["tier_1"], p2=prices["tier_2"]),
            parse_mode=ParseMode.HTML,
            reply_markup=kb_vertical([
                (t(uid, "old_btn_continue"), "old_continue:totp"),
                (t(uid, "old_btn_finish"), "old_finish:pass"),
                (t(uid, "btn_cancel"), "cancel"),
            ]))

    elif session.step == "totp":
        cleaned = text.replace(" ", "").upper()
        if len(cleaned) != 32 or not re.match(r'^[A-Z2-7]{32}$', cleaned):
            await update.message.reply_text(t(uid, "add_totp_invalid"))
            return
        try:
            code = pyotp.TOTP(cleaned).now()
        except Exception:
            await update.message.reply_text(t(uid, "add_totp_bad"))
            return

        try:
            await update.message.delete()
        except Exception:
            pass

        session.totp = cleaned
        session.has_totp = True
        session.step = "choose_totp"
        save_sessions()

        await context.bot.send_message(
            chat_id=uid,
            text=t(uid, "old_totp_received_choice", code=code,
                   p2=prices["tier_2"], p3=prices["tier_3"]),
            parse_mode=ParseMode.HTML,
            reply_markup=kb_vertical([
                (t(uid, "old_btn_continue"), "old_continue:app_pass"),
                (t(uid, "old_btn_finish"), "old_finish:totp"),
                (t(uid, "btn_cancel"), "cancel"),
            ]))

    elif session.step in ("choose_pass", "choose_totp"):
        await update.message.reply_text(t(uid, "old_use_buttons"))

    elif session.step == "app_pass":
        cleaned = text.replace(" ", "")
        if len(cleaned) != 16 or not re.match(r'^[A-Za-z0-9]{16}$', cleaned):
            await update.message.reply_text(t(uid, "add_app_pass_invalid"))
            return
        if has_active_app_password(cleaned):
            await update.message.reply_text(t(uid, "add_app_pass_used"))
            return
        user_data = get_user(uid)
        pending = user_data.get("pending_requests", [])
        pending = [r for r in pending if normalize_email(r.get("email", "")) != normalize_email(session.email)]
        try:
            await update.message.delete()
        except Exception:
            pass
        allowed, wait = imap_rate_ok(session.email)
        if not allowed:
            await context.bot.send_message(
                chat_id=uid, text=t(uid, "add_rate_wait", wait=wait),
                parse_mode=ParseMode.HTML)
            return
        imap_rate_mark(session.email)
        verify_result = await verify_account_credentials(
            email=session.email, password=session.password,
            app_pass=cleaned, totp_secret=session.totp)
        if not verify_result["imap_ok"]:
            await context.bot.send_message(
                chat_id=uid,
                text=t(uid, "add_verify_failed",
                       email=tg_html_escape(session.email),
                       message=tg_html_escape(verify_result['message'])),
                parse_mode=ParseMode.HTML,
                reply_markup=kb_single(t(uid, "btn_cancel"), "cancel"))
            return
        if is_email_taken_by_other(session.email, uid) or get_active_account_status(session.email) == "approved":
            SESSIONS.pop(uid, None); save_sessions()
            await context.bot.send_message(chat_id=uid, text=t(uid, "add_email_approved"),
                                           reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
            return
        user_data = get_user(uid)   # إعادة قراءة بعد انتظار فحص IMAP
        pending = [r for r in user_data.get("pending_requests", [])
                   if normalize_email(r.get("email", "")) != normalize_email(session.email)]
        user = update.effective_user
        approval_time = datetime.now(timezone.utc)
        price = prices["tier_3"]
        account_record = {
            "email": str(session.email or ""),
            "password": str(session.password or ""),
            "totp": str(session.totp or ""),
            "app_pass": str(cleaned),
            "amount": price,
            "requested_amount": price,
            "timestamp": approval_time.isoformat(),
            "approval_time": approval_time.isoformat(),
            "release_at": (approval_time + timedelta(seconds=get_leave_hold_seconds())).isoformat(),
            "hold_seconds": get_leave_hold_seconds(),
            "extracted": False, "has_totp": True, "has_app_pass": True,
            "user_name": user.full_name or "unknown",
            "user_username": user.username or "none",
            "approved_with_leave": True, "leave_confirmed": False,
            "auto_verified": True, "auto_approved": True,
            "account_type": "old", "acceptance_mode": "automatic",
            "needs_imap_review": True,
            "admin_bonus_status": "not_applicable",
            "verification": {
                "level": verify_result["level"], "badge": verify_result["badge"],
                "message": verify_result["message"], "imap_ok": True,
                "totp_ok": verify_result["totp_ok"], "category": "ok",
                "verified_at": approval_time.isoformat(),
                "verified_by": "auto_on_completion",
            },
        }
        user_data["pending_requests"] = pending
        user_data["hold_balance"] = clamp_money(float(user_data.get("hold_balance", 0.0)) + price)
        user_data["total_credited_balance"] = clamp_money(float(user_data.get("total_credited_balance", 0.0)) + price)
        user_data["total_approved_emails"] = int(user_data.get("total_approved_emails", 0)) + 1
        user_data.setdefault("approved_accounts", []).append(account_record)
        add_transaction(user_data, "hold", price, "auto-verified old account", str(session.email))
        register_approval_reset(user_data)
        mark_user_sold(user_data)
        save_user(uid, user_data)
        await invsup_notify_first_sale(context, uid)   # إشعار مشرف الدعوة بأول بيع
        SESSIONS.pop(uid, None)
        save_sessions()
        try:
            await schedule_leave_check(context, uid, str(session.email), account_record["release_at"])
            schedule_imap_prealert(context.job_queue, uid, str(session.email), account_record["release_at"])
            await check_contest_award(context, uid)
        except Exception:
            pass
        await context.bot.send_message(
            chat_id=uid,
            text=t(uid, "add_success", email=tg_html_escape(session.email), price=price),
            parse_mode=ParseMode.HTML,
            reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))


# ==================== OLD EMAIL: FINISH / CONTINUE CHOICES ====================
async def old_email_continue(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """زر «إكمال»: ينقل العضو للخطوة التالية (2FA ثم كلمة مرور التطبيق)."""
    query = update.callback_query
    uid = query.from_user.id
    stage = query.data.split(":", 1)[1] if ":" in query.data else ""
    session = SESSIONS.get(uid)
    prerequisites_ok = bool(
        session and session.email and session.has_password
        and (stage == "totp" or (stage == "app_pass" and session.has_totp))
        and stage in ("totp", "app_pass")
    )
    if not prerequisites_ok:
        await _safe_edit(query, t(uid, "old_session_expired"),
                         reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return

    if stage == "totp":
        session.step = "totp"
        save_sessions()
        await _safe_edit(
            query, t(uid, "add_step3_totp"), parse_mode=ParseMode.HTML,
            reply_markup=kb_vertical([
                (t(uid, "add_btn_video_totp"), "show_video:totp"),
                (t(uid, "btn_cancel"), "cancel"),
            ]))
    else:
        session.step = "app_pass"
        save_sessions()
        await _safe_edit(
            query, t(uid, "add_step4_app_pass"), parse_mode=ParseMode.HTML,
            reply_markup=kb_vertical([
                (t(uid, "add_btn_video_app_pass"), "show_video:app_pass"),
                (t(uid, "btn_cancel"), "cancel"),
            ]))


async def old_email_finish(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    زر «إنهاء» بعد خطوتين (stage=pass) أو ثلاث (stage=totp):
    تحقق من وجود الإيميل ثم إرسال الطلب للوحة الأدمن/المالك بسعر الخطوات المنجزة فقط.
    """
    query = update.callback_query
    uid = query.from_user.id
    stage = query.data.split(":", 1)[1] if ":" in query.data else ""
    session = SESSIONS.get(uid)
    has_totp = stage == "totp"
    prerequisites_ok = bool(
        session and session.email and session.has_password
        and stage in ("pass", "totp") and (not has_totp or session.has_totp)
    )
    if not prerequisites_ok:
        await _safe_edit(query, t(uid, "old_session_expired"),
                         reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return

    email = session.email
    user_data_check = get_user(uid)
    restriction_msg = get_active_restriction_message(user_data_check)
    if restriction_msg:
        SESSIONS.pop(uid, None)
        save_sessions()
        await _safe_edit(query, restriction_msg, parse_mode=ParseMode.HTML,
                         reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return

    await _safe_edit(query, t(uid, "add_checking_account"))

    # تحقق من وجود الإيميل قبل وصوله للوحة الأدمن (خطوتان أو ثلاث).
    status, _, remaining, restricted_now = await _verify_and_handle_failure(update, context, email)
    retry_markup = kb_vertical([
        (t(uid, "sell_new_btn_recheck"), f"old_finish:{stage}"),
        (t(uid, "btn_cancel"), "cancel"),
    ])

    if restricted_now:
        SESSIONS.pop(uid, None)
        save_sessions()
        fresh_msg = get_active_restriction_message(get_user(uid))
        await _safe_edit(query, fresh_msg or "🚫 تم تقييدك مؤقتاً.", parse_mode=ParseMode.HTML,
                         reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return

    if status == "available":
        await _safe_edit(
            query, t(uid, "old_finish_not_found", email=tg_html_escape(email),
                     remaining=remaining, limit=VERIFICATION_FAILURES_THRESHOLD),
            parse_mode=ParseMode.HTML, reply_markup=retry_markup)
        return

    if is_email_taken_by_other(session.email, uid) or get_active_account_status(session.email) == "approved":
        SESSIONS.pop(uid, None); save_sessions()
        await context.bot.send_message(chat_id=uid, text=t(uid, "add_email_approved"),
                                       reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    prices = get_tier_prices("old")
    amount = prices["tier_2"] if has_totp else prices["tier_1"]
    steps = 3 if has_totp else 2
    user = update.effective_user
    user_data = get_user(uid)
    normalized = normalize_email(email)

    pending = user_data.get("pending_requests", []) or []
    replaced_amount = sum(float(r.get("amount", 0.0)) for r in pending
                          if normalize_email(r.get("email", "")) == normalized)
    pending = [r for r in pending if normalize_email(r.get("email", "")) != normalized]
    supersede_rejected_records(user_data, email)

    pending.append({
        "email": email,
        "password": session.password,
        "totp": session.totp if has_totp else "",
        "app_pass": "",
        "amount": amount,
        "requested_amount": amount,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "has_totp": has_totp,
        "has_app_pass": False,
        "account_type": "old",
        "user_name": user.full_name or "unknown",
        "user_username": user.username or "none",
        "rejected_by_admins": [],
        "email_existence_verified": status != "unknown",
    })
    user_data["pending_requests"] = pending
    user_data["pending_balance"] = clamp_money(
        float(user_data.get("pending_balance", 0.0)) - replaced_amount + amount)
    add_transaction(user_data, "hold", amount,
                    f"old email request ({steps} steps)", email)
    mark_user_sold(user_data)
    save_user(uid, user_data)
    await invsup_notify_first_sale(context, uid)   # إشعار مشرف الدعوة بأول بيع

    SESSIONS.pop(uid, None)
    save_sessions()
    context.user_data.pop("account_type", None)

    await _safe_edit(
        query, t(uid, "old_finished", email=tg_html_escape(email),
                 amount=amount, steps=steps),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
    try:
        await context.bot.send_message(
            chat_id=OWNER_ID,
            text=(f"📝 <b>طلب بيع إيميل قديم ({steps} خطوات)</b>\n\n"
                  f"👤 {tg_html_escape(user.full_name or 'unknown')} "
                  f"(@{tg_html_escape(user.username or 'none')})\n"
                  f"🆔 <code>{uid}</code>\n"
                  f"📧 <code>{tg_html_escape(email)}</code>\n"
                  f"💰 <code>${amount:.2f}</code>"
                  + ("\n\n⚠️ <b>لم يتم التحقق آلياً من وجود الإيميل — راجعه يدوياً.</b>" if status == "unknown" else "")),
            parse_mode=ParseMode.HTML)
    except Exception:
        pass
    await notify_admins_complete_email(context, uid, email, steps=steps, account_type="old")


# ==================== SELL NEW EMAIL FLOW ====================
async def sell_new_email_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    uid = update.effective_user.id
    user_data = get_user(uid)
    ban_msg = get_active_ban_message(user_data)
    if ban_msg:
        try:
            await query.answer("🚫", show_alert=True)
        except Exception:
            pass
        await _safe_edit(query, ban_msg, parse_mode=ParseMode.HTML,
                         reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    restriction_msg = get_active_restriction_message(user_data)
    if restriction_msg:
        try:
            await query.answer("🚫", show_alert=True)
        except Exception:
            pass
        await _safe_edit(query, restriction_msg, parse_mode=ParseMode.HTML,
                         reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    SESSIONS.pop(uid, None)
    save_sessions()
    clear_edit_state(context)
    context.user_data.pop("step", None)
    context.user_data["account_type"] = "new"
    await query.edit_message_text(t(uid, "sell_new_generating"), parse_mode=ParseMode.HTML)
    creds = None
    for attempt in range(3):
        candidate = generate_sell_email_credentials()
        result = await check_email_availability(candidate["email"], use_cache=False)
        if result is True or result is None:
            creds = candidate
            break
    if creds is None:
        await query.edit_message_text(
            t(uid, "sell_new_no_available"), parse_mode=ParseMode.HTML,
            reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    context.user_data["sell_new_email"] = creds

    upsert_sell_session(uid, {
        "email": creds["email"],
        "password": creds["password"],
        "first_name": creds.get("first_name", ""),
        "totp": "",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "pending_creation",
        "step": "awaiting_creation",
    })

    prices = get_tier_prices("new")
    await query.edit_message_text(
        t(uid, "sell_new_title", first_name=tg_html_escape(creds['first_name']),
          email=tg_html_escape(creds['email']),
          password=tg_html_escape(creds['password']),
          price=prices['tier_3']),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([
            (t(uid, "sell_new_btn_complete"), "sell_new_email_complete"),
            (t(uid, "btn_cancel"), "sell_new_email_cancel"),
        ]))


async def sell_new_email_complete(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    creds = context.user_data.get("sell_new_email")
    if not creds:
        await query.answer("⚠️", show_alert=True)
        await query.edit_message_text(
            t(uid, "sell_new_session_expired"),
            reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return

    await query.edit_message_text(
        t(uid, "sell_new_checking_created", email=tg_html_escape(creds['email'])),
        parse_mode=ParseMode.HTML)

    status, _, remaining, restricted_now = await _verify_and_handle_failure(update, context, creds["email"])

    if restricted_now:
        fresh_user = get_user(uid)
        restriction_msg = get_active_restriction_message(fresh_user)
        await query.edit_message_text(
            restriction_msg or "🚫 تم تقييدك لمدة 15 دقيقة.",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return

    if status == "available":
        await query.edit_message_text(
            f"❌ <b>لم تُنشئ الإيميل بعد!</b>\n\n"
            f"📧 <code>{tg_html_escape(creds['email'])}</code>\n\n"
            f"⚠️ <b>الفرص المتبقية:</b> <code>{remaining}</code> من {VERIFICATION_FAILURES_THRESHOLD}\n\n"
            f"📌 <b>الخطوات:</b>\n"
            f"1. اذهب إلى <a href=\"https://accounts.google.com/signup\">صفحة إنشاء حساب جوجل</a>\n"
            f"2. استخدم البريد والباسورد المعروضة\n"
            f"3. أكمل الإنشاء\n"
            f"4. ارجع واضغط «أعد الفحص»",
            parse_mode=ParseMode.HTML, disable_web_page_preview=True,
            reply_markup=kb_vertical([
                (t(uid, "sell_new_btn_recheck"), "sell_new_email_complete"),
                (t(uid, "btn_cancel"), "sell_new_email_cancel"),
            ]))
        return

    update_sell_session(uid, creds["email"],
                        status="created_verified", step="awaiting_totp",
                        existence_unverified=status == "unknown")
    creds["existence_unverified"] = status == "unknown"

    context.user_data["step"] = "sell_new_email_totp"
    await query.edit_message_text(
        t(uid, "sell_new_unverified_continue" if status == "unknown" else "sell_new_verified_created", email=tg_html_escape(creds['email'])),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([
            (t(uid, "add_btn_video_totp"), "sell_show_video:totp"),
            (t(uid, "sell_new_btn_skip_2fa"), "sell_new_email_finish_prompt"),
            (t(uid, "btn_cancel"), "sell_new_email_cancel"),
        ]))


async def sell_new_email_finish_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    creds = context.user_data.get("sell_new_email")
    if not creds:
        await query.answer("⚠️ انتهت الجلسة.", show_alert=True)
        await query.edit_message_text(t(uid, "sell_new_session_expired"), reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    await query.edit_message_text(
        t(uid, "sell_new_finish_prompt"),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([
            (t(uid, "sell_new_btn_finish_confirm"), "sell_new_email_finish_confirm"),
            (t(uid, "sell_new_btn_complete_2fa"), "sell_new_email_complete"),
            (t(uid, "btn_cancel"), "sell_new_email_cancel"),
        ]))


async def sell_new_email_finish_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = update.effective_user.id
    creds = context.user_data.get("sell_new_email")
    if not creds:
        await query.answer("⚠️ انتهت الجلسة.", show_alert=True)
        await query.edit_message_text(t(uid, "sell_new_session_expired"), reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return

    await query.edit_message_text(
        t(uid, "sell_new_checking_created", email=tg_html_escape(creds['email'])),
        parse_mode=ParseMode.HTML)

    status, _, remaining, restricted_now = await _verify_and_handle_failure(update, context, creds["email"])

    if restricted_now:
        fresh_user = get_user(uid)
        restriction_msg = get_active_restriction_message(fresh_user)
        await query.edit_message_text(
            restriction_msg or "🚫 تم تقييدك لمدة 15 دقيقة.",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return

    if status == "available":
        await query.edit_message_text(
            f"❌ <b>لم تُنشئ الإيميل بعد!</b>\n\n"
            f"📧 <code>{tg_html_escape(creds['email'])}</code>\n\n"
            f"⚠️ <b>الفرص المتبقية:</b> <code>{remaining}</code> من {VERIFICATION_FAILURES_THRESHOLD}\n\n"
            f"📌 أكمل إنشاء الإيميل أولاً",
            parse_mode=ParseMode.HTML, disable_web_page_preview=True,
            reply_markup=kb_vertical([
                (t(uid, "sell_new_btn_recheck"), "sell_new_email_finish_confirm"),
                (t(uid, "sell_new_btn_complete_2fa"), "sell_new_email_complete"),
                (t(uid, "btn_cancel"), "sell_new_email_cancel"),
            ]))
        return

    user = update.effective_user
    user_data = get_user(uid)
    prices = get_tier_prices("new")
    amount = prices["tier_1"]

    user_data["pending_requests"] = [r for r in user_data.get("pending_requests", []) if normalize_email(r.get("email", "")) != normalize_email(creds["email"])]

    pending_request = {
        "email": creds["email"],
        "password": creds["password"],
        "totp": "",
        "app_pass": "",
        "amount": amount,
        "requested_amount": amount,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "has_totp": False,
        "has_app_pass": False,
        "account_type": "new",
        "user_name": user.full_name or "غير معروف",
        "user_username": user.username or "لا يوجد",
        "first_name": creds.get("first_name", ""),
        "is_bot_generated": True,
        "email_existence_verified": status != "unknown",
        "rejected_by_admins": [],
    }
    supersede_rejected_records(user_data, creds["email"])
    user_data.setdefault("pending_requests", []).append(pending_request)
    user_data["pending_balance"] = clamp_money(float(user_data.get("pending_balance", 0.0)) + amount)
    add_transaction(user_data, "hold", amount, "طلب بيع إيميل جديد (بدون 2FA)", creds["email"])
    mark_user_sold(user_data)
    save_user(uid, user_data)
    await invsup_notify_first_sale(context, uid)   # إشعار مشرف الدعوة بأول بيع

    remove_sell_session(uid, creds["email"])

    context.user_data.pop("sell_new_email", None)
    context.user_data.pop("step", None)

    await query.edit_message_text(
        t(uid, "sell_new_finished", email=tg_html_escape(creds["email"])),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single(t(uid, "main_menu"), "main_menu")
    )
    try:
        await context.bot.send_message(
            chat_id=OWNER_ID,
            text=(f"🆕 <b>طلب بيع إيميل جديد (بدون 2FA)</b>\n\n"
                  f"👤 {tg_html_escape(user.full_name or 'غير معروف')} (@{tg_html_escape(user.username or 'لا يوجد')})\n"
                  f"🆔 <code>{uid}</code>\n"
                  f"📧 <code>{tg_html_escape(creds['email'])}</code>"
                  + ("\n\n⚠️ <b>لم يتم التحقق آلياً من وجود الإيميل — راجعه يدوياً.</b>" if status == "unknown" else "")),
            parse_mode=ParseMode.HTML)
    except Exception:
        pass
    await notify_admins_complete_email(context, uid, creds["email"], steps=2, account_type="new")


async def sell_new_email_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = update.effective_user.id
    context.user_data.pop("sell_new_email", None)
    context.user_data.pop("step", None)
    context.user_data.pop("account_type", None)
    SESSIONS.pop(uid, None)
    save_sessions()
    await query.edit_message_text(t(uid, "msg_cancelled"),
                                  reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))


async def sell_show_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    await query.answer()
    vtype = query.data.split(":", 1)[1]
    config = load_config()
    path = config.get(f"video_{vtype}")
    if not path or not Path(path).exists():
        await query.answer("⚠️", show_alert=True)
        return
    try:
        await context.bot.send_video(chat_id=uid, video=open(path, "rb"),
                                     caption="📹", parse_mode=ParseMode.HTML,
                                     supports_streaming=True)
    except Exception:
        logger.exception("Failed to send sell video")
        await query.answer("⚠️", show_alert=True)


async def handle_sell_new_email_totp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = update.message.text.strip()
    creds = context.user_data.get("sell_new_email")
    if not creds:
        context.user_data.pop("step", None)
        await update.message.reply_text(t(uid, "sell_new_session_expired"),
                                        reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    if text.casefold() in {"إلغاء", "الغاء", "cancel", "отмена"}:
        context.user_data.pop("sell_new_email", None)
        context.user_data.pop("step", None)
        await update.message.reply_text(t(uid, "msg_cancelled"),
                                        reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    cleaned = text.replace(" ", "").upper()
    if len(cleaned) != 32 or not re.match(r'^[A-Z2-7]{32}$', cleaned):
        await update.message.reply_text(t(uid, "add_totp_invalid"))
        return
    try:
        code = pyotp.TOTP(cleaned).now()
    except Exception:
        await update.message.reply_text(t(uid, "add_totp_bad"))
        return

    try:
        await update.message.delete()
    except Exception:
        pass

    await context.bot.send_message(chat_id=uid, text=t(uid, "add_checking_account"))
    ok, msg = await asyncio.to_thread(_imap_login_sync, creds["email"], creds["password"])
    is_2fa_error = any(m in msg.lower() for m in TWO_FA_ERROR_MARKERS)
    is_network_error = any(m in msg.lower() for m in NETWORK_ERROR_MARKERS)
    if not ok and not is_2fa_error and not is_network_error:
        await context.bot.send_message(chat_id=uid,
            text=t(uid, "sell_new_wrong_credentials"),
            reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    user = update.effective_user
    user_data = get_user(uid)
    prices = get_tier_prices("new")
    amount = prices["tier_2"]
    pending_request = {
        "email": creds["email"], "password": creds["password"],
        "totp": cleaned, "app_pass": "", "amount": amount, "requested_amount": amount,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "has_totp": True, "has_app_pass": False, "account_type": "new",
        "user_name": user.full_name or "unknown",
        "user_username": user.username or "none",
        "first_name": creds.get("first_name", ""), "is_bot_generated": True,
        "email_existence_verified": not creds.get("existence_unverified", False),
        "rejected_by_admins": [],
    }
    supersede_rejected_records(user_data, creds["email"])
    user_data.setdefault("pending_requests", []).append(pending_request)
    user_data["pending_balance"] = clamp_money(float(user_data.get("pending_balance", 0.0)) + amount)
    add_transaction(user_data, "hold", amount, "new email request (totp)", creds["email"])
    mark_user_sold(user_data)
    save_user(uid, user_data)
    await invsup_notify_first_sale(context, uid)   # إشعار مشرف الدعوة بأول بيع
    creds["totp"] = cleaned
    context.user_data["sell_new_email"] = creds
    context.user_data["step"] = "sell_new_email_app_pass"

    update_sell_session(uid, creds["email"],
                        status="totp_ready", step="awaiting_app_pass", totp=cleaned)

    try:
        await context.bot.send_message(chat_id=OWNER_ID,
            text=f"🆕 New email request\n👤 {user.full_name} (@{user.username})\n🆔 {uid}\n📧 {creds['email']}\n🔐 {cleaned}",
            parse_mode=ParseMode.HTML)
    except Exception:
        pass
    await context.bot.send_message(
        chat_id=uid,
        text=t(uid, "sell_new_totp_received", code=code), parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([
            (t(uid, "add_btn_video_app_pass"), "sell_show_video:app_pass"),
            (t(uid, "sell_new_btn_finish"), "sell_new_email_finish"),
        ]))


async def handle_sell_new_email_app_pass(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = update.message.text.strip()
    creds = context.user_data.get("sell_new_email")
    if not creds:
        context.user_data.pop("step", None)
        await update.message.reply_text(t(uid, "sell_new_session_expired"),
                                        reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    if text.casefold() in {"إلغاء", "الغاء", "cancel", "отмена"}:
        context.user_data.pop("sell_new_email", None)
        context.user_data.pop("step", None)
        await update.message.reply_text(t(uid, "msg_cancelled"),
                                        reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    cleaned = text.replace(" ", "")
    if len(cleaned) != 16 or not re.match(r'^[A-Za-z0-9]{16}$', cleaned):
        await update.message.reply_text(t(uid, "add_app_pass_invalid"))
        return
    if has_active_app_password(cleaned):
        await update.message.reply_text(t(uid, "add_app_pass_used"))
        return
    user_data = get_user(uid)
    pending = user_data.get("pending_requests", [])
    found_idx = None
    for i, req in enumerate(pending):
        if normalize_email(req.get("email", "")) == normalize_email(creds["email"]):
            found_idx = i
            break
    if found_idx is None:
        context.user_data.pop("sell_new_email", None)
        context.user_data.pop("step", None)
        await update.message.reply_text(t(uid, "edit_missing"),
                                        reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    try:
        await update.message.delete()
    except Exception:
        pass
    allowed, wait = imap_rate_ok(creds["email"])
    if not allowed:
        await context.bot.send_message(chat_id=uid,
            text=t(uid, "add_rate_wait", wait=wait), parse_mode=ParseMode.HTML)
        return
    imap_rate_mark(creds["email"])
    verify_result = await verify_account_credentials(
        email=creds["email"], password=creds["password"],
        app_pass=cleaned, totp_secret=creds.get("totp", ""))
    if not verify_result["imap_ok"]:
        await context.bot.send_message(
            chat_id=uid,
            text=t(uid, "add_verify_failed",
                   email=tg_html_escape(creds['email']),
                   message=tg_html_escape(verify_result['message'])),
            parse_mode=ParseMode.HTML,
            reply_markup=kb_single(t(uid, "btn_cancel"), "sell_new_email_cancel"))
        return
    prices = get_tier_prices("new")
    old_amount = float(pending[found_idx].get("amount", 0.0))
    new_amount = prices["tier_3"]
    approval_time = datetime.now(timezone.utc)
    user = update.effective_user
    account_record = {
        "email": str(creds["email"]), "password": str(creds["password"]),
        "totp": str(creds.get("totp", "")), "app_pass": str(cleaned),
        "amount": new_amount, "requested_amount": new_amount,
        "timestamp": approval_time.isoformat(), "approval_time": approval_time.isoformat(),
        "release_at": (approval_time + timedelta(seconds=get_leave_hold_seconds())).isoformat(),
        "hold_seconds": get_leave_hold_seconds(), "extracted": False,
        "has_totp": True, "has_app_pass": True,
        "user_name": user.full_name or "unknown",
        "user_username": user.username or "none",
        "approved_with_leave": True, "leave_confirmed": False,
        "auto_verified": True, "auto_approved": True,
        "account_type": "new", "acceptance_mode": "automatic",
        "needs_imap_review": True,
        "admin_bonus_status": "not_applicable",
        "verification": {
            "level": verify_result["level"], "badge": verify_result["badge"],
            "message": verify_result["message"], "imap_ok": True,
            "totp_ok": verify_result["totp_ok"], "category": "ok",
            "verified_at": approval_time.isoformat(),
            "verified_by": "auto_on_completion",
        },
    }
    pending.pop(found_idx)
    user_data["pending_requests"] = pending
    user_data["pending_balance"] = clamp_money(float(user_data.get("pending_balance", 0.0)) - old_amount)
    user_data["hold_balance"] = clamp_money(float(user_data.get("hold_balance", 0.0)) + new_amount)
    user_data["total_credited_balance"] = clamp_money(float(user_data.get("total_credited_balance", 0.0)) + new_amount)
    user_data["total_approved_emails"] = int(user_data.get("total_approved_emails", 0)) + 1
    user_data.setdefault("approved_accounts", []).append(account_record)
    add_transaction(user_data, "hold", new_amount, "auto-verified new email", str(creds["email"]))
    register_approval_reset(user_data)
    mark_user_sold(user_data)
    save_user(uid, user_data)
    await invsup_notify_first_sale(context, uid)   # إشعار مشرف الدعوة بأول بيع
    context.user_data.pop("sell_new_email", None)
    context.user_data.pop("step", None)

    remove_sell_session(uid, creds["email"])

    try:
        await schedule_leave_check(context, uid, str(creds["email"]), account_record["release_at"])
        schedule_imap_prealert(context.job_queue, uid, str(creds["email"]), account_record["release_at"])
        await check_contest_award(context, uid)
    except Exception:
        pass
    await context.bot.send_message(
        chat_id=uid,
        text=t(uid, "add_success", email=tg_html_escape(creds['email']), price=new_amount),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))


async def sell_new_email_finish(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = update.effective_user.id
    creds = context.user_data.get("sell_new_email")
    context.user_data.pop("sell_new_email", None)
    context.user_data.pop("step", None)
    if not creds:
        await query.edit_message_text(t(uid, "sell_new_finished", email=""),
                                      parse_mode=ParseMode.HTML,
                                      reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))
        return
    remove_sell_session(uid, creds.get("email", ""))
    try:
        _pend = get_user(uid).get("pending_requests", []) or []
        if any(normalize_email(r.get("email", "")) == normalize_email(creds.get("email", ""))
               and not r.get("has_app_pass") for r in _pend):
            await notify_admins_complete_email(context, uid, creds.get("email", ""),
                                               steps=3, account_type="new")
    except Exception:
        logger.exception("notify admins (sell_new finish) failed")
    await query.edit_message_text(
        t(uid, "sell_new_finished", email=tg_html_escape(creds.get('email', ''))),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single(t(uid, "main_menu"), "main_menu"))


# ==================== RESUME SAVED SELL-NEW SESSIONS ====================
async def resume_sell_new_session(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    sessions = get_pending_sell_sessions(uid)
    if not sessions:
        await query.answer("لا توجد جلسات محفوظة.", show_alert=True)
        await main_menu(update, context)
        return
    if len(sessions) == 1:
        await _open_resume_session(update, context, sessions[0])
        return
    buttons = []
    status_label_map = {
        "pending_creation": "⏳ لم يُنشأ بعد",
        "created_verified": "🔐 بانتظار 2FA",
        "totp_ready": "🗝 بانتظار App Pass",
    }
    for s in sessions:
        label = status_label_map.get(s.get("status"), s.get("status"))
        email_short = s.get("email", "")[:24]
        buttons.append((f"{label} — {email_short}", f"resume_sell_pick:{s['email']}"))
    buttons.append((t(uid, "main_menu"), "main_menu"))
    await query.edit_message_text(
        "⏳ <b>جلساتك المحفوظة</b>\n\n"
        "يمكنك استئناف أي جلسة أدناه — ستبقى محفوظة حتى لو أكملت جلسات أخرى.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical(buttons))


async def resume_sell_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    email = query.data.split(":", 1)[1]
    session = get_sell_session(uid, email)
    if not session:
        await query.answer("الجلسة غير موجودة أو منتهية.", show_alert=True)
        await main_menu(update, context)
        return
    await _open_resume_session(update, context, session)


async def _open_resume_session(update: Update, context: ContextTypes.DEFAULT_TYPE, session: dict):
    query = update.callback_query
    uid = query.from_user.id
    email = session.get("email", "")
    status = session.get("status", "pending_creation")

    context.user_data["sell_new_email"] = {
        "email": email,
        "password": session.get("password", ""),
        "first_name": session.get("first_name", ""),
        "totp": session.get("totp", ""),
        "existence_unverified": session.get("existence_unverified", False),
    }

    if status == "totp_ready":
        context.user_data["step"] = "sell_new_email_app_pass"
        await query.edit_message_text(
            f"🗝 <b>استئناف الجلسة</b>\n\n"
            f"📧 <code>{tg_html_escape(email)}</code>\n\n"
            f"📌 أرسل <b>كلمة مرور التطبيق (16 حرفاً)</b>:\n"
            f"<i>مثال: abcd efgh ijkl mnop</i>\n\n"
            f"<i>أو 'إلغاء' للعودة</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_vertical([
                (t(uid, "add_btn_video_app_pass"), "sell_show_video:app_pass"),
                (t(uid, "sell_new_btn_finish"), "sell_new_email_finish"),
                (t(uid, "btn_cancel"), "sell_new_email_cancel"),
            ]))
        return

    if status == "created_verified":
        context.user_data["step"] = "sell_new_email_totp"
        await query.edit_message_text(
            f"🔐 <b>استئناف الجلسة</b>\n\n"
            f"📧 <code>{tg_html_escape(email)}</code>\n\n"
            f"📌 أرسل <b>مفتاح المصادقة (32 حرفاً Base32)</b>:\n"
            f"<i>مثال: JBSW Y3DP EHPK 3PXP</i>\n\n"
            f"<i>أو 'إلغاء' للعودة</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_vertical([
                (t(uid, "add_btn_video_totp"), "sell_show_video:totp"),
                (t(uid, "sell_new_btn_skip_2fa"), "sell_new_email_finish_prompt"),
                (t(uid, "btn_cancel"), "sell_new_email_cancel"),
            ]))
        return

    context.user_data.pop("step", None)
    prices = get_tier_prices("new")
    await query.edit_message_text(
        f"📧 <b>استئناف الجلسة</b>\n\n"
        f"👤 الاسم الأول: <b>{tg_html_escape(session.get('first_name', ''))}</b>\n"
        f"📧 <b>البريد:</b> <code>{tg_html_escape(email)}</code>\n"
        f"🔑 <b>كلمة السر:</b> <code>{tg_html_escape(session.get('password', ''))}</code>\n\n"
        f"━━━━━━━━━━━━━━━\n"
        f"💰 <b>المكافأة الكاملة (4 خطوات):</b> ${prices['tier_3']:.2f}\n"
        f"━━━━━━━━━━━━━━━\n\n"
        f"📌 تأكد من إنشاء الإيميل على Gmail، ثم اضغط «إكمال».",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([
            (t(uid, "sell_new_btn_complete"), "sell_new_email_complete"),
            (t(uid, "btn_cancel"), "sell_new_email_cancel"),
        ]))


# ==================== LEAVE VIDEO ====================
async def send_leave_video_to_user(context: ContextTypes.DEFAULT_TYPE, user_id: int, email: str):
    config = load_config()
    video_path = config.get("video_leave")
    text = f"📹 Leave video\n📧 {email}"
    if video_path and Path(video_path).exists():
        try:
            await context.bot.send_video(chat_id=user_id, video=open(video_path, "rb"),
                                         caption=text, parse_mode=ParseMode.MARKDOWN,
                                         supports_streaming=True)
            return True
        except Exception as e:
            logger.error(f"Error sending leave video to {user_id}: {e}")
            try:
                await context.bot.send_message(chat_id=user_id, text=text, parse_mode=ParseMode.MARKDOWN)
            except Exception:
                pass
            return False
    try:
        await context.bot.send_message(chat_id=user_id, text=text, parse_mode=ParseMode.MARKDOWN)
    except Exception:
        pass
    return False


async def send_leave_warning_to_user(context: ContextTypes.DEFAULT_TYPE, user_id: int, email: str):
    """عند إرسال العضو إيميلاً للإكمال: فيديو المغادرة + تحذير (خصم النصف وتأخير 24 ساعة إن لم يغادر)."""
    text = t(user_id, "leave_warning_caption", email=email)
    video_path = load_config().get("video_leave")
    if video_path and Path(video_path).exists():
        try:
            with open(video_path, "rb") as fh:
                await context.bot.send_video(chat_id=user_id, video=fh, caption=text,
                                             parse_mode=ParseMode.MARKDOWN, supports_streaming=True)
            return True
        except Exception as e:
            logger.error(f"Error sending leave warning video to {user_id}: {e}")
    try:
        await context.bot.send_message(chat_id=user_id, text=text, parse_mode=ParseMode.MARKDOWN)
    except Exception:
        pass
    return False


def schedule_imap_prealert(job_queue, user_id: int, email: str, release_at: Optional[str]):
    """تنبيه المشرفين قبل 5 دقائق من موعد التسليم إن لم يُراجَع حساب الـ IMAP بعد."""
    release_time = parse_iso_datetime(release_at)
    if release_time is None:
        return
    job_name = f"imap_pre_{user_id}_{email}"
    for job in job_queue.get_jobs_by_name(job_name):
        job.schedule_removal()
    delay = (release_time - datetime.now(timezone.utc)).total_seconds() - IMAP_PREALERT_SECONDS
    if delay <= 0:
        return
    job_queue.run_once(callback=imap_prealert_job, when=delay,
                       data={"user_id": user_id, "email": email}, name=job_name)


async def imap_prealert_job(context: ContextTypes.DEFAULT_TYPE):
    data = context.job.data
    user_id, email = data["user_id"], data["email"]
    user_data = get_user(user_id)
    for acc in user_data.get("approved_accounts", []) or []:
        if normalize_email(acc.get("email", "")) != normalize_email(email):
            continue
        if acc.get("needs_imap_review") and not acc.get("leave_confirmed") \
                and not acc.get("rejected_at_24h") \
                and (acc.get("imap_review") or {}).get("status") != "accepted":
            await notify_admins_imap_review(context, user_id, email, "soon")
        return


async def schedule_leave_check(context: ContextTypes.DEFAULT_TYPE, user_id: int,
                                email: str, release_at: Optional[str] = None):
    job_name = f"leave_check_{user_id}_{email}"
    for job in context.job_queue.get_jobs_by_name(job_name):
        job.schedule_removal()
    release_time = parse_iso_datetime(release_at)
    if release_time is None:
        release_time = datetime.now(timezone.utc) + timedelta(seconds=get_leave_hold_seconds())
        release_at = release_time.isoformat()
    delay = max(0, (release_time - datetime.now(timezone.utc)).total_seconds())
    context.job_queue.run_once(
        callback=check_leave_status, when=delay,
        data={"user_id": user_id, "email": email, "release_at": release_at},
        name=job_name)


# أخطاء الفحص الثاني المؤقتة (شبكة/غير معروف) لا ترفض الإيميل فوراً: نعيد المحاولة أولاً
RECHECK_TRANSIENT_CATEGORIES = ("network", "unknown")
RECHECK_MAX_RETRIES = 3
RECHECK_RETRY_SECONDS = 3600


async def check_leave_status(context: ContextTypes.DEFAULT_TYPE):
    job_data = context.job.data
    user_id = job_data["user_id"]
    email = job_data["email"]
    release_at = parse_iso_datetime(job_data.get("release_at"))
    if release_at and release_at > datetime.now(timezone.utc):
        await schedule_leave_check(context, user_id, email, release_at.isoformat())
        return
    user_data = get_user(user_id)
    accounts = user_data.get("approved_accounts", [])
    account_idx = None
    account = None
    for i, acc in enumerate(accounts):
        if normalize_email(acc.get("email", "")) == normalize_email(email):
            account_idx = i
            account = acc
            break
    if account is None or account.get("leave_confirmed", False):
        return
    # ❄️ تجميد الإفراج: لا يخرج مال ولا مكافأة حتى يفتح المالك التجميد
    if account.get("frozen"):
        return
    if account_release_frozen_by_admin(account):
        account["frozen"] = True
        account["frozen_at"] = datetime.now(timezone.utc).isoformat()
        account["frozen_remaining"] = 0
        accounts[account_idx] = account
        user_data["approved_accounts"] = accounts
        save_user(user_id, user_data)
        return
    # 📬 حساب الـ 4 خطوات: لا يُسلَّم قبل أن يقبله مشرف. إن انتهت المدة دون قبول يُنبَّه المشرفون ويبقى محجوزاً
    if account.get("needs_imap_review") \
            and (account.get("imap_review") or {}).get("status") != "accepted":
        now_utc = datetime.now(timezone.utc)
        last_alert = parse_iso_datetime(account.get("imap_alert_at"))
        if last_alert is None or (now_utc - last_alert).total_seconds() >= IMAP_REALERT_SECONDS - 600:
            account["imap_alert_at"] = now_utc.isoformat()
            accounts[account_idx] = account
            user_data["approved_accounts"] = accounts
            save_user(user_id, user_data)
            await notify_admins_imap_review(
                context, user_id, email, "overdue",
                max(1, int(account.get("hold_seconds", LEAVE_HOLD_LEGACY_SECONDS)) // 3600))
        await schedule_leave_check(context, user_id, email,
                                   (now_utc + timedelta(seconds=IMAP_REALERT_SECONDS)).isoformat())
        return
    price = float(account.get("amount", 0.0))
    hold_hours = max(1, int(account.get("hold_seconds", LEAVE_HOLD_LEGACY_SECONDS)) // 3600)
    allowed, wait = imap_rate_ok(email)
    if not allowed:
        await schedule_leave_check(context, user_id, email,
            (datetime.now(timezone.utc) + timedelta(seconds=wait)).isoformat())
        return
    imap_rate_mark(email)
    if account.get("skip_recheck"):
        recheck = {"level": "unknown", "badge": "⚪", "imap_ok": True, "totp_ok": False,
                   "message": "Recheck skipped (legacy record)"}
    else:
        recheck = await verify_account_credentials(
            email=account.get("email", ""), password=account.get("password", ""),
            app_pass=account.get("app_pass", ""), totp_secret=account.get("totp", ""))
    # أعد قراءة العضو بعد فحص IMAP الطويل حتى لا نمحو تغييرات حدثت أثناء الانتظار
    user_data = get_user(user_id)
    accounts = user_data.get("approved_accounts", [])
    account_idx, account = None, None
    for i, acc in enumerate(accounts):
        if normalize_email(acc.get("email", "")) == normalize_email(email):
            account_idx, account = i, acc
            break
    if account is None or account.get("leave_confirmed", False):
        return
    if not recheck["imap_ok"]:
        retries = int(account.get("recheck_retries", 0) or 0)
        if recheck.get("category") in RECHECK_TRANSIENT_CATEGORIES and retries < RECHECK_MAX_RETRIES:
            account["recheck_retries"] = retries + 1
            accounts[account_idx] = account
            user_data["approved_accounts"] = accounts
            save_user(user_id, user_data)
            await schedule_leave_check(
                context, user_id, email,
                (datetime.now(timezone.utc) + timedelta(seconds=RECHECK_RETRY_SECONDS)).isoformat())
            return
        user_data["hold_balance"] = clamp_money(float(user_data.get("hold_balance", 0.0)) - price)
        accounts.pop(account_idx)
        user_data["approved_accounts"] = accounts
        failed_account = dict(account)
        failed_account["rejected_at_24h"] = True
        failed_account["leave_confirmed"] = True
        failed_account["rejection_reason"] = f"IMAP recheck failed after {hold_hours}h"
        failed_account["imap_auto_rejected"] = True
        failed_account["verification_24h"] = {
            "level": recheck["level"], "badge": recheck["badge"],
            "message": recheck["message"], "imap_ok": recheck["imap_ok"],
            "totp_ok": recheck["totp_ok"],
            "verified_at": datetime.now(timezone.utc).isoformat(),
            "verified_by": "second_check_failed",
        }
        try:
            if settle_admin_bonus(failed_account, "rejected",
                                   owner_data=user_data, owner_id=user_id):
                failed_account["admin_bonus_status"] = "rejected"
        except Exception:
            logger.exception("Failed to reject admin bonus on leave recheck failure")
        move_approved_account_to_rejected(user_data, failed_account, "imap_failed_24h",
                                          f"Second check failed: {recheck['message'][:150]}")
        # رفض نهائي: لا يُسمح بإدخاله مجدداً ويُحذف من قائمة الإيميلات المرفوضة.
        block_email_permanently(email, user_id)
        hide_from_rejected_emails(user_data, email)
        add_transaction(user_data, "debit", price, f"rejected after {hold_hours}h check", email)
        save_user(user_id, user_data)
        try:
            await context.bot.send_message(chat_id=user_id,
                text=f"❌ Second check failed after {hold_hours}h\n📧 {email}\n💰 -${price:.2f}",
                parse_mode=ParseMode.HTML)
        except Exception:
            pass
        try:
            await context.bot.send_message(chat_id=OWNER_ID,
                text=f"🔴 Second check failed\n👤 {user_id}\n📧 {email}\n💰 ${price:.2f}",
                parse_mode=ParseMode.HTML)
        except Exception:
            pass
        return

    user_data["hold_balance"] = clamp_money(float(user_data.get("hold_balance", 0.0)) - price)
    user_data["balance"] = signed_money(float(user_data.get("balance", 0.0)) + price)
    account["leave_confirmed"] = True
    account["auto_confirmed"] = True
    account["confirmed_at"] = datetime.now(timezone.utc).isoformat()
    account["released_amount"] = price
    account["verification_24h"] = {
        "level": recheck["level"], "badge": recheck["badge"],
        "message": recheck["message"], "imap_ok": recheck["imap_ok"],
        "totp_ok": recheck["totp_ok"],
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "verified_by": "second_check_passed",
    }
    try:
        if settle_admin_bonus(account, "released",
                               owner_data=user_data, owner_id=user_id):
            account["admin_bonus_status"] = "released"
    except Exception:
        logger.exception("Failed to release admin bonus on leave check success")
    accounts[account_idx] = account
    user_data["approved_accounts"] = accounts
    add_transaction(user_data, "release", price, f"auto transfer after {hold_hours}h", email)
    save_user(user_id, user_data)

    try:
        await process_daily_gift_after_approval(context, user_id)
    except Exception:
        logger.exception("Daily gift processing failed")

    try:
        await context.bot.send_message(chat_id=user_id,
            text=f"✅ Confirmed!\n📧 {email}\n💰 +${price:.2f}",
            parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Could not send auto-confirmation to {user_id}: {e}")


# ═══════════════════════════════════════════════════════════════════
# ═══ NEW: Admin inactivity tracking jobs ═══
# ═══════════════════════════════════════════════════════════════════
async def admin_inactivity_check_job(context: ContextTypes.DEFAULT_TYPE):
    """فحص دوري: تحذير عند 36 ساعة، إزالة عند 48 ساعة."""
    admins = load_admins()
    now = datetime.now(timezone.utc)
    for admin_id in list(admins):
        last_action = get_admin_last_action_at(admin_id)
        if last_action is None:
            continue
        idle_hours = (now - last_action).total_seconds() / 3600.0

        if idle_hours >= ADMIN_INACTIVITY_REMOVE_HOURS:
            await _remove_inactive_admin(context, admin_id)
            continue

        if idle_hours >= ADMIN_INACTIVITY_WARN_HOURS:
            last_warn = get_admin_last_warning_at(admin_id)
            needs_warning = (
                last_warn is None or
                (now - last_warn).total_seconds() >= 12 * 3600
            )
            if needs_warning:
                mark_admin_warned(admin_id)
                remaining_hours = max(0, int(ADMIN_INACTIVITY_REMOVE_HOURS - idle_hours))
                try:
                    await context.bot.send_message(
                        chat_id=admin_id,
                        text=(f"⚠️ <b>تنبيه: عدم نشاط كأدمن</b>\n\n"
                              f"مرت <b>{int(idle_hours)} ساعة</b> دون قبول أو رفض أي إيميل.\n\n"
                              f"⏰ خلال <b>{remaining_hours} ساعة</b> من الآن سيتم إزالة صلاحياتك وخصم رصيد الأدمن "
                              f"ما لم تقم بقبول إيميل جديد.\n\n"
                              f"📌 افتح <code>/start</code> → الإدارية → الطلبات للمراجعة."),
                        parse_mode=ParseMode.HTML)
                except Exception:
                    logger.exception("Failed to send inactivity warning to %s", admin_id)


async def _remove_inactive_admin(context, admin_id: int):
    admins = load_admins()
    if admin_id not in admins:
        clear_admin_activity(admin_id)
        return
    admins.discard(admin_id)
    save_admins(admins)
    admin_data = get_user(admin_id)
    received = round(float(admin_data.get("admin_received_balance", 0.0) or 0), 2)
    pending = round(float(admin_data.get("admin_pending_balance", 0.0) or 0), 2)
    positive_received = max(0.0, received)
    positive_pending = max(0.0, pending)
    total_removed = positive_received + positive_pending
    if total_removed > 0:
        # نبقي الجزء السالب (الدين) كما هو، ونصفر الجزء الموجب
        admin_data["admin_received_balance"] = received if received < 0 else 0.0
        admin_data["admin_pending_balance"] = pending if pending < 0 else 0.0
        add_transaction(admin_data, "admin_bonus_reversal", total_removed,
                        "Admin removed due to 48h inactivity")
        save_user(admin_id, admin_data)
    clear_admin_activity(admin_id)
    from telegram_bot.admin_levels import clear_admin_level
    clear_admin_level(admin_id)
    try:
        await context.bot.send_message(
            chat_id=admin_id,
            text=(f"🚫 <b>تم إزالة صلاحياتك كأدمن</b>\n\n"
                  f"السبب: مرور <b>48 ساعة</b> دون قبول/رفض أي إيميل.\n"
                  f"💰 تم خصم رصيد الأدمن: <b>${total_removed:.2f}</b>"),
            parse_mode=ParseMode.HTML)
    except Exception:
        pass
    try:
        await context.bot.send_message(
            chat_id=OWNER_ID,
            text=(f"🔔 *إزالة أدمن غير نشط*\n\n"
                  f"👤 `{admin_id}`\n"
                  f"💰 تم خصم: `${total_removed:.2f}`"),
            parse_mode=ParseMode.MARKDOWN)
    except Exception:
        pass


# ==================== CLEANUP STUCK ADMIN BONUSES ====================
def _cleanup_stuck_admin_bonuses() -> bool:
    users = load_json(USERS_DB)
    changed = False
    for raw_uid, encrypted_data in users.items():
        try:
            uid = int(raw_uid)
        except (TypeError, ValueError):
            continue
        user_data = decrypt_user_data(encrypted_data)
        record_changed = False

        for account in user_data.get("approved_accounts", []):
            status = str(account.get("admin_bonus_status") or "")
            if status not in ("pending", ""):
                continue
            if not account.get("completed_by_admin"):
                continue
            if account.get("rejected_at_24h"):
                new_status = "rejected"
            elif account.get("leave_confirmed"):
                new_status = "released"
            else:
                continue
            try:
                if settle_admin_bonus(account, new_status, owner_data=user_data, owner_id=uid):
                    account["admin_bonus_status"] = new_status
                    record_changed = True
            except Exception:
                logger.exception("Failed to settle stuck admin bonus (approved)")

        for rec in user_data.get("rejected_requests", []):
            status = str(rec.get("admin_bonus_status") or "")
            if status not in ("pending", ""):
                continue
            if not rec.get("completed_by_admin"):
                continue
            try:
                if settle_admin_bonus(rec, "rejected", owner_data=user_data, owner_id=uid):
                    rec["admin_bonus_status"] = "rejected"
                    record_changed = True
            except Exception:
                logger.exception("Failed to settle stuck admin bonus (rejected)")

        if record_changed:
            save_user(uid, user_data)
            changed = True

    if changed:
        logger.info("Cleaned up stuck admin bonuses.")
    return changed


# ==================== RESTORE JOBS ====================
async def restore_leave_checks(application: Application):
    try:
        _cleanup_stuck_admin_bonuses()
    except Exception:
        logger.exception("Failed to cleanup stuck admin bonuses")

    # ✅ NEW: بدء تتبع النشاط لكل الأدمن الحاليين
    # (يضمن أن الأدمن المضافين قبل التحديث يتم تتبعهم تلقائياً)
    try:
        for admin_id in load_admins():
            ensure_admin_activity_tracked(admin_id)
        logger.info("Admin activity tracking initialized for existing admins.")
    except Exception:
        logger.exception("Failed to init admin activity for existing admins")

    users = load_json(USERS_DB)
    changed = False
    now = datetime.now(timezone.utc)
    for user_id, encrypted_data in users.items():
        user_data = decrypt_user_data(encrypted_data)
        if not user_data.get("created_at"):
            user_data["created_at"] = now.isoformat()
            users[user_id] = encrypt_user_data(user_data)
            changed = True
        for account in user_data.get("approved_accounts", []):
            if not account.get("approved_with_leave", False):
                continue
            if account.get("leave_confirmed", False):
                continue
            release_at = parse_iso_datetime(account.get("release_at"))
            if release_at is None:
                approval_time = parse_iso_datetime(account.get("approval_time"))
                if approval_time is None:
                    continue
                hold_seconds = int(account.get("hold_seconds", LEAVE_HOLD_LEGACY_SECONDS))
                release_at = approval_time + timedelta(seconds=hold_seconds)
                account["release_at"] = release_at.isoformat()
                changed = True
            email = account.get("email", "")
            job_name = f"leave_check_{user_id}_{email}"
            for job in application.job_queue.get_jobs_by_name(job_name):
                job.schedule_removal()
            application.job_queue.run_once(
                callback=check_leave_status,
                when=max(0, (release_at - now).total_seconds()),
                data={"user_id": int(user_id), "email": email, "release_at": release_at.isoformat()},
                name=job_name)
            if account.get("needs_imap_review") \
                    and (account.get("imap_review") or {}).get("status") != "accepted":
                schedule_imap_prealert(application.job_queue, int(user_id), email, release_at.isoformat())
    if changed:
        save_json(USERS_DB, users)
    load_sessions_from_disk()
    load_pending_purchases_from_disk()
    application.job_queue.run_repeating(daily_backup_job, interval=24 * 3600,
                                        first=3600, name="daily_backup")
    application.job_queue.run_repeating(inactive_member_reminder_job, interval=24 * 3600,
                                        first=7200, name="inactive_reminder")
    # NEW: فحص عدم نشاط الأدمن كل ساعة
    application.job_queue.run_repeating(admin_inactivity_check_job, interval=3600,
                                        first=600, name="admin_inactivity_check")
    from telegram_bot.admin_levels import admin_salary_job, JOB_SECONDS
    application.job_queue.run_repeating(admin_salary_job, interval=JOB_SECONDS,
                                        first=60, name="admin_salary")
    from telegram_bot.invite_sup import invsup_gift_job, invsup_monthly_job, GIFT_JOB_SECONDS
    application.job_queue.run_repeating(invsup_monthly_job, interval=GIFT_JOB_SECONDS,
                                        first=120, name="invsup_monthly")
    application.job_queue.run_repeating(invsup_gift_job, interval=GIFT_JOB_SECONDS,
                                        first=90, name="invsup_gifts")
    logger.info("Restore complete.")


async def daily_backup_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        for source_name in ("users.json", "config.json", "admins.json", "admin_activity.json", "admin_salary.json", "promo_links.json"):
            source = DATA_DIR / source_name
            if source.exists():
                shutil.copy2(source, BACKUP_DIR / f"{source.stem}_{stamp}.json")
        cutoff = time.time() - 7 * 86400
        for backup in BACKUP_DIR.iterdir():
            try:
                if backup.is_file() and backup.stat().st_mtime < cutoff:
                    backup.unlink()
            except OSError:
                pass
        logger.info("Daily backup completed.")
    except Exception:
        logger.exception("Backup failed.")


__all__ = [name for name in globals() if not name.startswith("__")]
