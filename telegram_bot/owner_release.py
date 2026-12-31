"""Owner-only manual release of held balances."""

from telegram.ext import ApplicationHandlerStop
from telegram_bot.core import *


# ==================== OWNER: MANUAL RELEASE ====================
def _is_held(acc: dict) -> bool:
    return bool(acc.get("approved_with_leave") and not acc.get("leave_confirmed")
                and not acc.get("rejected_at_24h"))


def _release_held(context, user_id: int, user_data: dict, account: dict, note: str) -> float:
    """ينقل مبلغ حساب مقيّد إلى الرصيد المتاح. يُستدعى مباشرة بعد get_user دون await بينهما."""
    email = account.get("email", "")
    price = float(account.get("amount", 0.0))
    user_data["hold_balance"] = clamp_money(float(user_data.get("hold_balance", 0.0)) - price)
    user_data["balance"] = signed_money(float(user_data.get("balance", 0.0)) + price)
    account.update({"leave_confirmed": True, "released_amount": price, "released_by_owner": True,
                    "confirmed_at": datetime.now(timezone.utc).isoformat(), "frozen": False})
    try:
        if settle_admin_bonus(account, "released", owner_data=user_data, owner_id=user_id):
            account["admin_bonus_status"] = "released"
    except Exception:
        logger.exception("Failed to release admin bonus on owner release")
    add_transaction(user_data, "release", price, note, email)
    save_user(user_id, user_data)
    for job in context.job_queue.get_jobs_by_name(f"leave_check_{user_id}_{email}"):
        job.schedule_removal()
    return price


async def owner_release_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id != OWNER_ID:
        await query.answer("🚫", show_alert=True)
        return
    await query.answer()
    context.user_data["owner_release_wait"] = True
    await query.edit_message_text("🔓 أرسل الإيميل المطلوب تحريره.",
                                  reply_markup=kb_single("❌ إلغاء", "main_menu"))


async def owner_release_clear(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """أي ضغطة زر تلغي انتظار الإيميل."""
    context.user_data.pop("owner_release_wait", None)


async def owner_release_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # رسائل القنوات لا تحمل مستخدماً
    if not update.effective_user or not update.message:
        return
    if update.effective_user.id != OWNER_ID or not context.user_data.pop("owner_release_wait", None):
        return
    email = normalize_email(update.message.text.strip())
    held = []
    for user_id in load_json(USERS_DB):
        for acc in get_user(int(user_id)).get("approved_accounts", []) or []:
            if _is_held(acc) and normalize_email(acc.get("email", "")) == email:
                held.append((int(user_id), acc))
    if not held:
        await update.message.reply_text("لا يوجد حساب مقيّد بهذا الإيميل.")
        raise ApplicationHandlerStop
    await update.message.reply_text("⏳ جارٍ الفحص عبر IMAP...")
    for user_id, acc in held:
        check = await verify_account_credentials(
            email=acc.get("email", ""), password=acc.get("password", ""),
            app_pass=acc.get("app_pass", ""), totp_secret=acc.get("totp", ""))
        if not check["imap_ok"]:
            await update.message.reply_text(
                f"❌ فشل الفحص، لم يتغيّر شيء.\n👤 {user_id}\n{check['message']}")
            continue
        # إعادة القراءة بعد الفحص: قد يكون الحساب تغيّر أثناء الانتظار
        user_data = get_user(user_id)
        account = next((a for a in user_data.get("approved_accounts", []) or []
                        if _is_held(a) and normalize_email(a.get("email", "")) == email), None)
        if account is None:
            await update.message.reply_text(f"⚠️ الحساب لم يعد مقيّداً.\n👤 {user_id}")
            continue
        price = _release_held(context, user_id, user_data, account, "owner release after IMAP check")
        await update.message.reply_text(f"✅ نجح الفحص وتم تحرير ${price:.2f}\n👤 {user_id}")
        try:
            await context.bot.send_message(chat_id=user_id,
                                           text=f"✅ تم تحرير رصيدك ${price:.2f}\n📧 {account.get('email', '')}")
        except Exception:
            pass
    raise ApplicationHandlerStop


async def owner_release_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/release email : يعرض الحساب المقيّد مع زر تأكيد (للمالك فقط)."""
    if update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.message.reply_text("الاستخدام: /release email@gmail.com")
        return
    email = normalize_email(context.args[0])
    found = False
    for user_id in load_json(USERS_DB):
        for acc in get_user(int(user_id)).get("approved_accounts", []) or []:
            if not _is_held(acc) or normalize_email(acc.get("email", "")) != email:
                continue
            found = True
            token = account_callback_token(acc.get("email", ""))
            frozen = "\n❄️ الحساب مجمّد، والتأكيد سيحرره رغم ذلك." if acc.get("frozen") else ""
            await update.message.reply_text(
                f"👤 {user_id}\n📧 {acc.get('email', '')}\n"
                f"💰 ${float(acc.get('amount', 0.0)):.2f}{frozen}\n\nتحرير الرصيد الآن دون فحص؟",
                reply_markup=kb_single("✅ تأكيد التحرير", f"orel:{user_id}:{token}"))
    if not found:
        await update.message.reply_text("لا يوجد حساب مقيّد بهذا الإيميل.")


async def owner_release_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id != OWNER_ID:
        await query.answer("🚫", show_alert=True)
        return
    _, uid_s, token = query.data.split(":", 2)
    user_id = int(uid_s)
    user_data = get_user(user_id)
    account = next((a for a in user_data.get("approved_accounts", []) or []
                    if _is_held(a) and account_callback_token(a.get("email", "")) == token), None)
    if account is None:
        await query.answer("⚠️ هذا الحساب لم يعد مقيّداً.", show_alert=True)
        return
    await query.answer()
    email = account.get("email", "")
    price = _release_held(context, user_id, user_data, account, "manual release by owner")
    await query.edit_message_text(f"✅ تم تحرير ${price:.2f}\n📧 {email}\n👤 {user_id}")
    try:
        await context.bot.send_message(chat_id=user_id,
                                       text=f"✅ تم تحرير رصيدك ${price:.2f}\n📧 {email}")
    except Exception:
        pass
