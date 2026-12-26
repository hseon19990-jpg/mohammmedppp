"""سوق الأعضاء: عضو يعرض حسابه للبيع وعضو آخر يشتريه من البوت.

قاعدة أمان أساسية: البوت لا يطرد أي جهاز من حساب البائع عند عرضه (الطرد فقط بعد قبول
العرض: عند البيع، أو بزر المالك على عرض منشور). البائع هو من
يسجّل الخروج من أجهزته، ولا يُعرض الحساب إلا إذا كانت جلسة البوت هي الوحيدة.
فمن أخذ كود ضحية لا يستطيع إخراج الضحية من حسابها عبر البوت.

البائع يستطيع الاسترجاع ما دام الحساب لم يُبع.

المشتري يدفع ضعف سعر البائع، ويصل البائع سعره فور الشراء. قبل الخصم يفحص البوت
الحساب: المحذوف/المحظور كلياً أو المجمّد لا يُباع (تقييد السبام وحده لا يمنع البيع).
هذه الأرقام في ملف مستقل
(member_market.json) فلا يراها بوت النشر ولا قسم «الأرقام».
"""

import email
import email.policy
from contextlib import asynccontextmanager

from telegram_bot.core import *
from telegram_bot.core import get_imap_host
from decimal import Decimal, ROUND_CEILING

from telegram import LabeledPrice
from telegram_bot.numbers_import import _load as _load_numbers, _save as _save_numbers
from telegram_bot.session_import import _guess_country
from telegram_bot.store import _tg_lion_restore_balances, _tg_lion_undo_debit

MARKET_DB = DATA_DIR / "member_market.json"
PRICE_MULTIPLIER = 2        # سعر المشتري = سعر البائع × 2
MIN_PRICE_CENTS = 1         # أصغر وحدة يدعمها رصيد البوت
MAX_PRICE_CENTS = 100000    # حد أمان فقط
PENDING_TTL = 3600          # مهلة تسجيل الخروج قبل إلغاء العرض غير المكتمل
PAGE_SIZE = 20
OWN_CHECK_TTL = 600         # مدة الاعتماد على فحص رقم المالك في القائمة
OWN_RECHECK = 3600          # إعادة فحص أرقام المالك المنشورة
_OWN_CHECKED = {}           # مفتاح الرقم -> (وقت الفحص، بصمة الجلسة والرمز، النتيجة)

_BUSY = set()               # عروض عليها عملية جارية: تمنع بيع/سحب الرقم مرتين
_USER_LOCKS = {}            # يحفظ ترتيب رسائل العضو الواحد
# عمليات تتصل بتيليجرام أو الإيميل: تعمل بالخلفية حتى لا يتوقف البوت لباقي الأعضاء
_SLOW_ACTIONS = {"verify", "withdraw", "buy", "code", "done", "release", "kick", "own"}
_LOGINS = {}                # uid -> {"client", "phone", "hash", "price"}
_ACTIVE = ("pending", "listed", "returning", "suspended")


# ==================== التخزين ====================
def _db() -> dict:
    data = load_json(MARKET_DB)
    data.setdefault("listings", {})
    data.setdefault("banned", [])
    return data


def _save(data: dict):
    save_json(MARKET_DB, data)


def _update(lid: str, **fields) -> dict:
    data = _db()
    data["listings"][lid].update(fields)
    _save(data)
    return data["listings"][lid]


def _get(lid: str) -> Optional[dict]:
    return _db()["listings"].get(lid)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _visible() -> bool:
    return load_config().get("member_market_enabled", True)


def buyer_price_cents(item: dict) -> int:
    """سعر العرض بالسنت: ما حدده المالك، وإلا ضعف سعر البائع."""
    return item.get("display_cents") or item["price_cents"] * PRICE_MULTIPLIER


def buyer_price_stars(item: dict) -> int:
    return item.get("display_stars") or item["price_cents"] * PRICE_MULTIPLIER


async def _wipe(client) -> bool:
    """يمسح كل المحادثات وجهات الاتصال من هذا الحساب فقط (لا يحذف عند الطرف الآخر)."""
    from telethon.tl.functions.contacts import (
        DeleteContactsRequest, GetContactsRequest, ResetSavedRequest)

    async def run():
        async for dialog in client.iter_dialogs():
            await client.delete_dialog(dialog, revoke=False)
        contacts = await client(GetContactsRequest(hash=0))
        if getattr(contacts, "users", None):
            await client(DeleteContactsRequest(id=contacts.users))
        await client(ResetSavedRequest())

    try:
        await asyncio.wait_for(run(), timeout=180)
        return True
    except Exception as exc:
        logger.warning("market: wipe failed (%s)", type(exc).__name__)
        return False


def _money(cents: int) -> str:
    return f"{cents / 100:.2f}$"


def _blocked(uid: int) -> str:
    if not _visible():
        return "⚠️ سوق الأعضاء متوقف حالياً."
    if get_any_restriction_message(get_user(uid)):
        return "🚫 حسابك مقيّد حالياً."
    return ""


# ==================== تيليجرام (Telethon) ====================
def _api():
    db = _load_numbers()
    return db.get("api_id"), db.get("api_hash")


def _new_client(session: str = ""):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    api_id, api_hash = _api()
    return TelegramClient(StringSession(session), int(api_id), api_hash)


@asynccontextmanager
async def _client(record: dict):
    client = _new_client(dec(record["session"]))
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        yield client
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def _session_count(client) -> int:
    """عدد الأجهزة المسجلة على الحساب (0 = جلسة البوت انتهت)."""
    from telethon.tl.functions.account import GetAuthorizationsRequest
    if not await asyncio.wait_for(client.is_user_authorized(), timeout=15):
        return 0
    result = await asyncio.wait_for(client(GetAuthorizationsRequest()), timeout=20)
    return len(result.authorizations)


async def _kick_others(client) -> bool:
    """يطرد كل الجلسات عدا جلسة البوت. True فقط إذا صارت هي الوحيدة.
    تيليجرام يمنع الطرد من جلسة عمرها أقل من 24 ساعة."""
    from telethon.tl.functions.auth import ResetAuthorizationsRequest
    if await _session_count(client) == 1:
        return True
    try:
        await asyncio.wait_for(client(ResetAuthorizationsRequest()), timeout=20)
    except Exception as exc:
        logger.warning("market: kick failed (%s)", type(exc).__name__)
    return await _session_count(client) == 1


async def _password_info(client):
    from telethon.tl.functions.account import GetPasswordRequest
    return await asyncio.wait_for(client(GetPasswordRequest()), timeout=20)


async def _health(client) -> str:
    """ok / dead (محذوف أو محظور كلياً) / frozen (مجمّد) / unknown (تعذر الفحص).
    تقييد السبام لا يمنع الإرسال للرسائل المحفوظة فيبقى ok."""
    from telethon.tl.functions.help import GetAppConfigRequest
    try:
        if not await _session_count(client):
            return "dead"
        me = await asyncio.wait_for(client.get_me(), timeout=15)
        if me is None or getattr(me, "deleted", False):
            return "dead"
        config = await asyncio.wait_for(client(GetAppConfigRequest(hash=0)), timeout=20)
        values = getattr(getattr(config, "config", None), "value", None) or []
        if any(getattr(v, "key", "") == "freeze_since_date" for v in values):
            return "frozen"
        message = await asyncio.wait_for(client.send_message("me", "✅ فحص"), timeout=20)
        try:
            await asyncio.wait_for(client.delete_messages("me", [message.id]), timeout=15)
        except Exception:
            pass
        return "ok"
    except Exception as exc:
        error = f"{type(exc).__name__} {exc}".upper().replace("_", "")
        if "FROZEN" in error:
            return "frozen"
        if any(x in error for x in ("DEACTIVATED", "PHONENUMBERBANNED", "AUTHKEYUNREGISTERED", "SESSIONREVOKED")):
            return "dead"
        logger.warning("market: health check failed (%s)", type(exc).__name__)
        return "unknown"


# ==================== واجهة ====================
async def _show(update: Update, text: str, rows: list):
    markup = kb_column(rows)
    query = update.callback_query
    if query:
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        except Exception as exc:
            if "not modified" not in str(exc).lower():
                raise
    else:
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


_HOME = ("🔙 رجوع", "mm:home")
_SHOP = ("🔙 أرقام التلقائي", "mm:browse:0")
_NOTE = "عند شرائك من هذه الأرقام يسلّمك البوت الرقم تلقائياً مع كود الدخول ورمز التحقق."


async def _home(update, context):
    await _show(update, (
        "📤 <b>بيع رقم</b>\n\n"
        "يصلك سعرك كاملاً فور بيع الرقم."), [
        ("📤 اعرض رقماً للبيع", "mm:sell"),
        ("📋 عروضي", "mm:mine"),
        ("📦 مشترياتي", "mm:bought"),
        ("🔙 رجوع", "tg_lion_type_menu"),
    ])


async def _drop_login(uid: int):
    """يلغي محاولة دخول لم تكتمل (قبل قبول الكود/كلمة المرور فقط)."""
    info = _LOGINS.pop(uid, None)
    if info:
        try:
            await info["client"].disconnect()
        except Exception:
            pass


