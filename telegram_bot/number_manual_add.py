"""إضافة رقم يدويًا (owner) بالتدفق: الرقم ← كود التحقق ← كلمة 2FA إن وُجدت.

تسجيل دخول قياسي لتيليجرام (send_code_request / sign_in) — بدون جلسة جاهزة
وبدون QR، فقط المالك يُدخل رقم الحساب، ثم الكود الذي يصل إليه (عبر تيليجرام
أو رسالة نصية)، ثم كلمة مرور 2FA إن كان الحساب محمياً بها. عند النجاح يُسجَّل
الحساب في نفس مخزون الأرقام (numbers.json) كرقم "مالك" — نفس ما تفعله بقية
طرق الإضافة في هذا البوت (📱 الأرقام تعرضه بعدها مباشرة).

يحتاج هذا الملف api_id/api_hash المحفوظين مسبقاً (من آخر «📥 سحب الأرقام»
ناجح) — بدونهما لا توجد طريقة لمعرفتهما، فيُطلب من المالك تنفيذ السحب مرة
واحدة أولاً، تماماً كما في ميزة استيراد الجلسات الجاهزة.
"""

from telegram_bot.core import *
from telegram_bot.numbers_import import _load, _save_record
from telegram_bot.session_import import _guess_country

_PENDING = {}  # uid -> {"client": TelegramClient, "phone": str, "phone_code_hash": str}


def _cancel_kb():
    return kb_single("❌ إلغاء", "manadd:cancel")


async def _cleanup(uid: int):
    info = _PENDING.pop(uid, None)
    if info and info.get("client"):
        try:
            await info["client"].disconnect()
        except Exception:
            pass


def _clear_mode(context):
    context.user_data.pop("mode", None)


async def manual_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = update.effective_user.id
    if uid != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await _cleanup(uid)
    db = _load()
    if not db.get("api_id") or not db.get("api_hash"):
        await query.edit_message_text(
            "⚠️ لا توجد بيانات اتصال (API) محفوظة بعد.\n"
            "اضغط «📥 سحب الأرقام» مرة واحدة فقط (حتى لو لم توجد أرقام بعد — "
            "المهم أنها تحفظ api_id/api_hash)، ثم أعد المحاولة.",
            reply_markup=kb_single("🔙 الأرقام", "numbers_browse"))
        return
    context.user_data["mode"] = "manadd_phone"
    await query.edit_message_text(
        "➕ *إضافة رقم يدويًا*\n\n"
        "أرسل رقم الحساب بالصيغة الدولية (مثال: `+9647xxxxxxxx`).",
        parse_mode=ParseMode.MARKDOWN, reply_markup=_cancel_kb())


async def manual_add_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from telegram_bot.numbers_import import numbers_browse
    query = update.callback_query
    uid = update.effective_user.id
    if uid != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await _cleanup(uid)
    _clear_mode(context)
    await numbers_browse(update, context)


async def handle_manual_add_phone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = (update.message.text or "").strip()
    phone = text if text.startswith("+") else ("+" + text.lstrip("+"))
    if not re.fullmatch(r"\+\d{7,15}", phone):
        await update.message.reply_text(
            "❌ رقم غير صالح. أرسل الرقم بالصيغة الدولية (مثال: `+9647xxxxxxxx`).",
            parse_mode=ParseMode.MARKDOWN, reply_markup=_cancel_kb())
        return

    db = _load()
    api_id, api_hash = db.get("api_id"), db.get("api_hash")
    if not api_id or not api_hash:
        _clear_mode(context)
        await update.message.reply_text("⚠️ بيانات الاتصال غير متوفرة. اضغط «📥 سحب الأرقام» أولاً.")
        return

    from telethon import TelegramClient
    from telethon.sessions import StringSession

    msg = await update.message.reply_text("⏳ جاري إرسال كود التحقق...")
    client = TelegramClient(StringSession(), int(api_id), api_hash)
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        sent = await asyncio.wait_for(client.send_code_request(phone), timeout=20)
    except Exception as e:
        try:
            await client.disconnect()
        except Exception:
            pass
        _clear_mode(context)
        await msg.edit_text(f"❌ تعذّر إرسال الكود: {type(e).__name__}: {str(e)[:150]}")
        return

    _PENDING[uid] = {"client": client, "phone": phone, "phone_code_hash": sent.phone_code_hash}
    context.user_data["mode"] = "manadd_code"
    await msg.edit_text(
        f"📨 أُرسل كود التحقق إلى `{phone}` (داخل تيليجرام نفسه عادةً، أو رسالة نصية).\n\n"
        "أرسل الكود الآن.",
        parse_mode=ParseMode.MARKDOWN, reply_markup=_cancel_kb())


