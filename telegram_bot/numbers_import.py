"""سحب الأرقام العاملة من بوت الشغلي وتصفحها بعد ذلك.

السحب مرة واحدة (وليس مزامنة مستمرة): زر «📥 سحب الأرقام» في إعدادات الإحالة
يجلب كل الأرقام العاملة حالياً من بوت الشغلي (جلسة صالحة ومصرَّحة فقط) عبر
نقطة /partner/numbers-export، ويحفظها دائمياً هنا. يمكن الضغط عليه أكثر من
مرة لإضافة أرقام جديدة لاحقاً، لكنه لا يعمل في الخلفية تلقائياً.

بعد السحب: زر «📱 الأرقام» في إعدادات المالك يعرضها بترتيب:
👑 أرقام المالك / 👥 أرقام الأعضاء ← 🔐 2FA معروفة / ❓ 2FA مجهولة ←
الدولة ← الرقم ← جلب كود تحقق (مثل بوت الشغلي، عبر قراءة محادثة 777000).

لرقم بكلمة 2FA مجهولة: زر «🚪 طرد كل الجلسات وإعادة تعيين 2FA» يطرد كل
الجلسات الأخرى على الحساب ويبدأ مهلة إعادة تعيين 2FA الرسمية (سبعة أيام
عادة)، ثم مهمة دورية (numbers_twofa_reset_job) تُكمل التعيين تلقائياً بعد
انتهاء المهلة وتضبط كلمة المرور على الكلمة الثابتة الموحّدة.
"""

import asyncio
import io as _io
import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone

from telegram_bot.core import *
from telegram_bot.store import normalize_partner_api_url, get_task_link_key

NUMBERS_DB = DATA_DIR / "numbers.json"
_PAGE_SIZE = 50

# نفس الكلمة الثابتة المستخدمة في بوت الشغلي (قابلة للتغيير عبر متغير بيئة
# TWOFA_PASSWORD إن احتجت كلمة مختلفة في هذا البوت تحديداً).
OWNER_FIXED_2FA_PASSWORD = os.getenv("TWOFA_PASSWORD", "محمد")


def _load() -> dict:
    data = load_json(NUMBERS_DB)
    data.setdefault("records", {})
    return data


def _save(data: dict) -> None:
    save_json(NUMBERS_DB, data)


def _api_base() -> str:
    return normalize_partner_api_url(str(load_config().get("ref2_api_url") or ""))