# ==================== إيميلات الاسترداد (يضيفها المالك) ====================
def _fetch_mail_code_sync(address: str, app_password: str, start_uid: int = None):
    """بدون start_uid: يعيد رقم أول رسالة قادمة. ومعه: يعيد كود تيليجرام الجديد أو None."""
    host, port = get_imap_host(address)
    with imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=15) as imap:
        imap.login(address, app_password)
        imap.select("INBOX", readonly=True)
        if start_uid is None:
            _, data = imap.uid("search", None, "ALL")
            return int((data[0].split() or [b"0"])[-1]) + 1
        _, data = imap.uid("search", None, f'(UID {start_uid}:* FROM "telegram")')
        for uid in reversed(data[0].split()):
            if int(uid) < start_uid:
                continue
            _, parts = imap.uid("fetch", uid, "(BODY.PEEK[])")
            message = email.message_from_bytes(parts[0][1], policy=email.policy.default)
            body = message.get_body(preferencelist=("plain", "html"))
            text = str(message.get("subject", "")) + " " + re.sub(
                r"<[^>]+>", " ", body.get_content() if body else "")
            match = re.search(r"(?<![\w#])(\d{5,6})(?!\w)", text)
            if match:
                return match.group(1)
    return None


async def _replace_recovery_email(client, password: str):
    """يستبدل بريد الاسترداد بأحد إيميلات البوت ويؤكده تلقائياً."""
    boxes = _db().get("emails", [])
    box = secrets.choice(boxes)
    address, app_password = box["address"], dec(box["password"])
    start = await asyncio.to_thread(_fetch_mail_code_sync, address, app_password)

    async def read_code(length):
        for _ in range(30):
            await asyncio.sleep(1)
            code = await asyncio.to_thread(_fetch_mail_code_sync, address, app_password, start)
            if code:
                return code
        raise TimeoutError("recovery code did not arrive")

    await asyncio.wait_for(client.edit_2fa(
        current_password=password, new_password=password,
        email=address, email_code_callback=read_code), timeout=90)


async def _try_recovery_email(client, password: str) -> bool:
    """يغيّر بريد الاسترداد أو يضيف واحداً. عند الفشل تُتخطى الخطوة."""
    if not password or not _db().get("emails"):
        return False
    try:
        await _replace_recovery_email(client, password)
        return True
    except Exception as exc:
        logger.warning("market: recovery email skipped (%s)", type(exc).__name__)
        try:
            from telethon.tl.functions.account import CancelPasswordEmailRequest
            await asyncio.wait_for(client(CancelPasswordEmailRequest()), timeout=15)
        except Exception:
            pass
        return False


# ==================== البيع ====================
async def _sell_start(update, context):
    uid = update.effective_user.id
    reason = _blocked(uid)
    if not reason and uid in _db()["banned"]:
        reason = "🚫 أنت ممنوع من البيع في السوق."
    if not reason and not all(_api()):
        reason = "⚠️ البيع غير متاح حالياً، تواصل مع الإدارة."
    if reason:
        await _show(update, reason, [_HOME])
        return
    await _drop_login(uid)
    context.user_data["mm_flow"] = {"step": "price"}
    await _show(update, (
        "💰 أرسل <b>السعر</b> الذي تريد استلامه بالدولار (مثال: <code>0.2</code> أي 20 سنتاً).\n"
        "سيُعرض للمشتري بضعفه.\n\n"
        "⚠️ بِع حساباً أنشأته أنت فقط. عند بيعه تُمسح كل محادثاته وجهات اتصاله "
        "نهائياً."),
        [("❌ إلغاء", "mm:abort")])


def _background(context, update, coroutine):
    context.application.create_task(coroutine, update=update)


async def market_handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    flow = context.user_data.get("mm_flow")
    if not isinstance(flow, dict):
        return False
    uid = update.effective_user.id
    if flow["step"] in ("email", "own_cents", "own_stars") and uid != OWNER_ID:
        return False

    async def run():
        async with _USER_LOCKS.setdefault(uid, asyncio.Lock()):
            try:
                await _handle_text(update, context)
            except Exception:
                logger.exception("market text step failed")
                await _notify(context, uid, "⚠️ تعذر تنفيذ العملية الآن، حاول بعد قليل.", [_HOME])

    _background(context, update, run())
    return True


async def _handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    flow = context.user_data.get("mm_flow")
    if not isinstance(flow, dict):
        return False
    uid = update.effective_user.id
    text = (update.message.text or "").strip()
    cancel = [("❌ إلغاء", "mm:abort")]
    step = flow["step"]
    if step == "why":
        await _dispute_text(update, context, flow["lid"], text)
        return True
    if step in ("own_cents", "own_stars"):
        if uid != OWNER_ID:
            return False
        await _price_text(update, context, flow, text)
        return True
    if step == "email":
        if uid != OWNER_ID:
            return False
        try:
            await update.message.delete()
        except Exception:
            pass
        address, _, app_password = text.partition(":")
        address, app_password = address.strip().lower(), app_password.replace(" ", "")
        ok = False
        if "@" in address and app_password:
            try:
                await asyncio.to_thread(_fetch_mail_code_sync, address, app_password)
                ok = True
            except Exception as exc:
                logger.warning("market: mailbox login failed (%s)", type(exc).__name__)
        if ok:
            data = _db()
            data["emails"] = [x for x in data.get("emails", []) if x["address"] != address]
            data["emails"].append({"address": address, "password": enc(app_password)})
            _save(data)
            context.user_data.pop("mm_flow", None)
        await update.effective_chat.send_message(
            "✅ أُضيف الإيميل." if ok else "❌ تعذر الدخول للإيميل. أرسل: email:app_password",
            reply_markup=kb_column([("🔙 إدارة السوق", "mm:admin")]))
        return True
    reason = _blocked(uid)
    if reason:
        context.user_data.pop("mm_flow", None)
        await _drop_login(uid)
        await _show(update, reason, [_HOME])
        return True

    if step == "price":
        value = text.replace("$", "").replace(",", ".").strip()
        price = 0
        if re.fullmatch(r"\d{1,4}(\.\d{1,8})?", value) and Decimal(value) > 0:
            # الرصيد لا يقبل أقل من سنت، فيُقرَّب للأعلى
            price = int((Decimal(value) * 100).to_integral_value(rounding=ROUND_CEILING))
        if not MIN_PRICE_CENTS <= price <= MAX_PRICE_CENTS:
            await _show(update, "❌ أرسل السعر رقماً، مثل 0.2", cancel)
            return True
        flow.update(step="phone", price=price)
        await _show(update, (
            f"سعرك: <b>{_money(price)}</b>\n\n"
            "📱 أرسل رقم الحساب بالصيغة الدولية (مثال: <code>+9647xxxxxxxxx</code>)."), cancel)
        return True

    if step == "phone":
        phone = "+" + re.sub(r"[\s\-()]", "", text).lstrip("+")
        if not re.fullmatch(r"\+\d{7,15}", phone):
            await _show(update, "❌ رقم غير صالح.", cancel)
            return True
        if any(x["phone"] == phone and x["status"] in _ACTIVE for x in _db()["listings"].values()):
            context.user_data.pop("mm_flow", None)
            await _show(update, "⚠️ هذا الرقم معروض مسبقاً.", [_HOME])
            return True
        await _drop_login(uid)
        client = _new_client()
        try:
            await asyncio.wait_for(client.connect(), timeout=20)
            sent = await asyncio.wait_for(client.send_code_request(phone), timeout=20)
        except Exception as exc:
            logger.warning("market: send code failed (%s)", type(exc).__name__)
            await client.disconnect()
            context.user_data.pop("mm_flow", None)
            await _show(update, "❌ تعذر إرسال الكود. تأكد من الرقم وحاول لاحقاً.", [_HOME])
            return True
        _LOGINS[uid] = {"client": client, "phone": phone, "hash": sent.phone_code_hash,
                        "price": flow["price"]}
        flow["step"] = "code"
        await _show(update, (
            "📨 أرسل <b>كود التحقق</b> الذي وصلك.\n\n"
            "⚠️ اكتبه مع فراغات بين الأرقام (مثال: <code>1 2 3 4 5</code>) وإلا سيلغيه تيليجرام."), cancel)
        return True

    # الكود أو كلمة التحقق: نحذف رسالة العضو من المحادثة
    info = _LOGINS.get(uid)
    try:
        await update.message.delete()
    except Exception:
        pass
    if not info:
        context.user_data.pop("mm_flow", None)
        await update.effective_chat.send_message("⚠️ انتهت الجلسة، ابدأ من جديد.", reply_markup=kb_column([_HOME]))
        return True
    say = lambda t: update.effective_chat.send_message(
        t, parse_mode=ParseMode.HTML, reply_markup=kb_column(cancel))
    from telethon.errors import (SessionPasswordNeededError, PhoneCodeInvalidError,
                                 PasswordHashInvalidError)
    client = info["client"]
    password = ""
    try:
        if step == "code":
            await asyncio.wait_for(client.sign_in(
                phone=info["phone"], code=re.sub(r"\D", "", text),
                phone_code_hash=info["hash"]), timeout=20)
        else:
            password = update.message.text or ""
            await asyncio.wait_for(client.sign_in(password=password), timeout=20)
    except SessionPasswordNeededError:
        flow["step"] = "password"
        await say("🔐 أرسل <b>رمز التحقق بخطوتين (المصادقة)</b>.")
        return True
    except PhoneCodeInvalidError:
        await say("❌ الكود غير صحيح، أرسله مرة أخرى.")
        return True
    except PasswordHashInvalidError:
        await say("❌ رمز المصادقة غير صحيح، أرسله مرة أخرى.")
        return True
    except Exception as exc:
        logger.warning("market: sign in failed (%s)", type(exc).__name__)
        context.user_data.pop("mm_flow", None)
        await _drop_login(uid)
        await update.effective_chat.send_message(
            "❌ فشل تسجيل الدخول (قد يكون الكود منتهياً). ابدأ من جديد.", reply_markup=kb_column([_HOME]))
        return True

    # نحفظ الجلسة فوراً: إن سجّل البائع خروجه ثم أُعيد تشغيل البوت لا يضيع الحساب
    lid = secrets.token_hex(4)
    data = _db()
    data["listings"][lid] = {
        "seller_id": uid, "phone": info["phone"], "price_cents": info["price"],
        "country": _guess_country(info["phone"]), "session": enc(client.session.save()),
        "password": enc(password), "status": "pending", "created_at": _now(),
    }
    _save(data)
    context.user_data.pop("mm_flow", None)
    await _drop_login(uid)
    await update.effective_chat.send_message(
        "✅ تم الدخول. <b>سوف نقوم برفع حسابك، لكن أولاً:</b>\n\n"
        "1️⃣ من تيليجرام: الإعدادات ← الأجهزة ← أنهِ كل الجلسات الأخرى، <b>وأبقِ جلسة البوت</b>.\n"
        "2️⃣ سجّل خروجك من الحساب في جهازك.\n"
        "3️⃣ اضغط الزر بالأسفل.\n\n"
        "يمكنك استرجاع الحساب في أي وقت ما دام لم يُبع. بعد بيعه لا يمكن استرجاعه.",
        parse_mode=ParseMode.HTML, reply_markup=kb_column([
            ("✅ سجلت الخروج، تحقق", f"mm:verify:{lid}"),
            ("❌ إلغاء العرض", f"mm:withdraw:{lid}")]))
    return True