async def handle_manual_add_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    info = _PENDING.get(uid)
    if not info:
        _clear_mode(context)
        await update.message.reply_text("⚠️ انتهت الجلسة. ابدأ من جديد من «📱 الأرقام ← ➕ إضافة رقم يدويًا».")
        return

    code = re.sub(r"\D", "", update.message.text or "")
    if not code:
        await update.message.reply_text("❌ أرسل الكود أرقامًا فقط، كما وصلك.", reply_markup=_cancel_kb())
        return

    from telethon.errors import (SessionPasswordNeededError, PhoneCodeInvalidError,
                                  PhoneCodeExpiredError)
    client, phone = info["client"], info["phone"]
    try:
        await asyncio.wait_for(
            client.sign_in(phone=phone, code=code, phone_code_hash=info["phone_code_hash"]),
            timeout=20)
    except SessionPasswordNeededError:
        context.user_data["mode"] = "manadd_password"
        await update.message.reply_text(
            "🔐 هذا الحساب محمي بكلمة مرور (2FA).\nأرسل كلمة المرور الآن للتحقق منها.",
            reply_markup=_cancel_kb())
        return
    except (PhoneCodeInvalidError, PhoneCodeExpiredError):
        await update.message.reply_text(
            "❌ الكود غير صحيح أو منتهي الصلاحية. أرسل الكود الصحيح مرة أخرى.",
            reply_markup=_cancel_kb())
        return
    except Exception as e:
        await _cleanup(uid)
        _clear_mode(context)
        await update.message.reply_text(f"❌ فشل تسجيل الدخول: {type(e).__name__}: {str(e)[:150]}")
        return

    await _finish_login(update, context, uid)


async def handle_manual_add_password(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    info = _PENDING.get(uid)
    if not info:
        _clear_mode(context)
        await update.message.reply_text("⚠️ انتهت الجلسة. ابدأ من جديد من «📱 الأرقام ← ➕ إضافة رقم يدويًا».")
        return

    password = (update.message.text or "").strip()
    from telethon.errors import PasswordHashInvalidError
    try:
        await asyncio.wait_for(info["client"].sign_in(password=password), timeout=20)
    except PasswordHashInvalidError:
        await update.message.reply_text("❌ كلمة المرور غير صحيحة. أرسلها مرة أخرى.", reply_markup=_cancel_kb())
        return
    except Exception as e:
        await _cleanup(uid)
        _clear_mode(context)
        await update.message.reply_text(f"❌ فشل تسجيل الدخول: {type(e).__name__}: {str(e)[:150]}")
        return

    await _finish_login(update, context, uid, twofa_password=password)


async def _finish_login(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int,
                          twofa_password: str | None = None):
    info = _PENDING.get(uid)
    client = info["client"]
    try:
        me = await asyncio.wait_for(client.get_me(), timeout=15)
        phone = ("+" + str(getattr(me, "phone", "") or "").lstrip("+")) if (me and getattr(me, "phone", None)) \
            else info["phone"]
        session_str = client.session.save()
    except Exception as e:
        await _cleanup(uid)
        _clear_mode(context)
        await update.message.reply_text(f"❌ تعذّر إتمام تسجيل الدخول: {type(e).__name__}: {str(e)[:150]}")
        return

    rid = f"own:{phone}"
    rec = {
        "phone": phone,
        "session": session_str,
        "twofa": twofa_password or "",
        "country": _guess_country(phone),
        "added_at": datetime.now(timezone.utc).isoformat(),
        "owner": True,
        "twofa_reset_date": None,
    }
    try:
        _save_record(rid, rec)
    except Exception as e:
        logger.warning("manual_add: تعذّر حفظ السجل %s: %s", phone, e)

    await _cleanup(uid)
    _clear_mode(context)
    extra = f"\n🔐 كلمة 2FA المسجَّلة: نفس التي أدخلتها الآن." if twofa_password else "\nℹ️ لا يوجد 2FA على هذا الحساب حالياً."
    await update.message.reply_text(
        f"✅ تم تسجيل الدخول بنجاح وإضافة الحساب `{phone}` إلى مخزون الأرقام (كرقم مالك)."
        f"{extra}\n\nيمكنك رؤيته الآن من «📱 الأرقام».",
        parse_mode=ParseMode.MARKDOWN)


__all__ = [
    "manual_add_start", "manual_add_cancel",
    "handle_manual_add_phone", "handle_manual_add_code", "handle_manual_add_password",
]
