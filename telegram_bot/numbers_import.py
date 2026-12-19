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
STRAT_EXPORT_FORMAT = "emailbot-numbers-v1"
STRAT_EXPORT_FILENAME = "emailbot_numbers_for_strat.json"


def build_strat_export(records: dict, channels: list) -> tuple:
    """يبني ملف التصدير: كل رقم له جلسة + القنوات الإجبارية.

    بلا أي استثناء: أرقام المالك وأرقام الأعضاء (المؤجرة/المشارَكة) كلها
    تُصدَّر معاً طالما لها جلسة. بوت ستارت يفتح لكل رقم جلسة جديدة مختلفة
    كلياً بزر «🔁 أخذ الجلسة» بدل استخدام هذه الجلسة كما هي، فلا يهم من
    يملك الرقم هنا. يعيد (bytes, عدد الأرقام).
    """
    numbers = []
    for rec in records.values():
        phone = str(rec.get("phone") or "").strip()
        session = str(rec.get("session") or "").strip()
        if not phone or not session:
            continue
        numbers.append({
            "phone": phone,
            "session": session,
            "twofa": str(rec.get("twofa") or "").strip(),
            "country": rec.get("country") or "",
        })
    payload = {
        "format": STRAT_EXPORT_FORMAT,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "numbers": numbers,
        "forced_channels": [
            {"channel": str(c.get("channel") or ""), "link": str(c.get("link") or "")}
            for c in channels if c.get("channel")
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8"), len(numbers)


async def numbers_export_strat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    records = _load()["records"]
    try:
        channels = get_forced_channels()
    except Exception:
        logger.exception("تعذر قراءة القنوات الإجبارية للتصدير")
        channels = []
    data, count = build_strat_export(records, channels)
    if not count:
        await query.answer("⚠️ لا توجد أرقام لها جلسة للتصدير.", show_alert=True)
        return
    await query.answer("⏳ جارٍ تجهيز الملف...")
    import io as _io
    buffer = _io.BytesIO(data)
    buffer.name = STRAT_EXPORT_FILENAME
    channel_count = len([c for c in channels if c.get("channel")])
    owner_n = sum(1 for r in records.values() if r.get("owner") and r.get("phone") and r.get("session"))
    member_n = count - owner_n
    await context.bot.send_document(
        chat_id=OWNER_ID,
        document=buffer,
        filename=STRAT_EXPORT_FILENAME,
        caption=(
            f"📤 تصدير لبوت ستارت\n\n"
            f"📱 إجمالي الأرقام (بلا استثناء): {count:,}\n"
            f"   👑 مالك: {owner_n:,}  •  👥 أعضاء: {member_n:,}\n"
            f"📺 القنوات الإجبارية: {channel_count:,}\n\n"
            "في بوت ستارت: «📥 استيراد أرقام من بوت الإيميلات» ثم أرسل هذا الملف كما هو، "
            "واختر «🔁 أخذ الجلسة» لفتح جلسة جديدة مختلفة كلياً لكل رقم.\n"
            "⚠️ يحوي جلسات كل هذه الحسابات — لا تشاركه مع أحد واحذفه بعد الاستيراد."
        ),
    )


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
    ]
    if bulk_n:
        buttons.append((f"🚪 طرد وإعادة تعيين 2FA لكل المجهولة ({bulk_n})", "numbulkkick:confirm"))
    if exportable_n:
        buttons.append((f"📤 تصدير الكل لبوت ستارت ({exportable_n})", "numexport:strat"))
    buttons.append(("🔙 إعدادات المالك", "owner_panel"))
    text = (f"📱 *الأرقام*\n\nإجمالي الأرقام المسحوبة: *{len(records):,}*\n\n"
            "اختر الفئة:" if records else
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
        buttons = [(r.get("phone") or rid, f"numn:{rid}") for rid, r in rows[:200]]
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
        buttons = [("📩 جلب كود تحقق", f"numget:{rid}")]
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
            logger.warning("numbers_twofa_reset_job: فشل إكمال reset للرقم %s (%s)", phone, type(exc).__name__)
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