async def _verify(update, context, lid: str, item: dict):
    uid = update.effective_user.id
    retry = [("🔄 تحقق مرة أخرى", f"mm:verify:{lid}"), ("❌ إلغاء العرض", f"mm:withdraw:{lid}")]
    if item["status"] != "pending":
        return
    reason = _blocked(uid)
    if reason or uid in _db()["banned"]:
        await _show(update, reason or "🚫 أنت ممنوع من البيع.", [("↩️ استرجاع حسابي", f"mm:withdraw:{lid}")])
        return
    async with _client(item) as client:
        count = await _session_count(client)
        if count == 0:
            _update(lid, status="cancelled", session="", password="")
            await _show(update, "❌ جلسة البوت أُنهيت. أُلغي العرض.", [_HOME])
            return
        if count > 1:
            await _show(update, f"⚠️ ما زال هناك {count - 1} جلسة أخرى. أنهِها وسجّل خروجك ثم أعد التحقق.", retry)
            return
        health = await _health(client)
        if health != "ok":
            await _show(update, {
                "frozen": "❌ الحساب مجمّد، لا يمكن عرضه. يمكنك استرجاعه.",
                "dead": "❌ الحساب محذوف أو محظور، لا يمكن عرضه.",
            }.get(health, "⚠️ تعذر فحص الحساب، حاول بعد قليل."), retry)
            return
        info = await _password_info(client)
        # لا يمنع أي بريد العرض؛ نسجله فقط ليظهر في تفاصيل الطعن
        _update(lid, login_email_kept=bool(getattr(info, "login_email_pattern", None)))
        has_recovery = getattr(info, "has_recovery", False)
        old = dec(item.get("password", ""))
        new = secrets.token_urlsafe(9)
        # نحفظ الكلمة الجديدة قبل التغيير حتى لا تضيع لو انقطع الاتصال
        _update(lid, password_new=enc(new))
        await asyncio.wait_for(client.edit_2fa(current_password=old or None, new_password=new), timeout=30)
        _update(lid, password=enc(new), password_new="")
        await _show(update, "⏳ جاري تجهيز الحساب...", [])
        replaced = await _try_recovery_email(client, new)
        _update(lid, recovery_replaced=replaced, recovery_kept=has_recovery and not replaced)
        if await _session_count(client) != 1:
            await _show(update, "⚠️ ظهرت جلسة أخرى أثناء التجهيز. أنهِها ثم أعد التحقق.", retry)
            return
    _update(lid, status="listed", listed_at=_now())
    await _show(update, f"✅ حسابك معروض الآن بسعر <b>{_money(item['price_cents'])}</b>.",
                [("📋 عروضي", "mm:mine"), _HOME])


async def _access_screen(update, lid: str, item: dict, note: str = "", buyer: bool = False):
    text = (
        f"📱 الرقم: <code>{item['phone']}</code>\n\n"
        "١) اطلب الدخول بهذا الرقم من تيليجرام.\n"
        "٢) اضغط «إرسال الكود».\n"
        "٣) بعد الدخول اضغط «سجلت الدخول»."
        + (f"\n\n{note}" if note else ""))
    rows = [("📩 إرسال الكود", f"mm:code:{lid}"), ("✅ سجلت الدخول", f"mm:done:{lid}")]
    if buyer and item.get("payout") == "paid" and not item.get("confirmed"):
        rows.append(("⚠️ عندي مشكلة", f"mm:dispute:{lid}"))
    rows.append(("🔙 رجوع", "mm:bought" if buyer else "mm:mine"))
    await _show(update, text, rows)


async def _withdraw(update, context, lid: str, item: dict):
    if item["status"] not in ("pending", "listed", "returning"):
        await _show(update, "⚠️ لا يمكن استرجاع هذا الحساب.", [_HOME])
        return
    async with _client(item) as client:
        count = await _session_count(client)
        if count == 0:
            _update(lid, status="cancelled", session="", password="")
            await _show(update, "⚠️ جلسة البوت منتهية. أُلغي العرض.", [_HOME])
            return
        if item["status"] == "pending" and count > 1:
            # البائع ما زال داخل حسابه: يكفي أن يخرج البوت
            await asyncio.wait_for(client.log_out(), timeout=20)
            _update(lid, status="cancelled", session="", password="")
            await _show(update, "✅ أُلغي العرض وخرج البوت من حسابك.", [_HOME])
            return
    item = _update(lid, status="returning", code_after=_now())
    await _access_screen(update, lid, item, "↩️ أُزيل حسابك من السوق.")


# ==================== الشراء ====================
def _listed(uid: int) -> list:
    return sorted(((k, v) for k, v in _db()["listings"].items()
                   if v["status"] == "listed" and v["seller_id"] != uid),
                  key=lambda kv: (buyer_price_cents(kv[1]), kv[1].get("listed_at", "")))