def _pull_sync() -> dict:
    """يسحب كل صفحات الأرقام العاملة من بوت الشغلي (تزامني، يُستدعى عبر to_thread)."""
    api, key = _api_base(), get_task_link_key()
    if not api or not key:
        return {"ok": False, "error": "no_link"}
    db = _load()
    records = db["records"]
    after_id, added, pages = 0, 0, 0
    api_id = api_hash = ""
    while pages < 400:  # يكفي حتى 20,000 رقم في سحبة واحدة
        pages += 1
        query = urllib.parse.urlencode({"after_id": after_id, "limit": _PAGE_SIZE})
        request = urllib.request.Request(
            f"{api}/partner/numbers-export?{query}",
            headers={"X-Partner-Key": key, "Accept": "application/json",
                     "User-Agent": "emailbot-numbers-pull"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = json.loads(response.read(3_000_000).decode("utf-8"))
        except Exception as exc:
            logger.warning("numbers-export failed (%s)", type(exc).__name__)
            if added == 0 and pages == 1:
                return {"ok": False, "error": "request_failed"}
            break
        if not isinstance(payload, dict):
            break
        api_id = str(payload.get("api_id") or api_id)
        api_hash = str(payload.get("api_hash") or api_hash)
        for item in payload.get("numbers") or []:
            if item.get("sold") or not item.get("session"):
                continue
            rid = str(item.get("id"))
            # نحافظ على أي مهلة إعادة تعيين 2FA محلية كانت قيد الانتظار لهذا
            # الرقم (لا نمسحها بإعادة سحب عادية)، ونحدّث بقية الحقول فقط.
            existing = records.get(rid) or {}
            records[rid] = {
                "phone": item.get("phone") or "",
                "session": item.get("session") or "",
                "twofa": item.get("twofa") or "",
                "country": item.get("country") or "🌍 غير معروفة",
                "added_at": item.get("added_at") or "",
                "owner": bool(item.get("owner")),
                "twofa_reset_date": existing.get("twofa_reset_date") if not item.get("twofa") else None,
            }
            added += 1
        nxt = payload.get("next_after")
        if nxt is None:
            break
        after_id = int(nxt)
    if api_id and api_hash:
        db["api_id"], db["api_hash"] = api_id, api_hash
    db["last_pull_at"] = datetime.now(timezone.utc).isoformat()
    _save(db)
    return {"ok": True, "added": added, "total": len(records)}


async def pull_numbers_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    if not _api_base() or not get_task_link_key():
        await query.answer("⚠️ اضبط رابط API ومفتاح المهام والشحن أولاً.", show_alert=True)
        return
    await query.answer("⏳ جارٍ السحب...")
    await query.edit_message_text("⏳ جارٍ سحب الأرقام من بوت الشغلي...")
    result = await asyncio.to_thread(_pull_sync)
    back = kb_single("🔙 إعدادات الإحالة", "referral_settings")
    if not result.get("ok"):
        await query.edit_message_text(
            "❌ تعذر السحب. تأكد أن بوت الشغلي يعمل وأن رابط API والمفتاح صحيحان.",
            reply_markup=back)
        return
    await query.edit_message_text(
        f"✅ تم السحب.\n\n➕ أرقام جديدة/محدَّثة: {result['added']:,}\n"
        f"📦 إجمالي الأرقام المحفوظة الآن: {result['total']:,}",
        reply_markup=back)


# ==================== التصدير لبوت ستارت ====================
STRAT_EXPORT_FORMAT = "emailbot-numbers-fresh-v1"
STRAT_EXPORT_FILENAME = "emailbot_numbers_fresh.json"
STRAT_EXPORT_TXT_FILENAME = "emailbot_numbers_fresh.txt"
_FRESH_EXPORT_SLEEP = 2.0


def build_strat_export(numbers: list, channels: list) -> bytes:
    """يبني ملف JSON من قائمة أرقام (مُجهَّزة سلفاً بجلسات جديدة طازجة). يُرجع bytes."""
    payload = {
        "format": STRAT_EXPORT_FORMAT,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "note": "كل جلسة هنا جديدة بالكامل (أُنشئت فور التصدير) ولم تُستخدم من قبل؛ "
                "يمكن استيرادها واستخدامها مباشرة بلا حاجة لأي \"أخذ جلسة\" إضافي.",
        "numbers": numbers,
        "forced_channels": [
            {"channel": str(c.get("channel") or ""), "link": str(c.get("link") or "")}
            for c in channels if c.get("channel")
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")


def build_strat_export_txt(numbers: list) -> bytes:
    """نص بسيط: سطر واحد لكل رقم بصيغة phone:session."""
    lines = [f"{n['phone']}:{n['session']}" for n in numbers]
    return ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")


def _exportable_rids(records: dict) -> list:
    return [rid for rid, r in records.items()
            if str(r.get("phone") or "").strip() and str(r.get("session") or "").strip()]


async def numbers_export_strat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """يعرض تأكيداً أولاً: التصدير الآن لا يرسل الجلسات المحفوظة كما هي، بل
    ينشئ لكل رقم جلسة جديدة بالكامل (auth_key مختلف تماماً) ثم يُصدّرها،
    فتصبح الجلسة القديمة المحفوظة ملغاة تلقائياً بعد نجاح العملية."""
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    db = _load()
    eligible = _exportable_rids(db["records"])
    if not eligible:
        await query.answer("⚠️ لا توجد أرقام لها جلسة للتصدير.", show_alert=True)
        return
    if not db.get("api_id") or not db.get("api_hash"):
        await query.answer("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب أولاً.", show_alert=True)
        return
    await query.edit_message_text(
        f"📤 *تصدير لبوت ستارت*\n\n"
        f"سيُنشئ البوت لكل رقم من أصل *{len(eligible):,}* جلسة *جديدة بالكامل* "
        "(مختلفة تماماً عن المحفوظة حالياً) ثم يُصدّرها في ملفين: TXT و JSON.\n\n"
        "ملاحظات:\n"
        "• الجلسة القديمة المحفوظة لكل رقم تُلغى تلقائياً فور نجاح إنشاء الجديدة "
        "(تُطرد كل الجلسات الأخرى على الحساب).\n"
        "• رقم عليه 2FA بكلمة غير معروفة للبوت لن يمكن تجديد جلسته، فيُستثنى من "
        "التصدير وتبقى جلسته المحفوظة كما هي بلا أي تغيير.\n"
        "• العملية تعمل بالخلفية وقد تستغرق وقتاً حسب العدد (نحو ثانيتين لكل رقم)، "
        "وستصلك الملفات هنا عند الانتهاء.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_vertical([
            ("✅ نعم، أنشئ جلسات جديدة وصدّر", "numexport:go"),
            ("❌ إلغاء", "numbers_browse"),
        ]))


async def _fresh_session_for_export(old_session_str: str, twofa_password: str, api_id: str, api_hash: str) -> dict:
    """ينشئ جلسة جديدة بالكامل من جلسة قديمة صالحة (نفس آلية تدوير جلسة
    تيليجرام الرسمية QR-login)، ثم يطرد كل الجلسات الأخرى فور التفعيل، بلا أي
    لمس لكلمة 2FA الحالية (تُستخدم فقط للمصادقة إن كانت موجودة ومعروفة).
    لا يكتب أي شيء في numbers.json — الاستدعاء يتولى ذلك بنفسه.
    يعيد dict: {"ok", "phone", "session", "msg"}.
    """
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.tl.functions.account import GetPasswordRequest
    from telethon.tl.functions.auth import AcceptLoginTokenRequest, ResetAuthorizationsRequest
    from telethon.errors import SessionPasswordNeededError

    old_client = new_client = None
    try:
        old_client = TelegramClient(StringSession(old_session_str), int(api_id), api_hash)
        await asyncio.wait_for(old_client.connect(), timeout=20)
        if not await asyncio.wait_for(old_client.is_user_authorized(), timeout=10):
            return {"ok": False, "phone": None, "session": None, "msg": "الجلسة منتهية الصلاحية أو غير صالحة."}

        try:
            me = await asyncio.wait_for(old_client.get_me(), timeout=15)
            phone = "+" + str(getattr(me, "phone", "") or "").lstrip("+")
        except Exception:
            phone = None

        has_password = False
        try:
            pwd_state = await asyncio.wait_for(old_client(GetPasswordRequest()), timeout=10)
            has_password = bool(getattr(pwd_state, "has_password", False))
        except Exception:
            pass
        if has_password and not twofa_password:
            return {"ok": False, "phone": phone, "session": None, "msg": "2FA موجود وكلمته غير معروفة للبوت."}

        new_client = TelegramClient(StringSession(), int(api_id), api_hash)
        await asyncio.wait_for(new_client.connect(), timeout=20)
        qr_login = await asyncio.wait_for(new_client.qr_login(), timeout=20)
        await asyncio.wait_for(old_client(AcceptLoginTokenRequest(token=qr_login.token)), timeout=15)

        try:
            await asyncio.wait_for(qr_login.wait(), timeout=45)
        except SessionPasswordNeededError:
            try:
                await asyncio.wait_for(new_client.sign_in(password=twofa_password), timeout=15)
            except Exception as exc:
                return {"ok": False, "phone": phone, "session": None,
                        "msg": f"كلمة 2FA المعروفة رُفضت: {str(exc)[:100]}"}
        except asyncio.TimeoutError:
            pass

        authorized = False
        for attempt in range(6):
            try:
                authorized = bool(await asyncio.wait_for(new_client.is_user_authorized(), timeout=10))
            except Exception:
                authorized = False
            if authorized:
                break
            if attempt < 5:
                await asyncio.sleep(5)
        if not authorized:
            return {"ok": False, "phone": phone, "session": None,
                    "msg": "لم تُفعَّل الجلسة الجديدة خلال الوقت المحدد."}

        new_session_str = new_client.session.save()
        try:
            await asyncio.wait_for(new_client(ResetAuthorizationsRequest()), timeout=15)
        except Exception:
            pass  # الجلسة الجديدة أحياناً تكون "حديثة جداً" على الطرد؛ لا يمنع نجاح التصدير
        return {"ok": True, "phone": phone, "session": new_session_str, "msg": "تم."}
    except Exception as exc:
        logger.warning("numbers export: فشل إنشاء جلسة جديدة (%s)", type(exc).__name__)
        return {"ok": False, "phone": None, "session": None, "msg": f"{type(exc).__name__}: {str(exc)[:120]}"}
    finally:
        for c in (old_client, new_client):
            if c:
                try:
                    await c.disconnect()
                except Exception:
                    pass


async def run_fresh_export(bot, rids: list, api_id: str, api_hash: str, channels: list):
    """خلفية: لكل رقم مؤهَّل — ينشئ جلسة جديدة، يحفظها مكان القديمة في
    numbers.json (نفس rid وبقية الحقول كما هي)، ثم يُصدّر كل الناجحة في
    ملفي TXT و JSON ويرسلهما للمالك مع تلخيص."""
    fresh_numbers, failed = [], []
    for rid in rids:
        db = _load()
        rec = db["records"].get(rid)
        if not rec or not rec.get("session"):
            continue
        result = await _fresh_session_for_export(rec["session"], str(rec.get("twofa") or ""), api_id, api_hash)
        phone = result.get("phone") or rec.get("phone") or rid
        if result["ok"] and result["session"]:
            rec["session"] = result["session"]
            _save_record(rid, rec)
            fresh_numbers.append({"phone": rec.get("phone") or phone, "session": result["session"],
                                  "twofa": rec.get("twofa") or "", "country": rec.get("country") or ""})
        else:
            failed.append(f"{phone}: {result.get('msg') or '—'}")
        await asyncio.sleep(_FRESH_EXPORT_SLEEP)

    if not fresh_numbers:
        msg = f"❌ لم يُصدَّر أي رقم (فشل الكل، العدد: {len(failed)})."
        if failed:
            msg += "\n\n" + "\n".join(failed[:15])
            if len(failed) > 15:
                msg += f"\n… و{len(failed) - 15} أخرى."
        try:
            await bot.send_message(OWNER_ID, msg[:4000])
        except Exception:
            pass
        return

    json_bytes = build_strat_export(fresh_numbers, channels)
    txt_bytes = build_strat_export_txt(fresh_numbers)
    json_buf, txt_buf = _io.BytesIO(json_bytes), _io.BytesIO(txt_bytes)
    json_buf.name, txt_buf.name = STRAT_EXPORT_FILENAME, STRAT_EXPORT_TXT_FILENAME
    channel_count = len([c for c in channels if c.get("channel")])
    caption = (
        f"📤 *تصدير جلسات جديدة لبوت ستارت*\n\n"
        f"✅ نجح: *{len(fresh_numbers):,}*  •  ❌ فشل: *{len(failed):,}*\n"
        f"📺 القنوات الإجبارية: {channel_count:,}\n\n"
        "كل جلسة في الملفين جديدة بالكامل ولم تُستخدم من قبل؛ الجلسة القديمة "
        "المحفوظة سابقاً لكل رقم هنا أصبحت ملغاة تلقائياً.\n"
        "TXT: سطر لكل رقم بصيغة phone:session — JSON: نفس البيانات + القنوات الإجبارية.\n"
        "⚠️ يحويان جلسات حقيقية — لا تشاركهما واحذفهما بعد الاستيراد."
    )
    try:
        await bot.send_document(chat_id=OWNER_ID, document=json_buf, filename=STRAT_EXPORT_FILENAME,
                                caption=caption[:1024], parse_mode=ParseMode.MARKDOWN)
        await bot.send_document(chat_id=OWNER_ID, document=txt_buf, filename=STRAT_EXPORT_TXT_FILENAME)
        if failed:
            fail_msg = "❌ الأرقام التي فشل تجديد جلستها (بقيت كما كانت):\n\n" + "\n".join(failed[:25])
            if len(failed) > 25:
                fail_msg += f"\n… و{len(failed) - 25} أخرى."
            await bot.send_message(OWNER_ID, fail_msg[:4000])
    except Exception:
        logger.exception("numbers export: فشل إرسال ملفات التصدير")


# ==================== ملفات tdata (ZIP + TXT) ====================
async def _session_to_tdata(session_str: str, folder: str, api_id: str, api_hash: str) -> None:
    """يحوّل جلسة Telethon إلى مجلد tdata لتليجرام دسكتوب (نفس الجلسة، بلا تسجيل دخول جديد)."""
    from opentele.api import UseCurrentSession
    from opentele.tl import TelegramClient as TDClient
    from telethon.sessions import StringSession

    client = TDClient(StringSession(session_str), api_id=int(api_id), api_hash=api_hash)
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        desktop = await asyncio.wait_for(client.ToTDesktop(flag=UseCurrentSession), timeout=60)
        desktop.SaveTData(folder)
    finally:
        await client.disconnect()


async def build_tdata_zip(numbers: list, api_id: str, api_hash: str):
    """ZIP بداخله <الرقم>/tdata/ لكل جلسة. يُرجع (bytes أو None، أسباب الفشل)."""
    import tempfile
    import zipfile

    buf = _io.BytesIO()
    used, failed = set(), []
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in numbers:
            base = "".join(ch for ch in str(item["phone"]) if ch.isalnum()) or "account"
            name, n = base, 2
            while name in used:
                name, n = f"{base}_{n}", n + 1
            used.add(name)
            folder = os.path.join(tmp, name, "tdata")
            try:
                await _session_to_tdata(item["session"], folder, api_id, api_hash)
            except Exception as exc:
                logger.warning("tdata export failed (%s)", type(exc).__name__)
                failed.append(f"{item['phone']}: {type(exc).__name__}: {str(exc)[:100]}")
                continue
            for path, _dirs, filenames in os.walk(folder):
                for filename in filenames:
                    full = os.path.join(path, filename)
                    archive.write(full, os.path.relpath(full, tmp))
    return (buf.getvalue() if len(failed) < len(numbers) else None), failed


async def _send_session_files(bot, numbers: list) -> None:
    """يرسل للمالك ملف TXT (phone:session) ثم ZIP بمجلدات tdata."""
    async def send(filename: str, data: bytes) -> None:
        buf = _io.BytesIO(data)
        buf.name = filename
        await bot.send_document(chat_id=OWNER_ID, document=buf, filename=filename)

    async def note(text: str) -> None:
        try:
            await bot.send_message(OWNER_ID, text[:4000])
        except Exception:
            logger.exception("sessions export: failed to send a note")

    try:
        await send("extra_sessions.txt", build_strat_export_txt(numbers))
    except Exception:
        logger.exception("sessions export: failed to send txt")
        await note("⚠️ تعذر إرسال ملف TXT. الجلسات محفوظة في مخزون الأرقام.")

    try:
        db = _load()
        data, failed = await build_tdata_zip(numbers, db.get("api_id"), db.get("api_hash"))
        if data:
            await send("tdata.zip", data)
        if failed:
            await note("❌ تعذر تحويل هذه الحسابات إلى tdata:\n" + "\n".join(failed[:20]))
    except Exception as exc:
        logger.exception("sessions export: failed to send tdata")
        await note(f"⚠️ تعذر إرسال tdata: {type(exc).__name__}: {str(exc)[:150]}")


# ==================== التصفح ====================
def _group(records: dict, owner: bool | None = None, known: bool | None = None) -> dict:
    """يُصفّي السجلات: owner=True يعني أرقام المالك فقط (bool(owner) حقل السجل)،
    owner=False يعني أرقام الأعضاء فقط، owner=None يعني بدون تصفية بالملكية.
    نفس المبدأ لـ known (معروفة/مجهولة 2FA)."""
    def _match(r):
        if owner is not None and bool(r.get("owner")) != owner:
            return False
        if known is not None and bool(str(r.get("twofa") or "").strip()) != known:
            return False
        return True
    return {rid: r for rid, r in records.items() if _match(r)}


def _reset_remaining(rec: dict) -> str:
    """الوقت المتبقي لإعادة تعيين 2FA."""
    iso = rec.get("twofa_reset_date")
    if not iso:
        return " | لم تبدأ"
    try:
        when = datetime.fromisoformat(iso)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return " | موعد غير معروف"
    secs = int((when - datetime.now(timezone.utc)).total_seconds())
    if secs <= 0:
        return " | ✅ انتهت المهلة"
    days, rest = divmod(secs, 86400)
    return f" | ⏳ {days}ي {rest // 3600}س"


def _countries(subset: dict) -> list:
    counts = {}
    for r in subset.values():
        counts[r.get("country") or "🌍 غير معروفة"] = counts.get(r.get("country") or "🌍 غير معروفة", 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def _eligible_bulk_unknown(records: dict) -> list:
    """كل الأرقام (مالك وأعضاء معاً) ذات 2FA مجهولة ولم تُجدوَل لها إعادة
    تعيين بعد — هذه هي المجموعة التي يشملها زر الطرد الجماعي العام."""
    return [
        rid for rid, r in records.items()
        if not str(r.get("twofa") or "").strip()
        and not r.get("twofa_reset_date")
        and r.get("session")
    ]


async def numbers_browse(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    records = _load()["records"]
    owner_n = sum(1 for r in records.values() if r.get("owner"))
    member_n = len(records) - owner_n
    bulk_n = len(_eligible_bulk_unknown(records))
    exportable_n = sum(
        1 for r in records.values()
        if str(r.get("phone") or "").strip() and str(r.get("session") or "").strip()
    )
    buttons = [
        (f"👑 أرقام المالك ({owner_n})", "numo:owner"),
        (f"👥 أرقام الأعضاء ({member_n})", "numo:member"),
        ("➕ إضافة رقم يدويًا", "manadd:start"),
    ]
    if owner_n:
        buttons.append(("🆕 جلسات إضافية (اختيار دول/أرقام)", "numaddses_bulk:start"))
    if bulk_n:
        buttons.append((f"🚪 طرد وإعادة تعيين 2FA لكل المجهولة ({bulk_n})", "numbulkkick:confirm"))
    if exportable_n:
        buttons.append((f"📤 تصدير الكل لبوت ستارت ({exportable_n})", "numexport:strat"))
    if records:
        buttons.append(("📨 رسالة من عدة أرقام", "numbcm_start"))
    buttons.append(("🔙 إعدادات المالك", "owner_panel"))
    text = (f"📱 *الأرقام*\n\nإجمالي الأرقام المسحوبة: *{len(records):,}*\n\n"
            "اختر الفئة:" if records else
            "📱 *الأرقام*\n\nلا توجد أرقام مسحوبة بعد.\n"
            "اذهب إلى «🔗 نظام الإحالة ← 📥 سحب الأرقام».")
    if not records:
        buttons = [("➕ إضافة رقم يدويًا", "manadd:start"), ("🔙 إعدادات المالك", "owner_panel")]
    await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))


async def numbers_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    data = query.data
    db = _load()
    records = db["records"]

    if data.startswith("numo:"):
        _, scope = data.split(":")
        owner = scope == "owner"
        subset_all = _group(records, owner=owner)
        known_n = sum(1 for r in subset_all.values() if str(r.get("twofa") or "").strip())
        unknown_n = len(subset_all) - known_n
        label = "👑 أرقام المالك" if owner else "👥 أرقام الأعضاء"
        buttons = [
            (f"🔐 2FA معروفة ({known_n})", f"numf:{scope}:known:0"),
            (f"❓ 2FA مجهولة ({unknown_n})", f"numf:{scope}:unknown:0"),
            ("🔙 الأرقام", "numbers_browse"),
        ]
        text = (f"📱 *{label}* ({len(subset_all):,})\n\nاختر فئة 2FA:" if subset_all
                else f"📱 *{label}*\n\nلا توجد أرقام في هذه الفئة.")
        if not subset_all:
            buttons = [("🔙 الأرقام", "numbers_browse")]
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        return

    if data.startswith("numf:"):
        _, scope, kind, page_s = data.split(":")
        owner = scope == "owner"
        known = kind == "known"
        subset = _group(records, owner=owner, known=known)
        countries = _countries(subset)
        page = max(0, int(page_s))
        size = 16
        pages = max(1, -(-len(countries) // size))
        page = min(page, pages - 1)
        chunk = countries[page * size:(page + 1) * size]
        buttons = [(f"{name} ({n})", f"numc:{scope}:{kind}:{i + page * size}") for i, (name, n) in enumerate(chunk)]
        nav = []
        if page > 0:
            nav.append(("⬅️ السابق", f"numf:{scope}:{kind}:{page - 1}"))
        if page < pages - 1:
            nav.append(("التالي ➡️", f"numf:{scope}:{kind}:{page + 1}"))
        if nav:
            buttons.append(nav)
        if owner and not known:
            kick_n = len(_eligible_owner_unknown_kickable(subset))
            reset_n = len(_eligible_owner_unknown_resettable(subset))
            if kick_n:
                buttons.append([("🚪 طرد كل الجلسات فقط للمجهولة ({})".format(kick_n), "numownerbulk:kick:confirm")])
            if reset_n:
                buttons.append([("🔐 إعادة 2FA فقط للمجهولة ({})".format(reset_n), "numownerbulk:reset:confirm")])
            if reset_n:
                buttons.append([("🚪🔐 طرد + إعادة 2FA للمجهولة ({})".format(reset_n), "numownerbulk:both:confirm")])
        buttons.append(("🔙 رجوع", f"numo:{scope}"))
        owner_label = "👑 أرقام المالك" if owner else "👥 أرقام الأعضاء"
        label = f"{owner_label} — " + ("🔐 2FA معروفة" if known else "❓ 2FA مجهولة")
        text = f"📱 *{label}*\n\nاختر الدولة:" if countries else f"📱 *{label}*\n\nلا توجد دول هنا."
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        return

    if data.startswith("numc:"):
        _, scope, kind, idx_s = data.split(":")
        owner = scope == "owner"
        known = kind == "known"
        subset = _group(records, owner=owner, known=known)
        countries = _countries(subset)
        idx = int(idx_s)
        if idx >= len(countries):
            await query.answer("انتهت صلاحية القائمة، ابدأ من جديد.", show_alert=True)
            return
        country_name = countries[idx][0]
        rows = sorted(((rid, r) for rid, r in subset.items() if (r.get("country") or "🌍 غير معروفة") == country_name),
                      key=lambda kv: kv[1].get("phone") or "")
        buttons = [((r.get("phone") or rid) + ("" if known else _reset_remaining(r)), f"numn:{rid}")
                   for rid, r in rows[:200]]
        buttons.append(("🔙 رجوع", f"numf:{scope}:{kind}:0"))
        await query.edit_message_text(
            f"📱 *{country_name}* ({len(rows)})\n\nاختر رقماً:",
            parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        return

    if data.startswith("numn:"):
        rid = data.split(":", 1)[1]
        rec = records.get(rid)
        if not rec:
            await query.answer("هذا الرقم لم يعد موجوداً.", show_alert=True)
            return
        twofa = (rec.get("twofa") or "").strip()
        owner_note = "👑 رقم مالك" if rec.get("owner") else "👥 رقم عضو"
        buttons = [("📩 جلب كود تحقق", f"numget:{rid}"), ("📨 رسالة لمحادثاته", f"numbc:{rid}")]
        reset_note = ""
        if not twofa:
            pending_iso = rec.get("twofa_reset_date")
            retry_dt = None
            if pending_iso:
                try:
                    retry_dt = datetime.fromisoformat(pending_iso)
                except Exception:
                    retry_dt = None
            if retry_dt:
                days_left = max(0, (retry_dt - datetime.now(timezone.utc)).days)
                reset_note = (f"\n⏳ إعادة تعيين 2FA قيد الانتظار — تبقى تقريباً "
                               f"*{days_left}* يوم (بتاريخ `{retry_dt.strftime('%Y-%m-%d %H:%M UTC')}`).")
                buttons.append(("🔁 تحديث حالة إعادة التعيين", f"numkick:{rid}"))
            else:
                buttons.append(("🚪 طرد كل الجلسات وإعادة تعيين 2FA", f"numkick:{rid}"))
        if rec.get("owner") and rec.get("session"):
            buttons.append(("🔁 تدوير كامل (جلسة جديدة + طرد + إلغاء القديمة)", f"numrotate:{rid}"))
            if twofa:  # الإنشاء الإضافي مقيَّد بالحسابات ذات 2FA معروفة فقط
                buttons.append(("🆕 جلسة إضافية جديدة (بدون طرد أي جلسة)", f"numaddses:{rid}"))
            extra_n = len(rec.get("extra_sessions") or [])
            if extra_n:
                buttons.append((f"📋 الجلسات الإضافية المحفوظة ({extra_n})", f"numsesview:{rid}:0"))
            buttons.append(("🚪 طرد الجلسات فقط", f"numkickonly:{rid}"))
            buttons.append(("📱 الأجهزة المسجلة", f"numdev:{rid}"))
            buttons.append(("✏️ تغيير الاسم", f"numrenm:{rid}"))
            buttons.append(("✏️ تغيير اليوزر", f"numrenu:{rid}"))
        if rec.get("owner"):
            buttons.append(("🏷 عرض للبيع", f"mm:ownadd:{rid}"))
        buttons.append(("🔙 رجوع", "numbers_browse"))
        await query.edit_message_text(
            f"📱 *{rec.get('phone')}*\n\n"
            f"{owner_note}\n"
            f"🌍 الدولة: {rec.get('country')}\n"
            f"🔐 كلمة مرور 2FA: `{twofa or 'غير معروفة'}`\n"
            f"📅 أُضيف: {str(rec.get('added_at'))[:16] or 'غير معروف'}"
            f"{reset_note}",
            parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        return

    if data.startswith("numget:"):
        rid = data.split(":", 1)[1]
        rec = records.get(rid)
        if not rec or not rec.get("session"):
            await query.answer("لا توجد جلسة محفوظة لهذا الرقم.", show_alert=True)
            return
        api_id, api_hash = db.get("api_id"), db.get("api_hash")
        if not api_id or not api_hash:
            await query.answer("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب.", show_alert=True)
            return
        await query.edit_message_text(f"⏳ يتم جلب آخر كود لرقم {rec.get('phone')}...")
        text, buttons = await _fetch_code_screen(rid, rec, api_id, api_hash)
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        return

    if data.startswith("numbulkkick:"):
        _, action = data.split(":", 1)
        eligible = _eligible_bulk_unknown(records)

        if action == "confirm":
            if not eligible:
                await query.answer("لا توجد أرقام مؤهلة الآن.", show_alert=True)
                return
            await query.edit_message_text(
                f"❓ سيُطرد كل الجلسات الأخرى وتُبدأ إعادة تعيين 2FA لـ *{len(eligible)}* "
                "حسابًا دفعة واحدة (كل رقم بـ2FA مجهولة ولم تُجدوَل له إعادة تعيين بعد — "
                "أرقام المالك والأعضاء معًا).\n\n"
                "العملية تعمل بالخلفية وقد تستغرق عدة دقائق حسب العدد، وستصلك رسالة "
                "تلخيصية عند الانتهاء.",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=kb_vertical([
                    ("✅ نعم، نفّذ للكل", "numbulkkick:go"),
                    ("❌ إلغاء", "numbers_browse"),
                ]))
            return

        if action == "go":
            if not eligible:
                await query.answer("لا توجد أرقام مؤهلة الآن.", show_alert=True)
                return
            api_id, api_hash = db.get("api_id"), db.get("api_hash")
            if not api_id or not api_hash:
                await query.answer("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب.", show_alert=True)
                return
            await query.edit_message_text(
                f"⏳ بدأت العملية بالخلفية لـ *{len(eligible)}* حسابًا. ستصلك رسالة "
                "تلخيصية هنا عند الانتهاء.",
                parse_mode=ParseMode.MARKDOWN)
            asyncio.create_task(_bulk_kick_and_reset_all(context.bot, eligible, api_id, api_hash))
            return
        return

    if data.startswith("numownerbulk:"):
        _, mode, action = data.split(":")
        if mode not in ("kick", "reset", "both"):
            return
        owner_records = _group(records, owner=True)
        eligible = (
            _eligible_owner_unknown_kickable(owner_records) if mode == "kick"
            else _eligible_owner_unknown_resettable(owner_records)
        )
        if action == "confirm":
            if not eligible:
                await query.answer("لا توجد أرقام مالك مؤهلة الآن.", show_alert=True)
                return
            await query.edit_message_text(
                f"👑 سيُطبَّق «{_OWNER_BULK_LABELS[mode]}» على *{len(eligible)}* "
                f"رقم مالك (2FA مجهولة فقط).\n\n{_OWNER_BULK_DESC[mode]}.\n\n"
                "العملية تعمل بالخلفية وقد تستغرق عدة دقائق، وستصلك رسالة تلخيصية عند الانتهاء.",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=kb_vertical([
                    ("✅ نعم، نفّذ", f"numownerbulk:{mode}:go"),
                    ("❌ إلغاء", "numf:owner:unknown:0"),
                ]))
            return
        if action == "go":
            if not eligible:
                await query.answer("لا توجد أرقام مالك مؤهلة الآن.", show_alert=True)
                return
            api_id, api_hash = db.get("api_id"), db.get("api_hash")
            if not api_id or not api_hash:
                await query.answer("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب.", show_alert=True)
                return
            await query.edit_message_text(
                f"⏳ بدأت «{_OWNER_BULK_LABELS[mode]}» بالخلفية لـ *{len(eligible)}* رقم مالك. "
                "ستصلك رسالة تلخيصية هنا عند الانتهاء.",
                parse_mode=ParseMode.MARKDOWN)
            asyncio.create_task(_bulk_action_owner_unknown(context.bot, eligible, api_id, api_hash, mode))
            return
        return

    if data.startswith("numexport:"):
        action = data.split(":", 1)[1]
        if action != "go":
            return
        eligible = _exportable_rids(records)
        if not eligible:
            await query.answer("لا توجد أرقام مؤهلة الآن.", show_alert=True)
            return
        api_id, api_hash = db.get("api_id"), db.get("api_hash")
        if not api_id or not api_hash:
            await query.answer("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب.", show_alert=True)
            return
        try:
            channels = get_forced_channels()
        except Exception:
            logger.exception("تعذر قراءة القنوات الإجبارية للتصدير")
            channels = []
        await query.edit_message_text(
            f"⏳ بدأ إنشاء جلسات جديدة وتصديرها لـ *{len(eligible):,}* رقماً بالخلفية. "
            "ستصلك هنا رسالة وملفّا TXT و JSON عند الانتهاء.",
            parse_mode=ParseMode.MARKDOWN)
        asyncio.create_task(run_fresh_export(context.bot, eligible, api_id, api_hash, channels))
        return

    if data.startswith("numkick:"):
        rid = data.split(":", 1)[1]
        rec = records.get(rid)
        if not rec or not rec.get("session"):
            await query.answer("لا توجد جلسة محفوظة لهذا الرقم.", show_alert=True)
            return
        api_id, api_hash = db.get("api_id"), db.get("api_hash")
        if not api_id or not api_hash:
            await query.answer("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب.", show_alert=True)
            return
        await query.edit_message_text(f"⏳ جارٍ طرد كل الجلسات وبدء/تحديث إعادة تعيين 2FA لرقم {rec.get('phone')}...")
        text, buttons = await _kick_and_reset_2fa(rid, rec, api_id, api_hash)
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        return

    if data.startswith("numrotate:"):
        rid = data.split(":", 1)[1]
        rec = records.get(rid)
        if not rec or not rec.get("session"):
            await query.answer("لا توجد جلسة محفوظة لهذا الرقم.", show_alert=True)
            return
        api_id, api_hash = db.get("api_id"), db.get("api_hash")
        if not api_id or not api_hash:
            await query.answer("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب.", show_alert=True)
            return
        await query.edit_message_text(
            f"⏳ جارٍ فتح الجلسة والتحقق منها لرقم {rec.get('phone')}، ثم إنشاء جلسة جديدة "
            "بأي طريقة ممكنة (QR فأولاً، OTP احتياطياً)، تسجيل الدخول بها، طرد كل الجلسات "
            "الأخرى (بما فيها الجلسة الأصلية) — قد يستغرق هذا حتى دقيقتين...")
        text, buttons = await _full_rotate(rid, rec, api_id, api_hash)
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        return

    if data.startswith("numaddses:"):
        rid = data.split(":", 1)[1]
        rec = records.get(rid)
        if not rec or not rec.get("session"):
            await query.answer("لا توجد جلسة محفوظة لهذا الرقم.", show_alert=True)
            return
        api_id, api_hash = db.get("api_id"), db.get("api_hash")
        if not api_id or not api_hash:
            await query.answer("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب.", show_alert=True)
            return
        await query.edit_message_text(
            f"⏳ جارٍ إنشاء جلسة إضافية جديدة لرقم {rec.get('phone')} — الجلسة الأصلية (وأي جلسة أخرى) "
            "تبقى تعمل كما هي، لا طرد لأي شيء...")
        before = len(rec.get("extra_sessions") or [])
        text, buttons = await _create_additional_session(rid, rec, api_id, api_hash)
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        created = (rec.get("extra_sessions") or [])[before:]
        if created:
            await _send_session_files(
                context.bot, [{"phone": rec.get("phone") or rid, "session": created[-1]["session"]}])
        return

    if data.startswith("numsesview:"):
        _, rid, idx_s = data.split(":")
        rec = records.get(rid)
        if not rec:
            await query.answer("هذا الرقم لم يعد موجوداً.", show_alert=True)
            return
        extra = rec.get("extra_sessions") or []
        idx = int(idx_s)
        if not extra:
            await query.answer("لا توجد جلسات إضافية محفوظة.", show_alert=True)
            return
        idx = max(0, min(idx, len(extra) - 1))
        item = extra[idx]
        nav = []
        if idx > 0:
            nav.append(("⬅️ السابقة", f"numsesview:{rid}:{idx - 1}"))
        if idx < len(extra) - 1:
            nav.append(("التالية ➡️", f"numsesview:{rid}:{idx + 1}"))
        buttons = []
        if nav:
            buttons.append(nav)
        buttons.append(("🗑 حذف هذه الجلسة من المخزون", f"numsesdel:{rid}:{idx}"))
        buttons.append(("🔙 رجوع", f"numn:{rid}"))
        await query.edit_message_text(
            f"📋 *جلسة إضافية {idx + 1}/{len(extra)}* لرقم {rec.get('phone')}\n"
            f"📅 أُنشئت: {str(item.get('created_at'))[:16]}\n\n"
            f"`{item.get('session')}`",
            parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        return

    if data.startswith("numsesdel:"):
        _, rid, idx_s = data.split(":")
        rec = records.get(rid)
        if not rec:
            await query.answer("هذا الرقم لم يعد موجوداً.", show_alert=True)
            return
        extra = rec.get("extra_sessions") or []
        idx = int(idx_s)
        if 0 <= idx < len(extra):
            extra.pop(idx)
            rec["extra_sessions"] = extra
            _save_record(rid, rec)
        await query.answer("🗑 حُذفت.")
        if extra:
            # أعد عرض أول جلسة متبقية
            query.data = f"numsesview:{rid}:0"
            await numbers_router(update, context)
        else:
            await query.edit_message_text(
                f"🗑 حُذفت آخر جلسة إضافية محفوظة لرقم {rec.get('phone')}.",
                reply_markup=kb_single("🔙 رجوع", f"numn:{rid}"))
        return

    if data.startswith("numkickonly:"):
        rid = data.split(":", 1)[1]
        rec = records.get(rid)
        if not rec or not rec.get("session"):
            await query.answer("لا توجد جلسة محفوظة لهذا الرقم.", show_alert=True)
            return
        api_id, api_hash = db.get("api_id"), db.get("api_hash")
        if not api_id or not api_hash:
            await query.answer("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب.", show_alert=True)
            return
        await query.edit_message_text(f"⏳ جارٍ طرد كل الجلسات الأخرى لرقم {rec.get('phone')}، ولا شيء آخر...")
        text, buttons = await _kick_only(rid, rec, api_id, api_hash)
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        return

    if data.startswith("numdev:"):
        rid = data.split(":", 1)[1]
        rec = records.get(rid)
        if not rec or not rec.get("session"):
            await query.answer("لا توجد جلسة محفوظة لهذا الرقم.", show_alert=True)
            return
        api_id, api_hash = db.get("api_id"), db.get("api_hash")
        if not api_id or not api_hash:
            await query.answer("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب.", show_alert=True)
            return
        await query.edit_message_text(f"⏳ جارٍ جلب الأجهزة المسجلة على حساب {rec.get('phone')}...")
        text, buttons = await _list_devices(rid, rec, api_id, api_hash)
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        return

    if data.startswith("numrenm:") or data.startswith("numrenu:"):
        rid = data.split(":", 1)[1]
        rec = records.get(rid)
        if not rec or not rec.get("session"):
            await query.answer("لا توجد جلسة محفوظة لهذا الرقم.", show_alert=True)
            return
        kind = "name" if data.startswith("numrenm:") else "username"
        context.user_data["mode"] = f"rename_{kind}"
        context.user_data["rename_rid"] = rid
        label = "الاسم الأول الجديد (يظهر للجميع)" if kind == "name" else "اليوزر الجديد (بدون @، اتركه فارغاً أو أرسل - لحذف اليوزر الحالي)"
        await query.edit_message_text(
            f"✏️ أرسل {label} للحساب `{rec.get('phone')}` الآن، أو اضغط إلغاء.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=kb_single("❌ إلغاء", f"numn:{rid}"))
        return


async def _full_rotate(rid: str, rec: dict, api_id: str, api_hash: str):
    """تدوير كامل بالترتيب المطلوب: فتح الجلسة المخزّنة ← إنشاء جلسة جديدة
    بأي طريقة ممكنة (QR أولاً، OTP احتياطياً عبر الجلسة الأصلية) ← تسجيل
    الدخول بالجديدة ← طرد كل الجلسات الأخرى (تلغي القديمة ضمنها) ← حفظ
    الجلسة الجديدة بدل القديمة في المخزون. إن كان 2FA مفعّلاً وكلمته مجهولة
    فعلاً، لا تُنشأ جلسة جديدة الآن (تيليجرام يمنع ذلك دون الكلمة الحقيقية)؛
    عندها تُطرَد الجلسات الأخرى فقط وتُجدوَل إعادة تعيين 2FA الرسمية تلقائياً،
    تماماً كزر «طرد كل الجلسات وإعادة تعيين 2FA» الموجود للمجهولة."""
    phone = rec.get("phone") or rid
    back = [("🔙 رجوع", f"numn:{rid}")]
    try:
        from telegram_bot.session_import import create_fresh_session
    except ImportError:
        return ("⚠️ تعذّر تحميل وحدة التدوير.", back)

    result = await create_fresh_session(rec["session"], api_id, api_hash)
    status = result.get("status")

    if status == "invalid":
        return (f"🔒 الجلسة منتهية أو أُلغيت لرقم {phone} — لم تُفتح أصلاً.", back)

    if status == "pending_2fa_reset":
        # create_fresh_session يحفظ السجل المحدَّث بنفسه عبر _import_session_record.
        return (
            f"❓ *2FA مفعّل وكلمته مجهولة فعلاً لرقم {phone}* — لا يمكن إنشاء جلسة "
            "جديدة بدون الكلمة الحقيقية (قيد أمني من تيليجرام نفسه، وليس خللاً هنا).\n\n"
            f"{result.get('msg', '')}\n\n"
            "تم طرد كل الجلسات الأخرى الآن، وبدأت/استمرت مهلة إعادة تعيين 2FA الرسمية — "
            "ستكتمل تلقائياً بعدها.",
            back,
        )

    if not result.get("ok"):
        return (f"❌ فشل التدوير الكامل لرقم {phone}:\n{result.get('msg', '')}", back)

    # ═══ نجاح: جلسة جديدة فعّالة، طُردت كل الجلسات الأخرى (والأصلية ضمنها) ═══
    new_session = result.get("session")
    if new_session:
        rec["session"] = new_session
        rec["twofa"] = OWNER_FIXED_2FA_PASSWORD
        rec.pop("twofa_reset_date", None)
        _save_record(rid, rec)
    return (
        f"✅ *تم التدوير الكامل لرقم {phone}!*\n\n"
        "1️⃣ فُتحت الجلسة المخزَّنة وتحقّقنا أنها صالحة.\n"
        "2️⃣ أُنشئت جلسة جديدة كلياً (auth_key مختلف).\n"
        "3️⃣ سُجِّل الدخول بالجلسة الجديدة.\n"
        "4️⃣ طُردت كل الجلسات الأخرى — بما فيها الجلسة الأصلية التي رفعتها، فأصبحت ملغاة نهائياً.\n\n"
        f"{result.get('msg', '')}",
        back,
    )


async def _create_additional_session_raw(session_str: str, api_id: str, api_hash: str,
                                         twofa_password: str = "") -> dict:
    """المنطق الخام: يُنشئ جلسة جديدة إضافية عبر آلية «ربط جهاز جديد» (QR)
    دون أي طرد لأي جلسة، ويُدخل كلمة 2FA إن طلبها تيليجرام. يُرجع
    {"ok": bool, "session": str|None, "msg": str}."""
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from telethon.tl.functions.auth import AcceptLoginTokenRequest
        from telethon.errors import SessionPasswordNeededError
    except ImportError:
        return {"ok": False, "status": "error", "session": None, "msg": "⚠️ مكتبة telethon غير مثبتة على هذا البوت."}

    old_client = None
    new_client = None
    waiter = None
    try:
        old_client = TelegramClient(StringSession(session_str), int(api_id), api_hash)
        await asyncio.wait_for(old_client.connect(), timeout=20)
        if not await asyncio.wait_for(old_client.is_user_authorized(), timeout=10):
            return {"ok": False, "status": "invalid", "session": None,
                    "msg": "🔒 البوت فقد/طُرد من هذه الجلسة — لم تعد مصرَّحة."}

        new_client = TelegramClient(StringSession(), int(api_id), api_hash)
        await asyncio.wait_for(new_client.connect(), timeout=20)
        qr_login = await asyncio.wait_for(new_client.qr_login(), timeout=20)
        # نبدأ الانتظار قبل القبول حتى لا يفوتنا إشعار تيليجرام
        waiter = asyncio.create_task(qr_login.wait(timeout=30))
        await asyncio.sleep(0)
        await asyncio.wait_for(old_client(AcceptLoginTokenRequest(token=qr_login.token)), timeout=15)

        need_password = False
        try:
            await waiter
        except SessionPasswordNeededError:
            need_password = True
        except asyncio.TimeoutError:
            pass

        authorized = False
        if not need_password:
            authorized = await asyncio.wait_for(new_client.is_user_authorized(), timeout=10)
        if not authorized:
            if not twofa_password:
                return {"ok": False, "status": "error", "session": None,
                        "msg": "❌ الحساب يطلب كلمة 2FA وهي غير معروفة للبوت."}
            await asyncio.wait_for(new_client.sign_in(password=twofa_password), timeout=20)

        return {"ok": True, "status": "ok", "session": new_client.session.save(), "msg": "✅ تم."}
    except Exception as exc:
        logger.warning("numbers additional-session failed (%s)", type(exc).__name__)
        return {"ok": False, "status": "error", "session": None, "msg": f"{type(exc).__name__}: {str(exc)[:150]}"}
    finally:
        if waiter and not waiter.done():
            waiter.cancel()
        for c in (old_client, new_client):
            if c:
                try:
                    await c.disconnect()
                except Exception:
                    pass


async def _create_additional_session(rid: str, rec: dict, api_id: str, api_hash: str):
    """نسخة الاستخدام الفردي (زر «🆕 جلسة إضافية جديدة» على رقم واحد):
    تستدعي المنطق الخام، تحفظ الجلسة الجديدة في rec['extra_sessions']،
    وتعرض نصًا كاملًا (Session String) للمالك."""
    phone = rec.get("phone") or rid
    back = [("🔙 رجوع", f"numn:{rid}")]
    result = await _create_additional_session_raw(
        rec["session"], api_id, api_hash, str(rec.get("twofa") or ""))
    if result.get("status") == "invalid":
        _delete_record(rid)
        return (
            f"🗑 البوت فُقد/طُرد من جلسة رقم {phone} — تم حذف هذا الرقم نهائيًا من مخزون الأرقام، "
            "لا داعي لإبقاء سجل بجلسة ميتة.",
            [("🔙 الأرقام", "numbers_browse")],
        )
    if not result["ok"]:
        return (f"❌ تعذّر إنشاء جلسة إضافية لرقم {phone}:\n{result['msg']}", back)

    new_session_str = result["session"]
    extra = rec.setdefault("extra_sessions", [])
    extra.append({"session": new_session_str, "created_at": datetime.now(timezone.utc).isoformat()})
    _save_record(rid, rec)

    return (
        f"✅ *أُنشئت جلسة إضافية جديدة لرقم {phone}!*\n\n"
        "لم يُطرد أي شيء — الجلسة الأصلية (وأي جلسة أخرى على الحساب) ما زالت تعمل، "
        "وهذه جلسة ثانية صالحة بالتوازي معها. حُفظت أيضًا هنا في مخزون الأرقام "
        f"(📋 الجلسات الإضافية المحفوظة لهذا الرقم).\n\n"
        "🔑 *Session String:*\n"
        f"`{new_session_str}`",
        back,
    )


# ==================== جلسات إضافية بالجملة (اختيار دول ← أرقام) ====================
_ADDSES_PAGE = 16
_ADDSES_SEL: Dict[int, dict] = {}  # owner_id -> {countries, csel, cpage, nums, nsel, npage, stage}


def _addses_eligible_owner_records(records: dict) -> dict:
    """أرقام المالك المؤهلة لإنشاء جلسة إضافية: يجب أن تملك جلسة فعالة
    *و* كلمة 2FA معروفة لدى البوت — لا تُنشأ جلسات إضافية لحسابات 2FA
    مجهولة الكلمة."""
    return {
        rid: r for rid, r in records.items()
        if r.get("owner") and str(r.get("session") or "").strip() and str(r.get("twofa") or "").strip()
    }


async def numaddses_bulk_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    db = _load()
    subset = _addses_eligible_owner_records(db["records"])
    if not subset:
        await query.answer("لا توجد أرقام مالك بجلسة فعالة الآن.", show_alert=True)
        return
    countries = [name for name, _ in _countries(subset)]
    _ADDSES_SEL[owner_id] = {
        "countries": countries, "csel": set(), "cpage": 0,
        "nums": [], "nsel": set(), "npage": 0, "stage": "countries",
    }
    await query.answer()
    await _show_addses_countries(update, context, owner_id)


async def _show_addses_countries(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int):
    state = _ADDSES_SEL.get(owner_id)
    if not state:
        return
    countries, csel, page = state["countries"], state["csel"], state["cpage"]
    pages = max(1, -(-len(countries) // _ADDSES_PAGE))
    page = max(0, min(page, pages - 1))
    state["cpage"] = page
    chunk = countries[page * _ADDSES_PAGE:(page + 1) * _ADDSES_PAGE]
    rows = []
    for i, name in enumerate(chunk):
        idx = page * _ADDSES_PAGE + i
        mark = "☑️" if name in csel else "⬜️"
        rows.append((f"{mark} {name}", f"numaddses_bulk:ctoggle:{idx}"))
    nav = []
    if page > 0:
        nav.append(("◀️ السابق", f"numaddses_bulk:cpage:{page - 1}"))
    if page + 1 < pages:
        nav.append(("التالي ▶️", f"numaddses_bulk:cpage:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([("✅ تحديد كل الدول", "numaddses_bulk:call"), ("◻️ إلغاء الكل", "numaddses_bulk:cnone")])
    rows.append((f"➡️ متابعة إلى الأرقام ({len(csel)} دولة مُحدَّدة)", "numaddses_bulk:cnext"))
    rows.append(("❌ إلغاء", "numaddses_bulk:cancel"))
    text = (f"🌍 *اختر دولة واحدة أو أكثر*\\n\\n"
            f"صفحة {page + 1}/{pages} — مُحدَّد حالياً: *{len(csel)}* دولة\\n\\n"
            "أشّر ✅ على الدول التي تريدها، ثم اضغط «متابعة».")
    await query_edit(update, text, kb_vertical(rows))


async def _show_addses_numbers(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int):
    state = _ADDSES_SEL.get(owner_id)
    if not state:
        return
    nums, nsel, page = state["nums"], state["nsel"], state["npage"]
    pages = max(1, -(-len(nums) // _ADDSES_PAGE))
    page = max(0, min(page, pages - 1))
    state["npage"] = page
    db = _load()
    records = db["records"]
    chunk = nums[page * _ADDSES_PAGE:(page + 1) * _ADDSES_PAGE]
    rows = []
    for rid in chunk:
        rec = records.get(rid) or {}
        mark = "☑️" if rid in nsel else "⬜️"
        label = f"{rec.get('phone') or rid} — {rec.get('country') or '🌍'}"[:60]
        rows.append((f"{mark} {label}", f"numaddses_bulk:ntoggle:{rid}"))
    nav = []
    if page > 0:
        nav.append(("◀️ السابق", f"numaddses_bulk:npage:{page - 1}"))
    if page + 1 < pages:
        nav.append(("التالي ▶️", f"numaddses_bulk:npage:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([("✅ تحديد كل الأرقام", "numaddses_bulk:nall"), ("◻️ إلغاء الكل", "numaddses_bulk:nnone")])
    rows.append([("⬅️ رجوع للدول", "numaddses_bulk:nback")])
    rows.append((f"▶️ تنفيذ ({len(nsel)} رقم مُحدَّد)", "numaddses_bulk:confirm"))
    rows.append(("❌ إلغاء", "numaddses_bulk:cancel"))
    text = (f"📱 *اختر رقمًا واحدًا أو أكثر*\\n\\n"
            f"الإجمالي ضمن الدول المختارة: *{len(nums)}* رقم — صفحة {page + 1}/{pages}\\n"
            f"مُحدَّد حالياً: *{len(nsel)}*\\n\\n"
            "أشّر ✅ على الأرقام التي تريدها (أو «تحديد كل الأرقام»)، ثم «تنفيذ».")
    await query_edit(update, text, kb_vertical(rows))


async def query_edit(update: Update, text: str, markup) -> None:
    query = update.callback_query
    await query.edit_message_text(text.replace("\\n", "\n"), parse_mode=ParseMode.MARKDOWN, reply_markup=markup)


async def numaddses_bulk_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    data = query.data
    state = _ADDSES_SEL.get(owner_id)

    if data == "numaddses_bulk:cancel":
        _ADDSES_SEL.pop(owner_id, None)
        await query.answer()
        await numbers_browse(update, context)
        return

    if data == "numaddses_bulk:start":
        await numaddses_bulk_start(update, context)
        return

    if not state:
        await query.answer("⚠️ انتهت صلاحية هذا التدفق، ابدأ من جديد.", show_alert=True)
        return

    if data.startswith("numaddses_bulk:ctoggle:"):
        idx = int(data.rsplit(":", 1)[1])
        if 0 <= idx < len(state["countries"]):
            name = state["countries"][idx]
            state["csel"].symmetric_difference_update({name})
        await query.answer()
        await _show_addses_countries(update, context, owner_id)
        return

    if data.startswith("numaddses_bulk:cpage:"):
        state["cpage"] = int(data.rsplit(":", 1)[1])
        await query.answer()
        await _show_addses_countries(update, context, owner_id)
        return

    if data == "numaddses_bulk:call":
        state["csel"] = set(state["countries"])
        await query.answer()
        await _show_addses_countries(update, context, owner_id)
        return

    if data == "numaddses_bulk:cnone":
        state["csel"] = set()
        await query.answer()
        await _show_addses_countries(update, context, owner_id)
        return

    if data == "numaddses_bulk:cnext":
        if not state["csel"]:
            await query.answer("اختر دولة واحدة على الأقل.", show_alert=True)
            return
        db = _load()
        subset = _addses_eligible_owner_records(db["records"])
        nums = sorted(
            (rid for rid, r in subset.items() if (r.get("country") or "🌍 غير معروفة") in state["csel"]),
            key=lambda rid: str(subset[rid].get("phone") or ""))
        state["nums"] = nums
        state["nsel"] = set()
        state["npage"] = 0
        state["stage"] = "numbers"
        await query.answer()
        await _show_addses_numbers(update, context, owner_id)
        return

    if data.startswith("numaddses_bulk:ntoggle:"):
        rid = data.split(":", 2)[2]
        state["nsel"].symmetric_difference_update({rid})
        await query.answer()
        await _show_addses_numbers(update, context, owner_id)
        return

    if data.startswith("numaddses_bulk:npage:"):
        state["npage"] = int(data.rsplit(":", 1)[1])
        await query.answer()
        await _show_addses_numbers(update, context, owner_id)
        return

    if data == "numaddses_bulk:nall":
        state["nsel"] = set(state["nums"])
        await query.answer()
        await _show_addses_numbers(update, context, owner_id)
        return

    if data == "numaddses_bulk:nnone":
        state["nsel"] = set()
        await query.answer()
        await _show_addses_numbers(update, context, owner_id)
        return

    if data == "numaddses_bulk:nback":
        state["stage"] = "countries"
        await query.answer()
        await _show_addses_countries(update, context, owner_id)
        return

    if data == "numaddses_bulk:confirm":
        if not state["nsel"]:
            await query.answer("اختر رقمًا واحدًا على الأقل.", show_alert=True)
            return
        await query.answer()
        n = len(state["nsel"])
        await query.edit_message_text(
            f"❓ سيُنشأ جلسة إضافية جديدة لكل من *{n}* رقم محدَّد، بدون طرد أي جلسة حالية "
            "على أي منها (الجلسة الأصلية تبقى تعمل، وتصبح جلستين بالتوازي لكل رقم).\n\n"
            "العملية تعمل بالخلفية وقد تستغرق عدة دقائق، وستصلك رسالة تلخيصية مع كل الجلسات "
            "الجديدة عند الانتهاء.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=kb_vertical([
                ("✅ نعم، نفّذ للكل", "numaddses_bulk:go"),
                ("❌ إلغاء", "numaddses_bulk:cancel"),
            ]))
        return

    if data == "numaddses_bulk:go":
        rids = list(state["nsel"])
        db = _load()
        api_id, api_hash = db.get("api_id"), db.get("api_hash")
        _ADDSES_SEL.pop(owner_id, None)
        if not api_id or not api_hash:
            await query.answer()
            await query.edit_message_text("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب.",
                                          reply_markup=kb_single("🔙 الأرقام", "numbers_browse"))
            return
        await query.answer()
        await query.edit_message_text(
            f"⏳ بدأت العملية بالخلفية لـ *{len(rids)}* رقم. ستصلك رسالة تلخيصية هنا عند الانتهاء.",
            parse_mode=ParseMode.MARKDOWN)
        asyncio.create_task(_bulk_create_additional_sessions(context.bot, rids, api_id, api_hash))
        return


async def _bulk_create_additional_sessions(bot, rids: list, api_id: str, api_hash: str):
    """جماعي: ينشئ جلسة إضافية (بدون طرد) لكل رقم من القائمة، بالتتابع،
    ويرسل للمالك تلخيصاً نهائياً + ملف نصي بكل الجلسات الجديدة."""
    created, failed, deleted, reasons = [], 0, [], []
    for rid in rids:
        db = _load()
        rec = db["records"].get(rid)
        if not rec or not rec.get("session"):
            failed += 1
            continue
        phone = rec.get("phone") or rid
        result = await _create_additional_session_raw(
            rec["session"], api_id, api_hash, str(rec.get("twofa") or ""))
        if result.get("status") == "invalid":
            _delete_record(rid)
            deleted.append(phone)
            continue
        if result["ok"]:
            extra = rec.setdefault("extra_sessions", [])
            extra.append({"session": result["session"], "created_at": datetime.now(timezone.utc).isoformat()})
            _save_record(rid, rec)
            created.append({"phone": phone, "session": result["session"]})
        else:
            failed += 1
            reasons.append(f"{phone}: {result.get('msg') or '—'}")
        await asyncio.sleep(2)

    summary = (f"✅ *اكتملت عملية الجلسات الإضافية بالجملة!*\n\n"
               f"🆕 جلسات جديدة بنجاح: *{len(created)}*\n"
               f"❌ فشلت: *{failed}*\n"
               f"🗑 حُذفت نهائيًا (البوت فُقد/طُرد من جلستها): *{len(deleted)}*\n\n"
               "لم يُطرد أي شيء من الحسابات الناجحة — كل الجلسات الأصلية فيها ما زالت تعمل، "
               "والجلسات الجديدة محفوظة أيضًا في مخزون الأرقام لكل رقم."
               + (("\n\nالأرقام المحذوفة: " + ", ".join(deleted[:30])) if deleted else ""))
    try:
        await bot.send_message(OWNER_ID, summary, parse_mode=ParseMode.MARKDOWN)
    except Exception:
        pass
    if reasons:
        try:
            await bot.send_message(OWNER_ID, ("❌ أسباب الفشل:\n" + "\n".join(reasons[:20]))[:4000])
        except Exception:
            logger.exception("sessions: failed to send failure reasons")
    if created:
        await _send_session_files(bot, created)


async def _kick_only(rid: str, rec: dict, api_id: str, api_hash: str):
    """طرد كل الجلسات الأخرى فقط — بلا أي لمس لإعدادات 2FA أو إنشاء جلسة جديدة."""
    phone = rec.get("phone") or rid
    back = [("🔙 رجوع", f"numn:{rid}")]
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from telethon.tl.functions.auth import ResetAuthorizationsRequest
    except ImportError:
        return ("⚠️ مكتبة telethon غير مثبتة على هذا البوت.", back)

    client = TelegramClient(StringSession(rec["session"]), int(api_id), api_hash)
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        if not await asyncio.wait_for(client.is_user_authorized(), timeout=10):
            return (f"🔒 الجلسة منتهية أو أُلغيت لرقم {phone}.", back)
        await asyncio.wait_for(client(ResetAuthorizationsRequest()), timeout=15)
        return (f"✅ تم طرد كل الجلسات الأخرى لرقم {phone} — لا شيء آخر تغيّر.", back)
    except Exception as exc:
        logger.warning("numbers kick-only failed (%s)", type(exc).__name__)
        return (f"❌ حدث خطأ: {type(exc).__name__}: {str(exc)[:150]}", back)
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def _list_devices(rid: str, rec: dict, api_id: str, api_hash: str):
    """يعرض كل الأجهزة/الجلسات المسجَّلة حالياً على الحساب (بلا طرد أو تعديل)."""
    phone = rec.get("phone") or rid
    back = [("🔄 تحديث", f"numdev:{rid}"), ("🔙 رجوع", f"numn:{rid}")]
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from telethon.tl.functions.account import GetAuthorizationsRequest
    except ImportError:
        return ("⚠️ مكتبة telethon غير مثبتة على هذا البوت.", back)

    client = TelegramClient(StringSession(rec["session"]), int(api_id), api_hash)
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        if not await asyncio.wait_for(client.is_user_authorized(), timeout=10):
            return (f"🔒 الجلسة منتهية أو أُلغيت لرقم {phone}.", back)
        result = await asyncio.wait_for(client(GetAuthorizationsRequest()), timeout=15)
        auths = list(getattr(result, "authorizations", []) or [])
        if not auths:
            return (f"ℹ️ لا توجد أجهزة مسجَّلة ظاهرة لرقم {phone}.", back)
        lines = [f"📱 *الأجهزة المسجَّلة على {phone}* ({len(auths)})\n"]
        for a in auths:
            cur = " ⭐️ (هذه الجلسة/الحالية)" if getattr(a, "current", False) else ""
            device = getattr(a, "device_model", "?") or "?"
            platform = getattr(a, "platform", "?") or "?"
            app = getattr(a, "app_name", "?") or "?"
            ip = getattr(a, "ip", "?") or "?"
            country = getattr(a, "country", "") or ""
            date_active = getattr(a, "date_active", None)
            try:
                date_str = date_active.strftime("%Y-%m-%d %H:%M UTC")
            except Exception:
                date_str = str(date_active)
            lines.append(
                f"• {device} ({platform}) — {app}{cur}\n"
                f"  IP: `{ip}` {country} — آخر نشاط: {date_str}"
            )
        return ("\n".join(lines), back)
    except Exception as exc:
        logger.warning("numbers list-devices failed (%s)", type(exc).__name__)
        return (f"❌ حدث خطأ: {type(exc).__name__}: {str(exc)[:150]}", back)
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def handle_rename_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """يستقبل الاسم أو اليوزر الجديد بعد الضغط على زر تغيير الاسم/اليوزر."""
    uid = update.effective_user.id
    if uid != OWNER_ID:
        return
    mode = context.user_data.get("mode", "")
    rid = context.user_data.get("rename_rid")
    context.user_data.pop("mode", None)
    context.user_data.pop("rename_rid", None)

    db = _load()
    rec = db["records"].get(rid) if rid else None
    if not rec or not rec.get("session"):
        await update.message.reply_text("⚠️ انتهت الجلسة أو لم يعد هذا الرقم موجوداً.")
        return
    api_id, api_hash = db.get("api_id"), db.get("api_hash")
    if not api_id or not api_hash:
        await update.message.reply_text("⚠️ بيانات الاتصال (API) غير محفوظة.")
        return

    new_value = (update.message.text or "").strip()
    phone = rec.get("phone") or rid
    back = [("🔙 رجوع", f"numn:{rid}")]
    msg = await update.message.reply_text("⏳ جارٍ التطبيق على الحساب...")

    from telethon import TelegramClient
    from telethon.sessions import StringSession
    client = TelegramClient(StringSession(rec["session"]), int(api_id), api_hash)
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        if not await asyncio.wait_for(client.is_user_authorized(), timeout=10):
            await msg.edit_text(f"🔒 الجلسة منتهية أو أُلغيت لرقم {phone}.", reply_markup=kb_vertical(back))
            return
        if mode == "rename_name":
            from telethon.tl.functions.account import UpdateProfileRequest
            if not new_value:
                await msg.edit_text("❌ الاسم لا يمكن أن يكون فارغاً.", reply_markup=kb_vertical(back))
                return
            await asyncio.wait_for(client(UpdateProfileRequest(first_name=new_value)), timeout=15)
            await msg.edit_text(f"✅ تم تغيير اسم {phone} إلى: {new_value}", reply_markup=kb_vertical(back))
        else:
            from telethon.tl.functions.account import UpdateUsernameRequest
            uname = new_value.lstrip("@").strip()
            if uname == "-":
                uname = ""
            await asyncio.wait_for(client(UpdateUsernameRequest(username=uname)), timeout=15)
            shown = f"@{uname}" if uname else "بلا يوزر"
            await msg.edit_text(f"✅ تم تغيير يوزر {phone} إلى: {shown}", reply_markup=kb_vertical(back))
    except Exception as exc:
        logger.warning("numbers rename failed (%s)", type(exc).__name__)
        await msg.edit_text(f"❌ حدث خطأ: {type(exc).__name__}: {str(exc)[:150]}", reply_markup=kb_vertical(back))
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def _fetch_code_screen(rid: str, rec: dict, api_id: str, api_hash: str):
    phone = rec.get("phone") or rid
    back = [("🔄 تحديث", f"numget:{rid}"), ("🔙 رجوع", f"numn:{rid}")]
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except ImportError:
        return ("⚠️ مكتبة telethon غير مثبتة على هذا البوت، لا يمكن جلب الكود.",
                [("🔙 رجوع", f"numn:{rid}")])
    client = TelegramClient(StringSession(rec["session"]), int(api_id), api_hash)
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        if not await asyncio.wait_for(client.is_user_authorized(), timeout=8):
            return (f"🔒 الجلسة منتهية أو أُلغيت لرقم {phone}، ولا يمكن جلب الكود.", back)
        msgs = await client.get_messages(777000, limit=10)
        code_text = None
        for m in msgs:
            if m.message and any(ch.isdigit() for ch in m.message):
                code_text = m.message
                break
        if code_text:
            return (f"🔑 *آخر رسالة من تيليجرام لرقم {phone}:*\n\n{code_text}", back)
        return (f"ℹ️ لا توجد أي رسالة كود حالياً لرقم {phone}.", back)
    except Exception as exc:
        logger.warning("numbers fetch code failed (%s)", type(exc).__name__)
        return ("❌ حدث خطأ أثناء جلب الكود. حاول مجدداً لاحقاً.", [("🔙 رجوع", f"numn:{rid}")])
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


def _save_record(rid: str, rec: dict) -> None:
    db = _load()
    db["records"][rid] = rec
    _save(db)


def _delete_record(rid: str) -> None:
    """حذف نهائي للرقم من مخزون الأرقام — يُستخدم عندما يكتشف البوت أنه فُقد
    أو طُرد من جلسة الحساب، فلا داعي لإبقائه كسجل ميت."""
    db = _load()
    db["records"].pop(rid, None)
    _save(db)


async def _kick_and_reset_2fa(rid: str, rec: dict, api_id: str, api_hash: str):
    """يطرد كل الجلسات الأخرى على الحساب (ResetAuthorizationsRequest) ثم يبدأ —
    أو يتحقق من حالة — إعادة تعيين 2FA الرسمية (ResetPasswordRequest). الحساب
    يبقى محمياً بـ2FA طوال الوقت؛ فقط طريقة معرفتنا بالكلمة تتغيّر."""
    phone = rec.get("phone") or rid
    back = [("🔙 رجوع", f"numn:{rid}")]
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from telethon.tl.functions.auth import ResetAuthorizationsRequest
        from telethon.tl.functions.account import GetPasswordRequest, ResetPasswordRequest
    except ImportError:
        return ("⚠️ مكتبة telethon غير مثبتة على هذا البوت.", back)

    client = TelegramClient(StringSession(rec["session"]), int(api_id), api_hash)
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        if not await asyncio.wait_for(client.is_user_authorized(), timeout=10):
            return (f"🔒 الجلسة منتهية أو أُلغيت لرقم {phone}.", back)

        kick_note = ""
        try:
            await asyncio.wait_for(client(ResetAuthorizationsRequest()), timeout=15)
            kick_note = "🔒 تم طرد كل الجلسات الأخرى."
        except Exception as _ke:
            kick_note = f"⚠️ تعذّر طرد الجلسات الأخرى: {str(_ke)[:100]}"

        pwd_state = await client(GetPasswordRequest())
        if not pwd_state.has_password:
            # لا يوجد 2FA مفعّل أصلاً على الحساب — يُفعَّل مباشرة بالكلمة
            # الثابتة بلا انتظار (ليس "مجهولة"، بل غير مفعّلة إطلاقاً).
            await client.edit_2fa(new_password=OWNER_FIXED_2FA_PASSWORD, hint="Auto")
            rec["twofa"] = OWNER_FIXED_2FA_PASSWORD
            rec.pop("twofa_reset_date", None)
            _save_record(rid, rec)
            return (
                f"✅ *تم!*\n\n{kick_note}\n"
                f"🔐 لم يكن هناك 2FA مفعّلاً على الحساب — تم تفعيله مباشرة بالكلمة "
                f"الثابتة: `{OWNER_FIXED_2FA_PASSWORD}`",
                back,
            )

        result = await client(ResetPasswordRequest())
        retry_raw = getattr(result, "retry_date", None) or getattr(result, "until_date", None)
        retry_dt = None
        if isinstance(retry_raw, (int, float)):
            retry_dt = datetime.fromtimestamp(retry_raw, tz=timezone.utc)
        elif isinstance(retry_raw, datetime):
            retry_dt = retry_raw if retry_raw.tzinfo else retry_raw.replace(tzinfo=timezone.utc)

        if retry_dt:
            rec["twofa_reset_date"] = retry_dt.isoformat()
            _save_record(rid, rec)
            days_left = max(0, (retry_dt - datetime.now(timezone.utc)).days)
            return (
                f"✅ *بدأت/استمرت إعادة تعيين 2FA!*\n\n{kick_note}\n"
                f"⏳ سيكتمل تلقائياً خلال تقريباً *{days_left}* يوم "
                f"(بتاريخ `{retry_dt.strftime('%Y-%m-%d %H:%M UTC')}`).\n"
                f"بعد الاكتمال ستصلك رسالة تأكيد، وستُستخدم الكلمة الثابتة "
                f"`{OWNER_FIXED_2FA_PASSWORD}`.",
                back,
            )

        # لا موعد انتظار: يعني تيليجرام سمح بإتمام التعيين فوراً.
        await client.edit_2fa(new_password=OWNER_FIXED_2FA_PASSWORD)
        rec["twofa"] = OWNER_FIXED_2FA_PASSWORD
        rec.pop("twofa_reset_date", None)
        _save_record(rid, rec)
        return (
            f"✅ *اكتمل فوراً!*\n\n{kick_note}\n"
            f"🔐 كلمة المرور الجديدة: `{OWNER_FIXED_2FA_PASSWORD}`",
            back,
        )
    except Exception as exc:
        logger.warning("numbers kick/reset-2fa failed (%s)", type(exc).__name__)
        return (f"❌ حدث خطأ: {type(exc).__name__}: {str(exc)[:150]}", back)
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def _bulk_kick_and_reset_all(bot, rids: list, api_id: str, api_hash: str):
    """نسخة جماعية من _kick_and_reset_2fa: تطبَّق على كل الأرقام المؤهلة
    (مالك وأعضاء معاً) دفعة واحدة بالخلفية، وتُرسل تلخيصاً نهائياً للمالك."""
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from telethon.tl.functions.auth import ResetAuthorizationsRequest
        from telethon.tl.functions.account import GetPasswordRequest, ResetPasswordRequest
    except ImportError:
        try:
            await bot.send_message(OWNER_ID, "⚠️ مكتبة telethon غير مثبتة، تعذّر تنفيذ الطرد الجماعي.")
        except Exception:
            pass
        return

    done_now = scheduled = failed = 0
    for rid in rids:
        db = _load()
        rec = db["records"].get(rid)
        if not rec or not rec.get("session"):
            continue
        phone = rec.get("phone") or rid
        client = TelegramClient(StringSession(rec["session"]), int(api_id), api_hash)
        try:
            await asyncio.wait_for(client.connect(), timeout=20)
            if not await asyncio.wait_for(client.is_user_authorized(), timeout=10):
                failed += 1
                await client.disconnect()
                await asyncio.sleep(2)
                continue

            try:
                await asyncio.wait_for(client(ResetAuthorizationsRequest()), timeout=15)
            except Exception:
                pass  # نكمل حتى لو تعذّر الطرد لهذا الحساب تحديداً

            pwd_state = await client(GetPasswordRequest())
            if not pwd_state.has_password:
                await client.edit_2fa(new_password=OWNER_FIXED_2FA_PASSWORD, hint="Auto")
                rec["twofa"] = OWNER_FIXED_2FA_PASSWORD
                rec.pop("twofa_reset_date", None)
                _save_record(rid, rec)
                done_now += 1
            else:
                result = await client(ResetPasswordRequest())
                retry_raw = getattr(result, "retry_date", None) or getattr(result, "until_date", None)
                retry_dt = None
                if isinstance(retry_raw, (int, float)):
                    retry_dt = datetime.fromtimestamp(retry_raw, tz=timezone.utc)
                elif isinstance(retry_raw, datetime):
                    retry_dt = retry_raw if retry_raw.tzinfo else retry_raw.replace(tzinfo=timezone.utc)
                if retry_dt:
                    rec["twofa_reset_date"] = retry_dt.isoformat()
                    _save_record(rid, rec)
                    scheduled += 1
                else:
                    await client.edit_2fa(new_password=OWNER_FIXED_2FA_PASSWORD)
                    rec["twofa"] = OWNER_FIXED_2FA_PASSWORD
                    rec.pop("twofa_reset_date", None)
                    _save_record(rid, rec)
                    done_now += 1
            await client.disconnect()
        except Exception as exc:
            failed += 1
            logger.warning("bulk kick/reset failed for %s (%s)", phone, type(exc).__name__)
            try:
                await client.disconnect()
            except Exception:
                pass
        await asyncio.sleep(2)

    try:
        await bot.send_message(
            OWNER_ID,
            "✅ *انتهت عملية الطرد الجماعي وإعادة تعيين 2FA*\n\n"
            f"🔐 فُعِّلت الكلمة الثابتة فوراً: *{done_now}*\n"
            f"⏳ بدأت مهلة الانتظار (ستُكمَل تلقائياً لاحقاً): *{scheduled}*\n"
            f"❌ فشلت (جلسة منتهية/خطأ): *{failed}*",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception:
        pass


_DEAD_SESSION_ERRORS = {
    "AuthKeyDuplicatedError", "AuthKeyUnregisteredError", "SessionRevokedError",
    "UserDeactivatedError", "UserDeactivatedBanError", "FrozenMethodInvalidError",
}


async def numbers_twofa_reset_job(context: ContextTypes.DEFAULT_TYPE):
    """مهمة دورية: تُكمل إعادة تعيين 2FA للأرقام التي انتهت مهلتها، وتُبلغ
    المالك فور الاكتمال."""
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from telethon.tl.functions.account import ResetPasswordRequest
    except ImportError:
        return

    db = _load()
    records = db["records"]
    api_id, api_hash = db.get("api_id"), db.get("api_hash")
    if not api_id or not api_hash:
        return

    now = datetime.now(timezone.utc)
    due = []
    for rid, rec in records.items():
        pending_iso = rec.get("twofa_reset_date")
        if not pending_iso or not rec.get("session"):
            continue
        try:
            retry_dt = datetime.fromisoformat(pending_iso)
        except Exception:
            continue
        if retry_dt <= now:
            due.append((rid, rec))
    if not due:
        return

    for rid, rec in due:
        phone = rec.get("phone") or rid
        client = TelegramClient(StringSession(rec["session"]), int(api_id), api_hash)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                await client.disconnect()
                continue
            result = await client(ResetPasswordRequest())
            retry_raw = getattr(result, "retry_date", None) or getattr(result, "until_date", None)
            if retry_raw:
                # ما زال تيليجرام يطلب الانتظار (موعد جديد، نادر) — نحدّث ونكمل لاحقاً.
                if isinstance(retry_raw, (int, float)):
                    new_dt = datetime.fromtimestamp(retry_raw, tz=timezone.utc)
                else:
                    new_dt = retry_raw if retry_raw.tzinfo else retry_raw.replace(tzinfo=timezone.utc)
                rec["twofa_reset_date"] = new_dt.isoformat()
                _save_record(rid, rec)
                await client.disconnect()
                continue
            await client.edit_2fa(new_password=OWNER_FIXED_2FA_PASSWORD)
            rec["twofa"] = OWNER_FIXED_2FA_PASSWORD
            rec.pop("twofa_reset_date", None)
            _save_record(rid, rec)
            logger.info("numbers_twofa_reset_job: ✅ تم تعيين 2FA للرقم %s", phone)
            if context.bot:
                try:
                    await context.bot.send_message(
                        OWNER_ID,
                        f"✅ *اكتمل إعادة تعيين 2FA*\n\n"
                        f"📱 الرقم: `{phone}`\n"
                        f"🔐 كلمة المرور الجديدة: `{OWNER_FIXED_2FA_PASSWORD}`",
                        parse_mode=ParseMode.MARKDOWN,
                    )
                except Exception:
                    pass
            await client.disconnect()
        except Exception as exc:
            error_name = type(exc).__name__
            logger.warning("numbers_twofa_reset_job: فشل إكمال reset للرقم %s (%s)", phone, error_name)
            if error_name in _DEAD_SESSION_ERRORS:
                # خطأ دائم: نوقف إعادة المحاولة ونحتفظ بالسجل، ونُبلغ المالك مرة واحدة
                rec.pop("twofa_reset_date", None)
                rec["twofa_reset_error"] = error_name
                _save_record(rid, rec)
                if context.bot:
                    try:
                        await context.bot.send_message(
                            OWNER_ID,
                            f"⚠️ توقفت محاولات إعادة تعيين 2FA\n📱 {phone}\nالسبب: {error_name}")
                    except Exception:
                        pass
            try:
                await client.disconnect()
            except Exception:
                pass
        await asyncio.sleep(2)


# ==================== أزرار المالك الثلاثة: طرد/إعادة 2FA لحسابات المالك المجهولة فقط ====================
def _eligible_owner_unknown_kickable(records: dict) -> list:
    """أرقام المالك فقط (ليس الأعضاء)، 2FA مجهولة، ولها جلسة — صالحة للطرد
    بصرف النظر عن وجود مهلة إعادة تعيين سابقة (الطرد لا يتأثر بها)."""
    return [
        rid for rid, r in records.items()
        if r.get("owner")
        and not str(r.get("twofa") or "").strip()
        and r.get("session")
    ]


def _eligible_owner_unknown_resettable(records: dict) -> list:
    """أرقام المالك فقط، 2FA مجهولة، ولها جلسة، ولم تُجدوَل لها إعادة تعيين
    بعد — نفس شرط الزر الجماعي العام لكنه مقصور على المالك."""
    return [
        rid for rid, r in records.items()
        if r.get("owner")
        and not str(r.get("twofa") or "").strip()
        and not r.get("twofa_reset_date")
        and r.get("session")
    ]


_OWNER_BULK_LABELS = {
    "kick": "🚪 طرد كل الجلسات فقط",
    "reset": "🔐 إعادة تعيين 2FA فقط",
    "both": "🚪🔐 طرد الجلسات + إعادة 2FA",
}
_OWNER_BULK_DESC = {
    "kick": "طرد كل الجلسات الأخرى فقط، بلا أي لمس لكلمة 2FA",
    "reset": "بدء/إكمال إعادة تعيين 2FA فقط، بلا طرد للجلسات",
    "both": "طرد كل الجلسات الأخرى ثم بدء/إكمال إعادة تعيين 2FA",
}


async def _bulk_action_owner_unknown(bot, rids: list, api_id: str, api_hash: str, mode: str):
    """مثل _bulk_kick_and_reset_all لكن مقصورة على أرقام المالك المجهولة 2FA،
    وقابلة لتنفيذ الطرد فقط أو إعادة التعيين فقط أو الاثنين معاً (mode)."""
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from telethon.tl.functions.auth import ResetAuthorizationsRequest
        from telethon.tl.functions.account import GetPasswordRequest, ResetPasswordRequest
    except ImportError:
        try:
            await bot.send_message(OWNER_ID, "⚠️ مكتبة telethon غير مثبتة، تعذّر تنفيذ العملية الجماعية.")
        except Exception:
            pass
        return

    kicked = kick_failed = done_now = scheduled = reset_failed = expired = 0
    do_kick = mode in ("kick", "both")
    do_reset = mode in ("reset", "both")

    for rid in rids:
        db = _load()
        rec = db["records"].get(rid)
        if not rec or not rec.get("session"):
            continue
        phone = rec.get("phone") or rid
        client = TelegramClient(StringSession(rec["session"]), int(api_id), api_hash)
        try:
            await asyncio.wait_for(client.connect(), timeout=20)
            if not await asyncio.wait_for(client.is_user_authorized(), timeout=10):
                expired += 1
                await client.disconnect()
                await asyncio.sleep(2)
                continue

            if do_kick:
                try:
                    await asyncio.wait_for(client(ResetAuthorizationsRequest()), timeout=15)
                    kicked += 1
                except Exception:
                    kick_failed += 1  # نكمل حتى لو تعذّر الطرد لهذا الحساب تحديداً

            if do_reset:
                pwd_state = await client(GetPasswordRequest())
                if not pwd_state.has_password:
                    await client.edit_2fa(new_password=OWNER_FIXED_2FA_PASSWORD, hint="Auto")
                    rec["twofa"] = OWNER_FIXED_2FA_PASSWORD
                    rec.pop("twofa_reset_date", None)
                    _save_record(rid, rec)
                    done_now += 1
                else:
                    try:
                        result = await client(ResetPasswordRequest())
                    except Exception:
                        reset_failed += 1
                        result = None
                    if result is not None:
                        retry_raw = getattr(result, "retry_date", None) or getattr(result, "until_date", None)
                        retry_dt = None
                        if isinstance(retry_raw, (int, float)):
                            retry_dt = datetime.fromtimestamp(retry_raw, tz=timezone.utc)
                        elif isinstance(retry_raw, datetime):
                            retry_dt = retry_raw if retry_raw.tzinfo else retry_raw.replace(tzinfo=timezone.utc)
                        if retry_dt:
                            rec["twofa_reset_date"] = retry_dt.isoformat()
                            _save_record(rid, rec)
                            scheduled += 1
                        else:
                            await client.edit_2fa(new_password=OWNER_FIXED_2FA_PASSWORD)
                            rec["twofa"] = OWNER_FIXED_2FA_PASSWORD
                            rec.pop("twofa_reset_date", None)
                            _save_record(rid, rec)
                            done_now += 1
            await client.disconnect()
        except Exception as exc:
            if do_reset:
                reset_failed += 1
            if do_kick:
                kick_failed += 1
            logger.warning("owner bulk(%s) failed for %s (%s)", mode, phone, type(exc).__name__)
            try:
                await client.disconnect()
            except Exception:
                pass
        await asyncio.sleep(2)

    lines = [f"✅ *انتهت عملية «{_OWNER_BULK_LABELS[mode]}» لأرقام المالك*", ""]
    if do_kick:
        lines.append(f"🚪 طُردت جلساتها: *{kicked}*")
        if kick_failed:
            lines.append(f"⚠️ تعذّر طرد جلساتها: *{kick_failed}*")
    if do_reset:
        lines.append(f"🔐 فُعِّلت الكلمة الثابتة فوراً: *{done_now}*")
        lines.append(f"⏳ بدأت مهلة الانتظار (ستُكمَل تلقائياً لاحقاً): *{scheduled}*")
        if reset_failed:
            lines.append(f"⚠️ فشلت إعادة التعيين: *{reset_failed}*")
    if expired:
        lines.append(f"❌ جلسة منتهية/غير مصرّحة: *{expired}*")
    try:
        await bot.send_message(OWNER_ID, "\n".join(lines), parse_mode=ParseMode.MARKDOWN)
    except Exception:
        pass

__all__ = [
    "pull_numbers_button", "numbers_browse", "numbers_router", "numbers_twofa_reset_job",
    "numbers_export_strat",
]
