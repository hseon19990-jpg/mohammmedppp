"""سوق الأعضاء: عضو يعرض حسابه للبيع وعضو آخر يشتريه من البوت.

قاعدة أمان أساسية: البوت لا يطرد أي جهاز من حساب البائع أبداً. البائع هو من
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
from telegram_bot.numbers_import import _load as _load_numbers
from telegram_bot.session_import import _guess_country
from telegram_bot.store import _tg_lion_restore_balances, _tg_lion_undo_debit

MARKET_DB = DATA_DIR / "member_market.json"
PRICE_MULTIPLIER = 2        # سعر المشتري = سعر البائع × 2
MIN_PRICE_CENTS = 1         # أصغر وحدة يدعمها رصيد البوت
MAX_PRICE_CENTS = 250       # حد سعر البائع
PENDING_TTL = 3600          # مهلة تسجيل الخروج قبل إلغاء العرض غير المكتمل
PAGE_SIZE = 20

_LOCK = asyncio.Lock()      # يحمي ملف السوق بين أزرار الأعضاء ومهمة التحويل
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


def buyer_price_cents(seller_cents: int) -> int:
    return seller_cents * PRICE_MULTIPLIER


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
_SHOP = ("🔙 أرقام الأعضاء", "mm:browse:0")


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
        for _ in range(10):
            await asyncio.sleep(3)
            code = await asyncio.to_thread(_fetch_mail_code_sync, address, app_password, start)
            if code:
                return code
        raise TimeoutError("recovery code did not arrive")

    await asyncio.wait_for(client.edit_2fa(
        current_password=password, new_password=password,
        email=address, email_code_callback=read_code), timeout=90)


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
        "💰 أرسل <b>سعر الحساب</b> الذي تريد بيعه بالدولار (مثال: 0.50).\n\n"
        "⚠️ بِع حساباً أنشأته أنت فقط، وامسح محادثاتك منه قبل العرض."),
        [("❌ إلغاء", "mm:abort")])


async def market_handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    flow = context.user_data.get("mm_flow")
    if not isinstance(flow, dict):
        return False
    uid = update.effective_user.id
    text = (update.message.text or "").strip()
    cancel = [("❌ إلغاء", "mm:abort")]
    step = flow["step"]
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
            async with _LOCK:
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
        if not re.fullmatch(r"\d{1,3}(\.\d{1,2})?", value) or not \
                MIN_PRICE_CENTS <= money_to_cents(value) <= MAX_PRICE_CENTS:
            await _show(update, f"❌ أرسل سعراً بين {_money(MIN_PRICE_CENTS)} و {_money(MAX_PRICE_CENTS)}.", cancel)
            return True
        price = money_to_cents(value)
        flow.update(step="phone", price=price)
        await _show(update, (
            f"سعرك: <b>{_money(price)}</b> — يظهر للمشتري بسعر <b>{_money(buyer_price_cents(price))}</b>\n\n"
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
    async with _LOCK:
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
        if getattr(info, "login_email_pattern", None):
            await _show(update, "⚠️ الحساب مربوط ببريد لتسجيل الدخول. احذفه ثم أعد التحقق.", retry)
            return
        has_recovery = getattr(info, "has_recovery", False)
        if has_recovery and not _db().get("emails"):
            await _show(update, "⚠️ لا يمكن تغيير بريد الاسترداد حالياً. احذفه من حسابك ثم أعد التحقق.", retry)
            return
        old = dec(item.get("password", ""))
        new = secrets.token_urlsafe(9)
        # نحفظ الكلمة الجديدة قبل التغيير حتى لا تضيع لو انقطع الاتصال
        _update(lid, password_new=enc(new))
        await asyncio.wait_for(client.edit_2fa(current_password=old or None, new_password=new), timeout=30)
        _update(lid, password=enc(new), password_new="")
        if has_recovery:
            await _show(update, "⏳ جاري تغيير بريد الاسترداد...", [])
            try:
                await _replace_recovery_email(client, new)
            except Exception as exc:
                logger.warning("market: recovery email change failed (%s)", type(exc).__name__)
                await _show(update, "⚠️ تعذر تغيير بريد الاسترداد. حاول مرة أخرى.", retry)
                return
            _update(lid, recovery_replaced=True)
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
                  key=lambda kv: (kv[1]["price_cents"], kv[1].get("listed_at", "")))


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
    rows = [(f"{name} ({len(countries[name])}) — {_money(buyer_price_cents(countries[name][0][1]['price_cents']))}",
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
    await _show(update, "👥 <b>أرقام الأعضاء</b>\n\nاختر الدولة:" if names else "📭 لا توجد أرقام حالياً.", rows)


async def _country(update, context, lid: str, item: dict):
    same = [(k, v) for k, v in _listed(update.effective_user.id) if v["country"] == item["country"]]
    if not same:
        await _show(update, "⚠️ نفدت أرقام هذه الدولة.", [_SHOP])
        return
    best, cheapest = same[0]
    await _show(update, (
        f"🌍 {cheapest['country']}\n📦 العدد المتوفر: {len(same)}\n"
        f"💰 السعر: <b>{_money(buyer_price_cents(cheapest['price_cents']))}</b>"),
        [("🛒 شراء حساب", f"mm:buy:{best}"), _SHOP])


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
    price = buyer_price_cents(item["price_cents"])
    if spendable_balance_cents(get_user(uid)) < price:
        await _show(update, "❌ رصيدك غير كافٍ.", [("💳 شحن الرصيد", "tasks_topup"), _HOME])
        return
    # نفحص الحساب قبل أخذ المال
    async with _client(item) as client:
        health = await _health(client)
        if health == "ok" and (await _session_count(client) != 1 or
                               getattr(await _password_info(client), "pending_reset_date", None)):
            health = "taken"
    if health == "unknown":
        await _show(update, "⚠️ تعذر فحص الحساب الآن. لم يُخصم شيء، حاول بعد قليل.", [_SHOP])
        return
    if health != "ok":
        if health == "dead":
            _update(lid, status="cancelled", session="", password="")
        else:
            # المجمّد يعود لصاحبه ليسترجعه؛ وغير ذلك يُوقف لمراجعة المالك
            _update(lid, status="returning" if health == "frozen" else "suspended", code_after=_now())
        await _notify(context, item["seller_id"], f"⚠️ أُزيل حسابك <code>{item['phone']}</code> من السوق: "
                      + {"dead": "محذوف أو محظور.", "frozen": "مجمّد. يمكنك استرجاعه من «عروضي»."}
                      .get(health, "لم يعد بيد البوت وحده."))
        await _show(update, "⚠️ هذا الحساب لم يعد صالحاً للبيع. لم يُخصم شيء.", [_SHOP])
        return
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
    try:
        _pay_seller(lid, item)
        item = _get(lid)
    except Exception:
        logger.exception("market: instant payout failed, job will retry (%s)", lid)
    await _notify(context, item["seller_id"], (
        f"💸 تم بيع حسابك <code>{item['phone']}</code>.\n"
        f"أُضيف {_money(item['price_cents'])} إلى رصيدك."))
    await _access_screen(update, lid, item, "✅ تم الشراء.", buyer=True)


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
    async with _client(item) as client:
        if not await _session_count(client):
            await _access_screen(update, lid, item, "⚠️ جلسة البوت انتهت، تواصل مع الدعم.", buyer)
            return
        messages = await asyncio.wait_for(client.get_messages(777000, limit=1), timeout=20)
    note = "📭 لم يصل كود بعد. اطلبه من تيليجرام ثم اضغط مرة أخرى."
    if messages and messages[0].date >= datetime.fromisoformat(item["code_after"]) - timedelta(minutes=1):
        match = re.search(r"\b(\d{5,6})\b", messages[0].message or "")
        if match:
            password = dec(item.get("password", ""))
            note = (f"🔢 كود الدخول: <code>{match.group(1)}</code>\n"
                    f"🔐 رمز التحقق: <code>{html.escape(password) or 'لا يوجد'}</code>")
    await _access_screen(update, lid, item, note, buyer)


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
    rows = [(f"{v['phone']} — {_money(v['paid_cents'])}", f"mm:open:{k}")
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
    _update(lid, payout="disputed")
    await _notify(context, OWNER_ID, (
        f"⚠️ <b>نزاع في سوق الأعضاء</b> — {why}\n\n"
        f"📱 <code>{item['phone']}</code> — دفع المشتري {_money(item['paid_cents'])}\n"
        f"البائع: <code>{item['seller_id']}</code>\nالمشتري: <code>{item['buyer_id']}</code>"),
        [("↩️ أرجِع المبلغ للمشتري", f"mm:refund:{lid}"), ("✅ ارفض الشكوى", f"mm:pay:{lid}")])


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
    for lid in list(_db()["listings"]):
        try:
            async with _LOCK:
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
        except Exception:
            logger.exception("market job failed for listing %s", lid)


async def _dispute(update, context, lid: str, item: dict):
    if item.get("buyer_id") != update.effective_user.id or item.get("payout") != "paid" \
            or item.get("confirmed"):
        await _show(update, "⚠️ لا يمكن تسجيل شكوى لهذا الطلب.", [_HOME])
        return
    await _open_dispute(context, lid, item, "شكوى من المشتري")
    await _show(update, "📨 وصلت شكواك للإدارة.",
                [("📩 فتح الحساب", f"mm:open:{lid}"), _HOME])


async def _resolve(update, context, lid: str, item: dict, refund: bool):
    if item.get("payout") != "disputed":
        await _show(update, "ℹ️ تمت معالجة هذا النزاع.", [])
        return
    if not refund:
        _update(lid, payout="paid")
        await _show(update, "✅ رُفضت الشكوى.", [])
        return
    _update(lid, payout="refunded")
    # المبلغ وصل البائع فوراً فنخصمه منه (قد يصبح رصيده سالباً)
    share = item["price_cents"]
    seller = get_user(item["seller_id"])
    seller["balance"] = cents_to_money(money_to_cents(seller.get("balance", 0)) - share)
    add_transaction(seller, "market_reversal", cents_to_money(share), f"إلغاء بيع في السوق: عرض {lid}")
    save_user(item["seller_id"], seller)
    price = item["paid_cents"]
    user_data = get_user(item["buyer_id"])
    _tg_lion_restore_balances(user_data, price, item["regular_cents"], item["admin_cents"])
    add_transaction(user_data, "refund", cents_to_money(price), f"استرجاع سوق الأعضاء: عرض {lid}")
    save_user(item["buyer_id"], user_data)
    await _notify(context, item["buyer_id"], f"↩️ أُعيد {_money(price)} إلى رصيدك.")
    await _notify(context, item["seller_id"], f"❌ قررت الإدارة إرجاع المبلغ للمشتري، وخُصم {_money(share)} من رصيدك.")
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
    for lid in disputes[-10:]:
        rows.append([(f"↩️ للمشتري {lid}", f"mm:refund:{lid}"), (f"✅ ارفض {lid}", f"mm:pay:{lid}")])
    rows.append((f"📧 إيميلات الاسترداد ({len(data.get('emails', []))})", "mm:email"))
    rows.append(("🔙 إعدادات المالك", "owner_panel"))
    await _show(update, "🏪 <b>إدارة سوق الأعضاء</b>\nاضغط الرقم لإيقافه أو تشغيله.", rows)


# ==================== الموزّع ====================
_OWNER_ACTIONS = {"admin", "toggle", "suspend", "ban", "refund", "pay", "email"}
_ITEM_ACTIONS = {"verify": _verify, "withdraw": _withdraw, "country": _country, "buy": _buy,
                 "code": _code, "done": _logged_in, "stay": _stay, "release": _release,
                 "dispute": _dispute}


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
    try:
        async with _LOCK:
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


__all__ = ["market_router", "market_handle_text", "market_payout_job"]