async def _browse(update, context, page: int):
    reason = _blocked(update.effective_user.id)
    if reason:
        await _show(update, reason, [("🔙 رجوع", "tg_lion_type_menu")])
        return
    countries = {}
    for lid, item in _listed(update.effective_user.id):
        countries.setdefault(item["country"], []).append((lid, item))
    names = sorted(countries)
    page = min(max(page, 0), max(0, (len(names) - 1) // PAGE_SIZE))
    rows = [(f"{name} ({len(countries[name])}) — {_money(buyer_price_cents(countries[name][0][1]))}",
             f"mm:country:{countries[name][0][0]}")
            for name in names[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]
    nav = []
    if page:
        nav.append(("⬅️ السابق", f"mm:browse:{page - 1}"))
    if (page + 1) * PAGE_SIZE < len(names):
        nav.append(("التالي ➡️", f"mm:browse:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append(("📦 مشترياتي", "mm:bought"))
    rows.append(("🔙 رجوع", "tg_lion_type_menu"))
    await _show(update, f"📲 <b>أرقام التلقائي</b>\n\n{_NOTE}\n\n" + ("اختر الدولة:" if names else "📭 لا توجد أرقام حالياً."), rows)


def _masked(phone: str) -> str:
    """يخفي 4 أرقام من الوسط."""
    start = max(1, (len(phone) - 4) // 2)
    return phone[:start] + "••••" + phone[start + 4:]


def _prices(item: dict) -> str:
    return f"⭐{buyer_price_stars(item)} | {_money(buyer_price_cents(item))}"


def _page_of(update) -> int:
    parts = update.callback_query.data.split(":")
    return int(parts[3]) if len(parts) > 3 else 0


def _paged(items: list, page: int, base: str):
    page = min(max(page, 0), max(0, (len(items) - 1) // PAGE_SIZE))
    nav = []
    if page:
        nav.append(("⬅️ السابق", f"{base}:{page - 1}"))
    if (page + 1) * PAGE_SIZE < len(items):
        nav.append(("التالي ➡️", f"{base}:{page + 1}"))
    return items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE], ([nav] if nav else [])


async def _country(update, context, lid: str, item: dict):
    same = [(k, v) for k, v in _listed(update.effective_user.id) if v["country"] == item["country"]]
    if not same:
        await _show(update, "⚠️ نفدت أرقام هذه الدولة.", [_SHOP])
        return
    shown, nav = _paged(same, _page_of(update), f"mm:country:{lid}")
    rows = [(f"{_masked(v['phone'])} — {_prices(v)}", f"mm:view:{k}") for k, v in shown]
    await _show(update, f"🌍 <b>{item['country']}</b> — المتوفر: {len(same)}\n\nاختر الرقم:",
                rows + nav + [_SHOP])


async def _view(update, context, lid: str, item: dict):
    if item["status"] != "listed" or item["seller_id"] == update.effective_user.id:
        await _show(update, "⚠️ هذا الرقم لم يعد متاحاً.", [_SHOP])
        return
    stars = buyer_price_stars(item)
    await _show(update, (
        f"🌍 {item['country']}\n📱 <code>{_masked(item['phone'])}</code>\n"
        f"⭐ السعر بالنجوم: <b>{stars}</b>\n💰 السعر بالرصيد: <b>{_money(buyer_price_cents(item))}</b>\n\n{_NOTE}"),
        [(f"⭐ شراء بـ {stars} نجمة", f"mm:star:{lid}"), ("🛒 شراء بالرصيد", f"mm:buy:{lid}"),
         ("🔙 رجوع", f"mm:country:{lid}"), _SHOP])


async def _buy(update, context, lid: str, item: dict):
    uid = update.effective_user.id
    reason = _blocked(uid)
    if not reason and item["seller_id"] == uid:
        reason = "⚠️ لا يمكنك شراء عرضك."
    if not reason and item["status"] != "listed":
        reason = "⚠️ لم يعد هذا العرض متاحاً."
    if reason:
        await _show(update, reason, [_HOME])
        return
    price = buyer_price_cents(item)
    if spendable_balance_cents(get_user(uid)) < price:
        await _show(update, "❌ رصيدك غير كافٍ.", [("💳 شحن الرصيد", "tasks_topup"), _HOME])
        return
    if not await _ready(update, context, lid, item):
        return
    await _charge_and_deliver(update, context, lid, item, price)


async def _ready(update, context, lid: str, item: dict) -> bool:
    # نفحص الحساب قبل أخذ المال
    async with _client(item) as client:
        health = await _health(client)
        if health == "ok" and getattr(await _password_info(client), "pending_reset_date", None):
            health = "taken"
        if health == "ok" and item.get("owner_rid") \
                and await _own_check(client, dec(item.get("password", ""))) == "bad":
            health = "bad_2fa"
        # قبل تسليم الحساب نطرد كل من فتحه
        if health == "ok" and not await _kick_others(client):
            health = "kick_failed"
    if health == "kick_failed":
        await _notify(context, OWNER_ID, f"⚠️ تعذر طرد الجلسات من <code>{item['phone']}</code>، لم يتم البيع.")
        await _show(update, "⚠️ تعذر تجهيز الحساب الآن. لم يُخصم شيء، حاول لاحقاً.", [_SHOP])
        return False
    if health == "unknown":
        await _show(update, "⚠️ تعذر فحص الحساب الآن. لم يُخصم شيء، حاول بعد قليل.", [_SHOP])
        return False
    if health != "ok":
        if health in ("dead", "bad_2fa"):
            _update(lid, status="cancelled", session="", password="")
        else:
            # المجمّد يعود لصاحبه ليسترجعه؛ وغير ذلك يُوقف لمراجعة المالك
            _update(lid, status="returning" if health == "frozen" else "suspended", code_after=_now())
        await _notify(context, item["seller_id"], f"⚠️ أُزيل حسابك <code>{item['phone']}</code> من السوق: "
                      + {"dead": "محذوف أو محظور.", "bad_2fa": "رمز التحقق المحفوظ لم يعد صحيحاً.", "frozen": "مجمّد. يمكنك استرجاعه من «عروضي»."}
                      .get(health, "لم يعد بيد البوت وحده."))
        await _show(update, "⚠️ هذا الحساب لم يعد صالحاً للبيع. لم يُخصم شيء.", [_SHOP])
        return False
    return True


async def _charge_and_deliver(update, context, lid: str, item: dict, price: int):
    uid = update.effective_user.id
    user_data = get_user(uid)
    regular = money_to_cents(user_data.get("balance", 0))
    admin = money_to_cents(user_data.get("admin_received_balance", 0))
    if not debit_spendable_balance(user_data, price):
        await _show(update, "❌ رصيدك غير كافٍ.", [_HOME])
        return
    regular -= money_to_cents(user_data.get("balance", 0))
    admin -= money_to_cents(user_data.get("admin_received_balance", 0))
    add_transaction(user_data, "purchase", cents_to_money(price), f"سوق الأعضاء: عرض {lid}")
    entry = dict(user_data["transactions"][-1])
    save_user(uid, user_data)
    try:
        item = _update(
            lid, status="sold", buyer_id=uid, sold_at=_now(), code_after=_now(), payout="held", paid_cents=price,
            regular_cents=regular, admin_cents=admin)
    except Exception:
        _tg_lion_undo_debit(uid, price, regular, admin, entry)
        raise
    await _after_sale(update, context, lid, item)


async def _after_sale(update, context, lid: str, item: dict):
    # المسح هنا فقط (بعد البيع وقبل طلب الكود). فشله لا يوقف التسليم
    try:
        async with _client(item) as client:
            await _wipe(client)
    except Exception as exc:
        logger.warning("market: wipe after sale failed (%s)", type(exc).__name__)
    if item.get("owner_rid"):
        numbers = _load_numbers()
        if numbers["records"].pop(item["owner_rid"], None) is not None:
            _save_numbers(numbers)
    try:
        _pay_seller(lid, item)
        item = _get(lid)
    except Exception:
        logger.exception("market: instant payout failed, job will retry (%s)", lid)
    await _notify(context, item["seller_id"], (
        f"💸 تم بيع حسابك <code>{item['phone']}</code>.\n"
        + (f"أُضيف {_money(item['price_cents'])} إلى رصيدك." if item["price_cents"] else "")))
    await _access_screen(update, lid, item, "✅ تم الشراء.", buyer=True)


# ==================== الشراء بالنجوم ====================
async def _star_invoice(update, context, lid: str, item: dict):
    uid = update.effective_user.id
    if _blocked(uid) or item["seller_id"] == uid or item["status"] != "listed":
        await _show(update, "⚠️ لم يعد هذا العرض متاحاً.", [_SHOP])
        return
    stars = buyer_price_stars(item)
    await context.bot.send_invoice(
        chat_id=uid, title="رقم تلقائي", description="رقم تيليجرام بتسليم تلقائي",
        payload=f"mms:{lid}:{stars}", provider_token="", currency="XTR",
        prices=[LabeledPrice("رقم", stars)])


async def market_precheckout(update, context):
    query = update.pre_checkout_query
    _, lid, stars = query.invoice_payload.split(":")
    item = _get(lid)
    ok = bool(item and item["status"] == "listed" and not _blocked(query.from_user.id)
              and buyer_price_stars(item) == int(stars) == query.total_amount)
    await query.answer(ok=ok, error_message=None if ok else "الرقم لم يعد متاحاً أو تغير سعره.")


async def market_star_paid(update, context):
    payment, uid = update.message.successful_payment, update.effective_user.id
    lid = payment.invoice_payload.split(":")[1]
    async def deliver():
        sold = False
        while lid in _BUSY:
            await asyncio.sleep(0.5)
        _BUSY.add(lid)
        try:
            item = _get(lid)
            if item and item["status"] == "listed" and await _ready(update, context, lid, item):
                item = _update(lid, status="sold", buyer_id=uid, sold_at=_now(), code_after=_now(),
                               payout="held", paid_cents=0, star_charge=payment.telegram_payment_charge_id,
                               paid_stars=payment.total_amount)
                sold = True
                await _after_sale(update, context, lid, item)
        except Exception:
            logger.exception("market: star purchase failed (%s)", lid)
        finally:
            _BUSY.discard(lid)
        if not sold:
            await context.bot.refund_star_payment(
                user_id=uid, telegram_payment_charge_id=payment.telegram_payment_charge_id)
            await update.message.reply_text("⚠️ تعذر تسليم الرقم، وأُعيدت نجومك.")

    _background(context, update, deliver())


# ==================== أرقام المالك وتعديل الأسعار ====================
_BACK_ADMIN = ("🔙 إدارة السوق", "mm:admin")


def _own_available() -> list:
    used = {v["phone"] for v in _db()["listings"].values() if v["status"] in _ACTIVE}
    return [(rid, r) for rid, r in _load_numbers()["records"].items()
            if r.get("owner") and r.get("session") and str(r.get("twofa") or "")
            and r.get("phone") not in used]


def _check_error(exc: Exception) -> str:
    error = f"{type(exc).__name__} {exc}".upper().replace("_", "")
    bad = ("PASSWORDHASHINVALID", "DEACTIVATED", "PHONENUMBERBANNED", "AUTHKEYUNREGISTERED",
           "AUTHKEYDUPLICATED", "SESSIONREVOKED", "SESSIONEXPIRED")
    if any(x in error for x in bad):
        return "bad"
    logger.warning("market: owner number check failed (%s)", type(exc).__name__)
    return "unknown"


async def _own_check(client, password: str) -> str:
    """ok فقط إذا كانت جلسة البوت تعمل ورمز 2FA المحفوظ صحيحاً. bad / unknown خلاف ذلك."""
    from telethon.password import compute_check
    from telethon.tl.functions.account import GetPasswordSettingsRequest
    try:
        if not password or not await _session_count(client):
            return "bad"
        info = await _password_info(client)
        if not getattr(info, "has_password", False):
            return "bad"
        proof = await asyncio.to_thread(compute_check, info, password)
        await asyncio.wait_for(client(GetPasswordSettingsRequest(password=proof)), timeout=20)
        return "ok"
    except Exception as exc:
        return _check_error(exc)


def _own_targets() -> dict:
    """مفتاح -> (الجلسة المشفرة، رمز 2FA) لأرقام المالك غير المنشورة والمنشورة."""
    targets = {"r" + rid: (enc(r["session"]), str(r.get("twofa") or "")) for rid, r in _own_available()}
    for lid, v in _db()["listings"].items():
        if v.get("owner_rid") and v["status"] == "listed":
            targets["l" + lid] = (v["session"], dec(v.get("password", "")))
    return targets


def _signature(target: tuple) -> tuple:
    return dec(target[0]), target[1]


def _checked(key: str, target: tuple, ttl: int) -> str:
    """نتيجة الفحص المحفوظة، أو "" إن لم توجد أو انتهت أو تغيرت بيانات الرقم."""
    entry = _OWN_CHECKED.get(key)
    if not entry or time.time() - entry[0] > ttl or entry[1] != _signature(target):
        return ""
    return entry[2]


async def _own_refresh(targets: dict):
    """يفحص الأرقام بالتوازي، ويسحب من البيع المنشور الذي فقد جلسته أو رمزه."""
    limit = asyncio.Semaphore(8)

    async def one(key, target):
        async with limit:
            try:
                async with _client({"session": target[0]}) as client:
                    result = await _own_check(client, target[1])
            except Exception as exc:
                result = _check_error(exc)
        _OWN_CHECKED[key] = (time.time(), _signature(target), result)
        if result == "bad" and key[0] == "l" and key[1:] not in _BUSY:
            item = _get(key[1:])
            if item and item["status"] == "listed":
                _update(key[1:], status="cancelled", session="", password="")

    await asyncio.gather(*(one(k, t) for k, t in targets.items()))


def _own_items() -> dict:
    """أرقام المالك: غير المنشورة (r...) والمنشورة (l...)."""
    targets = _own_targets()
    # لا يظهر غير المنشور إلا إذا نجح فحص جلسته ورمزه
    items = {"r" + rid: (r["phone"], False) for rid, r in _own_available()
             if _checked("r" + rid, targets["r" + rid], 10 ** 9) == "ok"}
    for lid, v in _db()["listings"].items():
        if v.get("owner_rid") and v["status"] == "listed":
            items["l" + lid] = (v["phone"], True)
    return items


async def _own_list(update, context, page: int):
    context.user_data["mm_selected"] = []
    targets = _own_targets()
    stale = {k: t for k, t in targets.items() if _checked(k, t, OWN_CHECK_TTL) in ("", "unknown")}
    if stale:
        await _show(update, f"⏳ جاري فحص {len(stale)} رقم...", [])
        await _own_refresh(stale)
    owned = [r for r in _load_numbers()["records"].values() if r.get("owner")]
    no_data = sum(1 for r in owned if not r.get("session") or not str(r.get("twofa") or ""))
    results = [_checked(k, t, 10 ** 9) for k, t in targets.items()]
    note = ""
    if no_data or "bad" in results:
        note += f"\n\n🚫 استُبعد {no_data + results.count('bad')} رقم (بلا جلسة أو بلا رمز تحقق صحيح)."
    if "unknown" in results:
        note += f"\n⚠️ تعذر فحص {results.count('unknown')} رقم، حاول لاحقاً."
    countries = {}
    for key, (phone, _) in _own_items().items():
        countries.setdefault(_guess_country(phone), []).append(key)
    names = sorted(countries)
    shown, nav = _paged(names, page, "mm:own")
    rows = [(f"{name} ({len(countries[name])})", f"mm:ownc:{countries[name][0]}") for name in shown]
    await _show(update, ("اختر الدولة:" if names else "📭 لا توجد أرقام متاحة.") + note,
                rows + nav + [_BACK_ADMIN])


async def _own_select(update, context, action: str, key: str):
    items = _own_items()
    if key not in items:
        await _show(update, "⚠️ تغيرت القائمة، افتحها من جديد.", [("🌍 الدول", "mm:own:0"), _BACK_ADMIN])
        return
    country = _guess_country(items[key][0])
    keys = [k for k, (phone, _) in items.items() if _guess_country(phone) == country]
    selected = [k for k in context.user_data.get("mm_selected", []) if k in keys]
    page = _page_of(update)
    if action == "ownsel":
        selected = [k for k in selected if k != key] if key in selected else selected + [key]
        page = keys.index(key) // PAGE_SIZE
    elif action == "ownall":
        selected = [] if len(selected) == len(keys) else list(keys)
    context.user_data["mm_selected"] = selected
    shown, nav = _paged(keys, page, f"mm:ownc:{key}")
    rows = [(f"{'✅' if k in selected else '▫️'} {items[k][0]}{' 🟢' if items[k][1] else ''}", f"mm:ownsel:{k}")
            for k in shown]
    rows.append(("إلغاء تحديد الكل" if len(selected) == len(keys) else f"✅ تحديد الكل ({len(keys)})",
                 f"mm:ownall:{key}"))
    if selected:
        rows.append((f"💰 حدد السعر للمحدد ({len(selected)})", "mm:ownprice"))
    await _show(update, f"🌍 <b>{country}</b>\nحدد الأرقام (🟢 = منشور، سيتغير سعره):",
                rows + nav + [("🔙 الدول", "mm:own:0"), _BACK_ADMIN])


async def _own_bulk(context, keys: list, cents: int, stars: int) -> str:
    published = repriced = 0
    failed = []
    for key in keys:
        kind, ident = key[0], key[1:]
        busy = ident if kind == "l" else f"own:{ident}"
        if busy in _BUSY:
            failed.append("رقم عليه عملية جارية")
            continue
        _BUSY.add(busy)
        try:
            if kind == "l":
                item = _get(ident)
                if item and item["status"] == "listed":
                    _update(ident, display_cents=cents, display_stars=stars)
                    repriced += 1
                continue
            phone = dict(_own_available()).get(ident, {}).get("phone", ident)
            try:
                result = await _own_publish(context, ident, cents, stars)
            except Exception:
                logger.exception("market: owner bulk publish failed")
                result = "⚠️ تعذر النشر"
            if result.startswith("✅"):
                published += 1
            else:
                failed.append(f"{phone}: {result}")
        finally:
            _BUSY.discard(busy)
    text = f"✅ نُشر: {published}\n✏️ تغير سعره: {repriced}"
    if failed:
        text += f"\n❌ لم يتم: {len(failed)}\n" + "\n".join(html.escape(x) for x in failed[:10])
    return text


async def _ask_price(update, context, **target):
    context.user_data["mm_flow"] = {"step": "own_cents", **target}
    note = "\n\n⚠️ عند البيع تُمسح كل محادثات الرقم وجهات اتصاله نهائياً." if "lid" not in target else ""
    await _show(update, "أرسل السعر <b>بالسنت</b> (مثال: 40):" + note, [("❌ إلغاء", "mm:admin")])


async def _own_publish(context, rid: str, cents: int, stars: int) -> str:
    record = dict(_own_available()).get(rid)
    if not record:
        return "⚠️ الرقم غير متاح."
    password = str(record.get("twofa") or "")
    listing = {"seller_id": OWNER_ID, "owner_rid": rid, "phone": record["phone"], "price_cents": 0,
               "display_cents": cents, "display_stars": stars,
               "country": _guess_country(record["phone"]), "session": enc(record["session"]),
               "password": enc(password), "status": "listed", "created_at": _now(), "listed_at": _now()}
    async with _client(listing) as client:
        check = await _own_check(client, password)
        if check != "ok":
            return ("⚠️ تعذر فحص الرقم الآن." if check == "unknown"
                    else "⚠️ لا توجد جلسة صالحة أو رمز تحقق صحيح لهذا الرقم، لم يُعرض.")
        # رقم المالك: يطرد البوت كل الجلسات الأخرى بنفسه قبل العرض
        if not await _kick_others(client):
            return ("❌ تعذر طرد الجلسات، لم يُنشر الرقم. تيليجرام يمنع الطرد قبل مرور 24 ساعة "
                    "على دخول البوت.")
        info = await _password_info(client)
        if await _health(client) != "ok":
            return "⚠️ الحساب محظور أو مجمّد أو تعذر فحصه."
        replaced = await _try_recovery_email(client, password)
        listing["recovery_replaced"] = replaced
        listing["recovery_kept"] = bool(getattr(info, "has_recovery", False)) and not replaced
    data = _db()
    data["listings"][secrets.token_hex(4)] = listing
    _save(data)
    return "✅ نُشر الرقم في «أرقام التلقائي»."


async def _price_text(update, context, flow: dict, text: str):
    if not text.isdigit() or not 0 < int(text) <= 100000:
        await _show(update, "❌ أرسل رقماً صحيحاً من 1 إلى 100000.", [("❌ إلغاء", "mm:admin")])
        return
    if flow["step"] == "own_cents":
        flow.update(step="own_stars", cents=int(text))
        await _show(update, "الآن أرسل السعر <b>بالنجوم</b> ⭐:", [("❌ إلغاء", "mm:admin")])
        return
    context.user_data.pop("mm_flow", None)
    if "keys" in flow:
        context.user_data.pop("mm_selected", None)
        await _show(update, f"⏳ جاري تجهيز {len(flow['keys'])} رقم...", [])
        await _show(update, await _own_bulk(context, flow["keys"], flow["cents"], int(text)), [_BACK_ADMIN])
        return
    key = f"own:{flow['rid']}" if "rid" in flow else flow["lid"]
    if key in _BUSY:
        await _show(update, "⏳ توجد عملية جارية على هذا الرقم، حاول بعد قليل.", [_BACK_ADMIN])
        return
    _BUSY.add(key)
    try:
        if "rid" in flow:
            await _show(update, "⏳ جاري تجهيز الرقم...", [])
            try:
                result = await _own_publish(context, flow["rid"], flow["cents"], int(text))
            except Exception:
                logger.exception("market: owner publish failed")
                result = "⚠️ تعذر نشر الرقم، حاول لاحقاً."
        else:
            item = _get(flow["lid"])
            if item and item["status"] in ("listed", "suspended", "pending"):
                _update(flow["lid"], display_cents=flow["cents"], display_stars=int(text))
                result = "✅ تم تعديل السعرين."
            else:
                result = "⚠️ لا يمكن تعديل هذا العرض."
    finally:
        _BUSY.discard(key)
    await _show(update, result, [_BACK_ADMIN])


# ==================== استلام الحساب (مشترٍ أو بائع مسترجِع) ====================
def _may_access(uid: int, item: dict) -> bool:
    if item.get("released"):
        return False
    if item["status"] == "returning":
        return uid == item["seller_id"]
    return item["status"] == "sold" and uid == item.get("buyer_id") and item.get("payout") != "refunded"


async def _code(update, context, lid: str, item: dict):
    uid = update.effective_user.id
    if not _may_access(uid, item):
        return
    buyer = item["status"] == "sold"
    health, code = "", ""
    try:
        async with _client(item) as client:
            if await _session_count(client):
                messages = await asyncio.wait_for(client.get_messages(777000, limit=1), timeout=20)
                if messages and messages[0].date >= datetime.fromisoformat(item["code_after"]) - timedelta(minutes=1):
                    match = re.search(r"\b(\d{5,6})\b", messages[0].message or "")
                    code = match.group(1) if match else ""
            if not code:
                health = await _health(client)
    except Exception as exc:
        error = f"{type(exc).__name__} {exc}".upper().replace("_", "")
        if any(x in error for x in ("DEACTIVATED", "PHONENUMBERBANNED", "AUTHKEYUNREGISTERED", "SESSIONREVOKED")):
            health = "dead"
        logger.warning("market: code fetch failed (%s)", type(exc).__name__)
    if code:
        item = _update(lid, code_sent=True)
        password = dec(item.get("password", ""))
        await _access_screen(update, lid, item, (
            f"🔢 كود الدخول: <code>{code}</code>\n"
            f"🔐 رمز التحقق: <code>{html.escape(password) or 'لا يوجد'}</code>"), buyer)
        return
    note = "📭 لم يصل كود بعد. اطلبه من تيليجرام ثم اضغط مرة أخرى."
    if health in ("dead", "frozen"):
        # يُلغى فقط إن لم يستلم المشتري أي كود (وإلا قد يكون هو من أنهى جلسة البوت)
        if buyer and not item.get("code_sent") and not item.get("confirmed"):
            await _cancel_sale(update, context, lid, item, dead=health == "dead")
            return
        note = "⚠️ جلسة البوت انتهت أو الحساب محظور، تواصل مع الدعم."
    await _access_screen(update, lid, item, note, buyer)


async def _refund_sale(context, lid: str, item: dict):
    """يعيد المال للمشتري ويخصم من البائع ما وصله."""
    paid_out = item.get("payout") in ("paid", "disputed")
    _update(lid, payout="refunded")  # أولاً، حتى لا يُرجع مرتين
    share = item["price_cents"]
    if paid_out and share:
        seller = get_user(item["seller_id"])
        seller["balance"] = cents_to_money(money_to_cents(seller.get("balance", 0)) - share)
        add_transaction(seller, "market_reversal", cents_to_money(share), f"إلغاء بيع في السوق: عرض {lid}")
        save_user(item["seller_id"], seller)
        await _notify(context, item["seller_id"], f"❌ أُلغي البيع وخُصم {_money(share)} من رصيدك.")
    if item.get("star_charge"):
        await context.bot.refund_star_payment(
            user_id=item["buyer_id"], telegram_payment_charge_id=item["star_charge"])
        await _notify(context, item["buyer_id"], "↩️ أُعيدت نجومك.")
        return
    price = item["paid_cents"]
    user_data = get_user(item["buyer_id"])
    _tg_lion_restore_balances(user_data, price, item["regular_cents"], item["admin_cents"])
    add_transaction(user_data, "refund", cents_to_money(price), f"استرجاع سوق الأعضاء: عرض {lid}")
    save_user(item["buyer_id"], user_data)
    await _notify(context, item["buyer_id"], f"↩️ أُعيد {_money(price)} إلى رصيدك.")


async def _cancel_sale(update, context, lid: str, item: dict, dead: bool):
    await _refund_sale(context, lid, item)
    # إن بقيت جلسة البوت يعود الحساب لصاحبه ليسترجعه من «عروضي»
    fields = {"status": "cancelled", "session": "", "password": ""} if dead \
        else {"status": "returning", "code_after": _now()}
    _update(lid, auto_cancel=True, **fields)
    text = f"⚠️ الرقم <code>{item['phone']}</code> محظور أو انتهت جلسة البوت، فأُلغيت العملية."
    await _notify(context, OWNER_ID, text + ("\nجلسة البوت منتهية." if dead else ""))
    if item["seller_id"] != OWNER_ID:
        await _notify(context, item["seller_id"], text + ("" if dead else " يمكنك استرجاعه من «عروضي»."))
    await _show(update, "❌ الحساب محظور أو انتهت جلسة البوت، فأُلغيت العملية وأُعيد ما دفعته.", [_SHOP])


async def _logged_in(update, context, lid: str, item: dict):
    """يتأكد من وجود جلسة جديدة؛ عندها يكتمل البيع (أو الاسترجاع)."""
    uid = update.effective_user.id
    if not _may_access(uid, item):
        return
    buyer = item["status"] == "sold"
    async with _client(item) as client:
        count = await _session_count(client)
    if count < 2:
        await _access_screen(update, lid, item, "⚠️ لم أجد جلسة جديدة بعد. سجل الدخول ثم أعد الضغط.", buyer)
        return
    if not buyer:
        await _release(update, context, lid, item)
        return
    item = _update(lid, confirmed=True)
    await _show(update, "✅ تم التأكد من دخولك. هل تريد خروج البوت من الحساب أم بقاءه؟", [
        ("🚪 تسجيل خروج البوت", f"mm:release:{lid}"), ("🤖 إبقاء البوت", f"mm:stay:{lid}")])


async def _stay(update, context, lid: str, item: dict):
    if _may_access(update.effective_user.id, item) and item.get("confirmed"):
        await _show(update, "🤖 سيبقى البوت في الحساب. يمكنك إخراجه لاحقاً من «مشترياتي».",
                    [("📦 مشترياتي", "mm:bought")])


async def _release(update, context, lid: str, item: dict):
    uid = update.effective_user.id
    if not _may_access(uid, item):
        return
    buyer = item["status"] == "sold"
    if buyer and not item.get("confirmed"):
        return
    email_removed = True
    async with _client(item) as client:
        count = await _session_count(client)
        if count == 1:
            # خروج البوت الآن يُضيّع الحساب لأنه الجلسة الوحيدة
            await _access_screen(update, lid, item, "⚠️ لا توجد جلسة غير جلسة البوت. سجل الدخول أولاً.", buyer)
            return
        if count:
            if item.get("recovery_replaced"):
                # لا نترك إيميل البوت على حساب صار لغيره
                try:
                    password = dec(item["password"])
                    await asyncio.wait_for(client.edit_2fa(
                        current_password=password, new_password=password, email=""), timeout=30)
                except Exception as exc:
                    email_removed = False
                    logger.warning("market: recovery email removal failed (%s)", type(exc).__name__)
            await asyncio.wait_for(client.log_out(), timeout=20)
    fields = {"released": True, "session": "", "password": ""}
    if not buyer:
        fields["status"] = "withdrawn"
    password = dec(item.get("password", ""))
    _update(lid, **fields)
    note = "" if email_removed else "\n⚠️ غيّر بريد الاسترداد أيضاً."
    await _show(update, (
        "✅ خرج البوت من الحساب.\n"
        f"🔐 رمز التحقق الحالي: <code>{html.escape(password) or 'لا يوجد'}</code> — غيّره من إعدادات تيليجرام."
        + note), [("🔙 رجوع", "mm:home")])


# ==================== قوائمي ====================
_STATUS = {"pending": "⏳ بانتظار التحقق", "listed": "🟢 معروض", "sold": "💸 مباع",
           "returning": "↩️ قيد الاسترجاع", "suspended": "⏸ موقوف"}


async def _mine(update, context):
    uid = update.effective_user.id
    rows, lines = [], ["📋 <b>عروضي</b>"]
    mine = [(k, v) for k, v in _db()["listings"].items()
            if v["seller_id"] == uid and v["status"] in _STATUS]
    for lid, item in mine[-15:]:
        lines.append(f"<code>{item['phone']}</code> — {_money(item['price_cents'])} — {_STATUS[item['status']]}")
        if item["status"] == "pending":
            rows.append((f"✅ تحقق {item['phone']}", f"mm:verify:{lid}"))
        if item["status"] in ("pending", "listed", "returning"):
            rows.append((f"↩️ استرجاع {item['phone']}", f"mm:withdraw:{lid}"))
    rows.append(_HOME)
    await _show(update, "\n".join(lines) if mine else "📭 لا توجد عروض.", rows)


async def _bought(update, context):
    uid = update.effective_user.id
    rows = [(f"{v['phone']} — " + (f"{v['paid_stars']}⭐" if v.get("paid_stars") else _money(v['paid_cents'])), f"mm:open:{k}")
            for k, v in _db()["listings"].items() if _may_access(uid, v) and v.get("buyer_id") == uid]
    await _show(update, "📦 <b>مشترياتي</b> (البوت ما زال فيها)" if rows else "📭 لا توجد.",
                rows[-15:] + [_HOME])


# ==================== الشكاوى وتحويل الأرباح ====================
async def _notify(context, chat_id: int, text: str, rows: list = None):
    try:
        await context.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML,
                                       reply_markup=kb_column(rows) if rows else None)
    except Exception:
        logger.warning("market: could not notify %s", chat_id)


async def _open_dispute(context, lid: str, item: dict, why: str):
    item = _update(lid, payout="disputed")
    await _notify(context, OWNER_ID, (
        f"📝 سبب الطعن: {html.escape(item.get('dispute_reason') or why)}\n\n"
        f"⚠️ <b>نزاع في سوق الأعضاء</b> — {why}\n\n"
        f"📱 <code>{item['phone']}</code> — دفع المشتري {_money(item['paid_cents'])}\n"
        f"البائع: <code>{item['seller_id']}</code>\nالمشتري: <code>{item['buyer_id']}</code>"),
        [("📄 عرض التفاصيل والقرار", f"mm:case:{lid}")])


def _pay_seller(lid: str, item: dict) -> int:
    """يغيّر الحالة أولاً ثم يضيف الرصيد، فلا يُدفع مرتين."""
    _update(lid, payout="paid", paid_at=_now())
    share = item["price_cents"]
    try:
        seller = get_user(item["seller_id"])
        seller["balance"] = cents_to_money(money_to_cents(seller.get("balance", 0)) + share)
        add_transaction(seller, "market_sale", cents_to_money(share), f"بيع في سوق الأعضاء: عرض {lid}")
        save_user(item["seller_id"], seller)
    except Exception:
        _update(lid, payout=item["payout"])
        raise
    return share


async def market_payout_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        due = {k: t for k, t in _own_targets().items()
               if k[0] == "l" and k[1:] not in _BUSY and not _checked(k, t, OWN_RECHECK)}
        await _own_refresh(dict(list(due.items())[:10]))
    except Exception:
        logger.exception("market: owner numbers recheck failed")
    for lid in list(_db()["listings"]):
        try:
            if lid in _BUSY:
                continue
            _BUSY.add(lid)
            try:
                item = _get(lid)
                age = time.time() - datetime.fromisoformat(item["created_at"]).timestamp()
                if item["status"] == "pending" and age > PENDING_TTL:
                    async with _client(item) as client:
                        count = await _session_count(client)
                        if count > 1:       # البائع ما زال في حسابه: نخرج بأمان
                            await asyncio.wait_for(client.log_out(), timeout=20)
                    if count != 1:
                        _update(lid, status="cancelled", session="", password="")
                    continue
                if item.get("payout") != "held":      # إعادة محاولة تحويل لم يكتمل
                    continue
                share = _pay_seller(lid, item)
                await _notify(context, item["seller_id"], f"✅ أُضيف {_money(share)} إلى رصيدك من بيع حسابك.")
            finally:
                _BUSY.discard(lid)
        except Exception:
            logger.exception("market job failed for listing %s", lid)


async def _dispute(update, context, lid: str, item: dict):
    if item.get("buyer_id") != update.effective_user.id or item.get("payout") != "paid" \
            or item.get("confirmed"):
        await _show(update, "⚠️ لا يمكن تسجيل شكوى لهذا الطلب.", [_HOME])
        return
    context.user_data["mm_flow"] = {"step": "why", "lid": lid}
    await _show(update, "✍️ اكتب مشكلتك بالتفصيل في رسالة واحدة:", [("❌ إلغاء", f"mm:open:{lid}")])


async def _dispute_text(update, context, lid: str, text: str):
    context.user_data.pop("mm_flow", None)
    item = _get(lid)
    if not item or item.get("buyer_id") != update.effective_user.id \
            or item.get("payout") != "paid" or item.get("confirmed"):
        await _show(update, "⚠️ لا يمكن تسجيل شكوى لهذا الطلب.", [_HOME])
        return
    item = _update(lid, dispute_reason=text[:500], disputed_at=_now())
    await _open_dispute(context, lid, item, "شكوى من المشتري")
    await _show(update, "📨 وصلت شكواك للإدارة.", [("📩 فتح الحساب", f"mm:open:{lid}"), _HOME])


async def _resolve(update, context, lid: str, item: dict, refund: bool):
    if item.get("payout") != "disputed":
        await _show(update, "ℹ️ تمت معالجة هذا النزاع.", [])
        return
    if not refund:
        _update(lid, payout="paid")
        await _show(update, "✅ رُفضت الشكوى.", [])
        return
    await _refund_sale(context, lid, item)
    await _show(update, "✅ أُعيد المبلغ للمشتري.", [])


# ==================== لوحة المالك ====================
async def _admin(update, context):
    data = _db()
    live = [(k, v) for k, v in data["listings"].items() if v["status"] in ("listed", "suspended")]
    disputes = [k for k, v in data["listings"].items() if v.get("payout") == "disputed"]
    rows = [("👁️ إيقاف السوق" if _visible() else "👁️ تشغيل السوق", "mm:toggle")]
    for lid, item in live[-20:]:
        mark = "🟢" if item["status"] == "listed" else "⏸"
        rows.append([(f"{mark} {item['phone']}", f"mm:suspend:{lid}"),
                     (("🚫 حظر البائع" if item["seller_id"] not in data["banned"] else "✅ فك الحظر"),
                      f"mm:ban:{lid}")])
        if item["status"] == "listed":
            rows.append((f"🚪 طرد الجلسات من {item['phone']}", f"mm:kick:{lid}"))
    for lid in disputes[-10:]:
        rows.append((f"⚠️ طعن: {data['listings'][lid]['phone']}", f"mm:case:{lid}"))
    rows.append(("🧾 سجل المبالغ المُرجعة", "mm:log"))
    for lid, item in live[-20:]:
        rows.append((f"✏️ {item['phone']} — {_money(buyer_price_cents(item))} | {buyer_price_stars(item)}⭐", f"mm:edit:{lid}"))
    rows.append(("➕ اعرض رقماً من أرقامي", "mm:own:0"))
    rows.append((f"📧 إيميلات الاسترداد ({len(data.get('emails', []))})", "mm:email"))
    rows.append(("🔙 إعدادات المالك", "owner_panel"))
    await _show(update, "🏪 <b>إدارة سوق الأعضاء</b>\nاضغط الرقم لإيقافه أو تشغيله.", rows)


async def _owner_kick(update, context, lid: str, item: dict):
    # للمعروض فقط: المباع والمسترجَع فيهما صاحب الحساب نفسه
    if item["status"] != "listed":
        await _show(update, "⚠️ الطرد متاح للأرقام المعروضة فقط.", [_BACK_ADMIN])
        return
    async with _client(item) as client:
        if not await _session_count(client):
            text = "⚠️ جلسة البوت منتهية على هذا الرقم."
        else:
            before = await _session_count(client)
            if await _kick_others(client):
                text = "✅ لا توجد جلسات أخرى." if before == 1 else f"✅ طُردت {before - 1} جلسة، وبقي البوت وحده."
            else:
                text = "❌ تعذر الطرد. تيليجرام يمنعه قبل مرور 24 ساعة على دخول البوت."
    await _show(update, f"📱 <code>{item['phone']}</code>\n{text}", [_BACK_ADMIN])


# ==================== تفاصيل الطعن وسجل الإرجاع ====================
async def _who(context, uid: int) -> str:
    try:
        chat = await context.bot.get_chat(uid)
        name = html.escape(chat.full_name or "") + (f" @{chat.username}" if chat.username else "")
    except Exception:
        name = ""
    return f'<a href="tg://user?id={uid}">{name.strip() or "فتح الملف"}</a> (<code>{uid}</code>)'


def _paid_text(item: dict) -> str:
    return f"{item['paid_stars']}⭐" if item.get("paid_stars") else _money(item.get("paid_cents", 0))


async def _case(update, context, lid: str, item: dict):
    if not item.get("buyer_id"):
        await _show(update, "⚠️ لا يوجد مشترٍ لهذا العرض.", [_BACK_ADMIN])
        return
    payout = item.get("payout")
    state = {"disputed": "⚠️ طعن بانتظار قرارك", "refunded": "↩️ أُرجع المبلغ للمشتري",
             "paid": "✅ البيع قائم"}.get(payout, str(payout))
    if item.get("reversed_at"):
        state += f" (استعدت المبلغ منه في {item['reversed_at'][:16]})"
    text = (f"📄 <b>تفاصيل العملية</b>\n\n📱 <code>{item['phone']}</code>\n"
            f"👤 المشتري: {await _who(context, item['buyer_id'])}\n"
            f"🏷 البائع: {await _who(context, item['seller_id'])}\n"
            f"💰 دفع المشتري: {_paid_text(item)}\n"
            f"🕒 وقت الشراء: {str(item.get('sold_at', ''))[:16]} UTC\n"
            f"📝 سبب الطعن: {html.escape(item.get('dispute_reason') or 'غير مسجل')}\n"
            f"الحالة: {state}"
            + ("\n⚠️ بريد الاسترداد القديم باقٍ على الحساب." if item.get("recovery_kept") else "")
            + ("\n⚠️ على الحساب بريد دخول يخص البائع." if item.get("login_email_kept") else ""))
    rows = []
    if payout == "disputed":
        rows = [("↩️ أرجِع المبلغ للمشتري", f"mm:ask:{lid}"), ("✅ ارفض الشكوى", f"mm:pay:{lid}")]
    elif payout == "refunded" and not item.get("star_charge") and not item.get("auto_cancel"):
        balance = spendable_balance_cents(get_user(item["buyer_id"]))
        text += f"\n💳 رصيد المشتري الآن: {_money(balance)}"
        rows = [("💰 استعادة المبلغ من المشتري", f"mm:takeask:{lid}")]
    elif item.get("star_charge"):
        text += "\n\nالدفع كان بالنجوم، ولا يمكن سحبها من المشتري بعد إرجاعها."
    await _show(update, text, rows + [("🧾 السجل", "mm:log"), _BACK_ADMIN])


async def _refund_log(update, context):
    items = [(k, v) for k, v in _db()["listings"].items()
             if v.get("payout") == "refunded" or v.get("reversed_at")]
    items.sort(key=lambda kv: kv[1].get("sold_at", ""))
    rows = [(f"{'✅' if v.get('reversed_at') else '↩️'} {v['phone']} — {_paid_text(v)} — {v['buyer_id']}",
             f"mm:case:{k}") for k, v in items[-30:]]
    await _show(update, "🧾 <b>المبالغ المُرجعة</b>\n↩️ أُرجع، ✅ استعدته" if rows else "📭 لا توجد مبالغ مُرجعة.",
                rows + [_BACK_ADMIN])


async def _take_back(update, context, lid: str, item: dict):
    """يعكس إرجاعاً تم بالخطأ: يخصم من المشتري (ولو صار رصيده سالباً) ويعيد للبائع حصته."""
    if item.get("payout") != "refunded" or item.get("star_charge") or item.get("auto_cancel"):
        await _show(update, "ℹ️ لا يمكن تنفيذ الاستعادة لهذه العملية.", [_BACK_ADMIN])
        return
    _update(lid, payout="paid", reversed_at=_now())  # أولاً، حتى لا يُخصم مرتين
    for uid, cents, kind in ((item["buyer_id"], -item["paid_cents"], "market_reversal"),
                             (item["seller_id"], item["price_cents"], "market_sale")):
        if not cents:
            continue
        user = get_user(uid)
        user["balance"] = cents_to_money(money_to_cents(user.get("balance", 0)) + cents)
        add_transaction(user, kind, cents_to_money(abs(cents)), f"تصحيح إرجاع خاطئ: عرض {lid}")
        save_user(uid, user)
    await _notify(context, item["buyer_id"],
                  f"ℹ️ خُصم {_money(item['paid_cents'])} من رصيدك: أُرجع لك سابقاً بالخطأ عن {item['phone']}.")
    if item["price_cents"]:
        await _notify(context, item["seller_id"], f"✅ أُعيد {_money(item['price_cents'])} إلى رصيدك.")
    await _show(update, "✅ خُصم المبلغ من المشتري.", [("🧾 السجل", "mm:log"), _BACK_ADMIN])


# ==================== الموزّع ====================
_OWNER_ACTIONS = {"admin", "toggle", "suspend", "ban", "refund", "pay", "email", "own", "ownc", "ownsel", "ownall", "ownprice", "edit", "case", "ask", "log", "takeask", "take", "kick"}
_ITEM_ACTIONS = {"verify": _verify, "withdraw": _withdraw, "country": _country, "view": _view, "buy": _buy,
                 "code": _code, "done": _logged_in, "stay": _stay, "release": _release,
                 "dispute": _dispute, "star": _star_invoice}


async def market_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parts = update.callback_query.data.split(":")
    action, arg = parts[1], (parts[2] if len(parts) > 2 else "")
    uid = update.effective_user.id
    # أي زر في السوق ينهي خطوة الإدخال الحالية
    context.user_data.pop("mm_flow", None)
    if action != "sell":
        await _drop_login(uid)
    if action in _OWNER_ACTIONS and uid != OWNER_ID:
        return
    async def run():
        try:
            if action in ("home", "abort"):
                await _home(update, context)
            elif action == "sell":
                await _sell_start(update, context)
            elif action == "browse":
                await _browse(update, context, int(arg or 0))
            elif action == "mine":
                await _mine(update, context)
            elif action == "bought":
                await _bought(update, context)
            elif action == "email":
                context.user_data["mm_flow"] = {"step": "email"}
                await _show(update, "📧 أرسل الإيميل وكلمة مرور التطبيق بالشكل:\n<code>email:app_password</code>",
                            [("❌ إلغاء", "mm:admin")])
            elif action == "log":
                await _refund_log(update, context)
            elif action == "own":
                await _own_list(update, context, int(arg or 0))
            elif action in ("ownc", "ownsel", "ownall"):
                await _own_select(update, context, action, arg)
            elif action == "ownprice":
                keys = context.user_data.get("mm_selected", [])
                if keys:
                    await _ask_price(update, context, keys=list(keys))
                else:
                    await _own_list(update, context, 0)
            elif action == "edit":
                await _ask_price(update, context, lid=arg)
            elif action == "admin":
                await _admin(update, context)
            elif action == "toggle":
                config = load_config()
                config["member_market_enabled"] = not _visible()
                save_config(config)
                await _admin(update, context)
            else:
                item = _get(arg)
                if not item:
                    await _show(update, "⚠️ العرض غير موجود.", [_HOME])
                elif action == "open":
                    if _may_access(uid, item):
                        await _access_screen(update, arg, item, buyer=item["status"] == "sold")
                elif action == "kick":
                    await _owner_kick(update, context, arg, item)
                elif action == "case":
                    await _case(update, context, arg, item)
                elif action in ("ask", "takeask"):
                    take = action == "takeask"
                    await _show(update, (
                        f"❓ {'خصم' if take else 'إرجاع'} <b>{_paid_text(item)}</b> "
                        f"{'من' if take else 'إلى'} المشتري <code>{item.get('buyer_id')}</code>؟"),
                        [("✅ نعم", f"mm:{'take' if take else 'refund'}:{arg}"), ("❌ لا", f"mm:case:{arg}")])
                elif action == "take":
                    await _take_back(update, context, arg, item)
                elif action in ("refund", "pay"):
                    await _resolve(update, context, arg, item, action == "refund")
                elif action == "suspend":
                    if item["status"] in ("listed", "suspended"):
                        _update(arg, status="listed" if item["status"] == "suspended" else "suspended")
                    await _admin(update, context)
                elif action == "ban":
                    data = _db()
                    seller = item["seller_id"]
                    if seller in data["banned"]:
                        data["banned"].remove(seller)
                    else:
                        data["banned"].append(seller)
                        for other in data["listings"].values():
                            if other["seller_id"] == seller and other["status"] == "listed":
                                other["status"] = "suspended"
                    _save(data)
                    await _admin(update, context)
                elif action in _ITEM_ACTIONS:
                    # التحقق والاسترجاع للبائع فقط
                    if action in ("verify", "withdraw") and item["seller_id"] != uid:
                        return
                    await _ITEM_ACTIONS[action](update, context, arg, item)
        except Exception:
            logger.exception("market action %s failed", action)
            await _notify(context, uid, "⚠️ تعذر تنفيذ العملية الآن، حاول بعد قليل.", [_HOME])

    if arg and arg in _BUSY:
        await _notify(context, uid, "⏳ توجد عملية جارية على هذا الرقم، انتظر قليلاً.")
        return
    if action not in _SLOW_ACTIONS:
        await run()
        return
    _BUSY.add(arg)

    async def slow():
        try:
            # يظهر للعضو فوراً أن طلبه وصل، وتختفي الأزرار فلا يُضغط مرتين
            await _show(update, "⏳ جاري التنفيذ...", [])
            await run()
        finally:
            _BUSY.discard(arg)

    _background(context, update, slow())


__all__ = ["market_router", "market_handle_text", "market_payout_job"]
