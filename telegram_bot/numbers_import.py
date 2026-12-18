"""سحب الأرقام العاملة من بوت الشغلي وتصفحها بعد ذلك.

السحب مرة واحدة (وليس مزامنة مستمرة): زر «📥 سحب الأرقام» في إعدادات الإحالة
يجلب كل الأرقام العاملة حالياً من بوت الشغلي (جلسة صالحة ومصرَّحة فقط) عبر
نقطة /partner/numbers-export، ويحفظها دائمياً هنا. يمكن الضغط عليه أكثر من
مرة لإضافة أرقام جديدة لاحقاً، لكنه لا يعمل في الخلفية تلقائياً.

بعد السحب: زر «📱 الأرقام» في إعدادات المالك يعرضها: 2FA معروفة / مجهولة ←
الدولة ← الرقم ← جلب كود تحقق (مثل بوت الشغلي، عبر قراءة محادثة 777000).
"""

import json
import urllib.request

from telegram_bot.core import *
from telegram_bot.store import normalize_partner_api_url, get_task_link_key

NUMBERS_DB = DATA_DIR / "numbers.json"
_PAGE_SIZE = 50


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
            records[rid] = {
                "phone": item.get("phone") or "",
                "session": item.get("session") or "",
                "twofa": item.get("twofa") or "",
                "country": item.get("country") or "🌍 غير معروفة",
                "added_at": item.get("added_at") or "",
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


# ==================== التصفح ====================
def _group(records: dict, known: bool) -> dict:
    return {rid: r for rid, r in records.items() if bool(str(r.get("twofa") or "").strip()) == known}


def _countries(subset: dict) -> list:
    counts = {}
    for r in subset.values():
        counts[r.get("country") or "🌍 غير معروفة"] = counts.get(r.get("country") or "🌍 غير معروفة", 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


async def numbers_browse(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    records = _load()["records"]
    known_n = sum(1 for r in records.values() if str(r.get("twofa") or "").strip())
    unknown_n = len(records) - known_n
    buttons = [
        (f"🔐 2FA معروفة ({known_n})", "numf:known:0"),
        (f"❓ 2FA مجهولة ({unknown_n})", "numf:unknown:0"),
        ("🔙 إعدادات المالك", "owner_panel"),
    ]
    text = (f"📱 *الأرقام*\n\nإجمالي الأرقام المسحوبة: *{len(records):,}*\n\n"
            "اختر فئة 2FA:" if records else
            "📱 *الأرقام*\n\nلا توجد أرقام مسحوبة بعد.\n"
            "اذهب إلى «🔗 نظام الإحالة ← 📥 سحب الأرقام».")
    if not records:
        buttons = [("🔙 إعدادات المالك", "owner_panel")]
    await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))


async def numbers_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    data = query.data
    db = _load()
    records = db["records"]

    if data.startswith("numf:"):
        _, kind, page_s = data.split(":")
        known = kind == "known"
        subset = _group(records, known)
        countries = _countries(subset)
        page = max(0, int(page_s))
        size = 16
        pages = max(1, -(-len(countries) // size))
        page = min(page, pages - 1)
        chunk = countries[page * size:(page + 1) * size]
        buttons = [(f"{name} ({n})", f"numc:{kind}:{i + page * size}") for i, (name, n) in enumerate(chunk)]
        nav = []
        if page > 0:
            nav.append(("⬅️ السابق", f"numf:{kind}:{page - 1}"))
        if page < pages - 1:
            nav.append(("التالي ➡️", f"numf:{kind}:{page + 1}"))
        if nav:
            buttons.append(nav)
        buttons.append(("🔙 الأرقام", "numbers_browse"))
        label = "🔐 2FA معروفة" if known else "❓ 2FA مجهولة"
        text = f"📱 *{label}*\n\nاختر الدولة:" if countries else f"📱 *{label}*\n\nلا توجد دول هنا."
        await query.edit_message_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))
        return

    if data.startswith("numc:"):
        _, kind, idx_s = data.split(":")
        known = kind == "known"
        subset = _group(records, known)
        countries = _countries(subset)
        idx = int(idx_s)
        if idx >= len(countries):
            await query.answer("انتهت صلاحية القائمة، ابدأ من جديد.", show_alert=True)
            return
        country_name = countries[idx][0]
        rows = sorted(((rid, r) for rid, r in subset.items() if (r.get("country") or "🌍 غير معروفة") == country_name),
                      key=lambda kv: kv[1].get("phone") or "")
        buttons = [(r.get("phone") or rid, f"numn:{rid}") for rid, r in rows[:200]]
        buttons.append(("🔙 رجوع", f"numf:{kind}:0"))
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
        twofa = rec.get("twofa") or "غير معروفة"
        buttons = [("📩 جلب كود تحقق", f"numget:{rid}"), ("🔙 رجوع", "numbers_browse")]
        await query.edit_message_text(
            f"📱 *{rec.get('phone')}*\n\n"
            f"🌍 الدولة: {rec.get('country')}\n"
            f"🔐 كلمة مرور 2FA: `{twofa}`\n"
            f"📅 أُضيف: {str(rec.get('added_at'))[:16] or 'غير معروف'}",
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


__all__ = ["pull_numbers_button", "numbers_browse", "numbers_router"]
