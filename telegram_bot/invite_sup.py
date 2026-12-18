"""مشرفو الدعوة (رابط المشرفين).

المالك يعيّن مشرفي دعوة، ويمكن للعضو أن يتطوّع ليصبح مشرفاً من زر «الترقي لمشرف دعوات».
لكل مشرف رابط خاص؛ كل عضو جديد يدخل عبره:
  • لا يحتاج لتفعيل البوت الأول، يكفيه الانضمام للقنوات الإجبارية.
  • يُسجَّل منضماً تحت هذا المشرف.

لا يوجد أي صرف أو تسليم تلقائي: المشرف لا يستلم أرباحاً من البوت تلقائياً،
والنظام هنا للتتبع والفحص فقط (المنضمون، والحسابات التي باعوها).

فحص المشرف (للمالك) يعرض لكل فترة (اليوم / أسبوع / شهر / شهرين / 6 أشهر):
  • عدد المنضمين في الفترة، وعدد الحسابات التي باعوها (مقبول / قيد المراجعة / مرفوض).
  • قائمة المنضمين مرتّبة من الأكثر بيعاً إلى الأقل.
"""

from telegram_bot.core import *

INVITE_SUP_DB = DATA_DIR / "invite_supervisors.json"
INVSUP_PAYLOAD_PREFIX = "SUP_"
INVSUP_MODES = {"invsup_add", "invsup_ptext"}
PROMO_TEXT_MAX = 1500
FILTER_PAGE_SIZE = 25

# مفتاح الفترة ← (الاسم، عدد الأيام شاملاً اليوم الحالي بتوقيت العراق)
PERIODS = {
    "d1": ("اليوم", 1),
    "w1": ("آخر أسبوع", 7),
    "m1": ("آخر شهر", 30),
    "m2": ("آخر شهرين", 60),
    "m6": ("آخر 6 أشهر", 180),
}

DEFAULT_PROMO_TEXT = (
    "🔝 الترقي لمشرف دعوات\n\n"
    "كمشرف دعوات تحصل على رابط خاص بك، وكل عضو جديد ينضم عبر رابطك يُسجَّل تحت اسمك.\n"
    "تتابع من البوت عدد المنضمين وعدد الإيميلات التي باعوها.\n\n"
    "اضغط «تطوع لأكون مشرفاً» لتصبح مشرف دعوات فوراً."
)


# ==================== التخزين والإعدادات ====================
def _invsup_load() -> dict:
    db = load_json(INVITE_SUP_DB)
    for key in ("supervisors", "invitees"):
        if not isinstance(db.get(key), dict):
            db[key] = {}
    return db


def _invsup_save(db: dict) -> None:
    save_json(INVITE_SUP_DB, db)


def get_invsup_config() -> dict:
    cfg = load_config().get("invite_sup")
    if not isinstance(cfg, dict):
        cfg = {}
    promo = str(cfg.get("promo_text") or "").strip()
    return {"enabled": bool(cfg.get("enabled", True)), "promo_text": promo or DEFAULT_PROMO_TEXT,
            "promo_custom": bool(promo)}


def _set_invsup_config(**changes) -> None:
    config = load_config()
    cfg = config.get("invite_sup")
    cfg = dict(cfg) if isinstance(cfg, dict) else {}
    cfg.update(changes)
    config["invite_sup"] = cfg
    save_config(config)


def is_invite_sup(user_id: int) -> bool:
    return str(user_id) in _invsup_load()["supervisors"]


def _iraq_day(moment: datetime) -> str:
    return (moment + timedelta(hours=IRAQ_TZ_OFFSET_HOURS)).strftime("%Y-%m-%d")


def invsup_payload_code(payload: str) -> str:
    """يعيد كود المشرف إن كان الـ payload رابط مشرفين، وإلا نصاً فارغاً."""
    payload = (payload or "").strip()
    if payload.upper().startswith(INVSUP_PAYLOAD_PREFIX):
        code = payload[len(INVSUP_PAYLOAD_PREFIX):].upper()
        if len(code) == 8 and code.isalnum():
            return code
    return ""


def invsup_link(bot_username: str, code: str) -> str:
    return f"https://t.me/{bot_username}?start={INVSUP_PAYLOAD_PREFIX}{code}"


def _find_supervisor_by_code(db: dict, code: str) -> Optional[int]:
    for sid, info in db["supervisors"].items():
        if str(info.get("code", "")).upper() == code:
            return int(sid)
    return None


def _new_supervisor_record(db: dict, source: str) -> dict:
    code = secrets.token_hex(4).upper()
    while _find_supervisor_by_code(db, code) is not None:
        code = secrets.token_hex(4).upper()
    return {"code": code, "added_at": datetime.now(timezone.utc).isoformat(), "source": source}


def register_supervisor_invitee(user_id: int, code: str) -> bool:
    """يُستدعى من register_start لعضو جديد دخل عبر رابط مشرف. يعيد True إن سُجّل."""
    if not get_invsup_config()["enabled"]:
        return False
    db = _invsup_load()
    sid = _find_supervisor_by_code(db, code)
    if sid is None or sid == user_id or user_id == OWNER_ID:
        return False
    if str(user_id) in db["invitees"]:
        return False
    now = datetime.now(timezone.utc)
    db["invitees"][str(user_id)] = {"sup": sid, "day": _iraq_day(now), "joined_at": now.isoformat()}
    _invsup_save(db)
    return True


async def _safe_send(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str, markup=None) -> None:
    try:
        kwargs = {"reply_markup": markup} if markup else {}
        await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML, **kwargs)
    except Exception:
        logger.warning("invsup: could not message %s", chat_id)


# ==================== الإحصاءات ====================
def _period_start(key: str) -> str:
    days = PERIODS[key][1]
    return _iraq_day(datetime.now(timezone.utc) - timedelta(days=days - 1))


def _invitee_counts(uid: int) -> dict:
    """الحسابات التي باعها العضو: مقبول / قيد المراجعة / مرفوض (كل إيميل يُحتسب مرة واحدة)."""
    ud = get_user(uid)
    status: Dict[str, str] = {}
    label = ""

    def key_of(rec: dict, n: int) -> str:
        return normalize_email(rec.get("email", "")) or f"_rec{n}"

    for n, rec in enumerate(ud.get("rejected_requests") or []):
        if isinstance(rec, dict):
            status[key_of(rec, n)] = "rejected"
    for n, rec in enumerate(ud.get("pending_requests") or []):
        if isinstance(rec, dict):
            status[key_of(rec, 1000 + n)] = "pending"
    for n, rec in enumerate(ud.get("approved_accounts") or []):
        if isinstance(rec, dict):
            status[key_of(rec, 2000 + n)] = "accepted"
    for n, rec in enumerate(ud.get("rejected_requests") or []):
        if isinstance(rec, dict) and rec.get("rejected_from_approved"):
            status[key_of(rec, n)] = "rejected"
    for group in ("pending_requests", "approved_accounts", "rejected_requests"):
        for rec in ud.get(group) or []:
            uname = str(rec.get("user_username") or "") if isinstance(rec, dict) else ""
            if uname and uname != "لا يوجد":
                label = "@" + uname.lstrip("@")
                break
        if label:
            break
    counts = {"accepted": 0, "pending": 0, "rejected": 0}
    for value in status.values():
        counts[value] += 1
    counts["sold"] = counts["accepted"] + counts["pending"] + counts["rejected"]
    counts["label"] = label
    return counts


def _period_report(db: dict, sid: int, key: str) -> dict:
    """منضمو المشرف في الفترة وما باعوه. rows مرتبة من الأكثر بيعاً إلى الأقل."""
    start = _period_start(key)
    rows = []
    for uid, info in db["invitees"].items():
        if info.get("sup") != sid or str(info.get("day", "")) < start:
            continue
        rows.append((int(uid), _invitee_counts(int(uid))))
    rows.sort(key=lambda r: (-r[1]["sold"], -r[1]["accepted"], r[0]))
    return {
        "start": start, "joined": len(rows), "rows": rows,
        "sold": sum(c["sold"] for _, c in rows),
        "accepted": sum(c["accepted"] for _, c in rows),
        "pending": sum(c["pending"] for _, c in rows),
        "rejected": sum(c["rejected"] for _, c in rows),
        "sellers": sum(1 for _, c in rows if c["sold"] > 0),
    }


def _breakdown(rep: dict) -> str:
    return f"✅ مقبول {rep['accepted']} | ⏳ قيد المراجعة {rep['pending']} | ❌ مرفوض {rep['rejected']}"


# ==================== لوحة المشرف ====================
async def invsup_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    db = _invsup_load()
    info = db["supervisors"].get(str(uid))
    if not info:
        await query.answer("🚫 هذا القسم لمشرفي الدعوة فقط.", show_alert=True)
        return
    cfg = get_invsup_config()
    bot_username = (await context.bot.get_me()).username
    link = invsup_link(bot_username, info["code"])
    today = await asyncio.to_thread(_period_report, db, uid, "d1")
    total = await asyncio.to_thread(_period_report, db, uid, "m6")
    text = (
        "🔗 <b>رابط المشرفين</b>\n\n"
        "شارك هذا الرابط مع الأشخاص الجدد:\n"
        f"<code>{link}</code>\n\n"
        "ℹ️ من يدخل عبر رابطك لا يحتاج لتفعيل البوت الأول، يكفيه الانضمام للقنوات الإجبارية.\n\n"
        f"📅 <b>اليوم</b>: انضم <b>{today['joined']}</b> | باعوا <b>{today['sold']}</b> حساباً\n"
        f"🗓 <b>آخر 6 أشهر</b>: انضم <b>{total['joined']}</b> | باعوا <b>{total['sold']}</b> حساباً\n"
        f"   {_breakdown(total)}"
    )
    if not cfg["enabled"]:
        text += "\n\n⏸ النظام متوقف مؤقتاً من المالك."
    await query.edit_message_text(
        text, parse_mode=ParseMode.HTML, disable_web_page_preview=True,
        reply_markup=kb_vertical([("🔄 تحديث", "invsup_panel"), ("🔙 القائمة الرئيسية", "main_menu")]))


# ==================== الترقي لمشرف دعوات (للأعضاء) ====================
async def invsup_promo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    uid = query.from_user.id
    if is_invite_sup(uid):
        await invsup_panel(update, context)
        return
    cfg = get_invsup_config()
    if not cfg["enabled"]:
        await query.answer("⏸ هذه الخدمة متوقفة حالياً.", show_alert=True)
        return
    await query.edit_message_text(
        html.escape(cfg["promo_text"]), parse_mode=ParseMode.HTML, disable_web_page_preview=True,
        reply_markup=kb_vertical([("🙋 تطوع لأكون مشرفاً", "invsup_vol"), ("🔙 القائمة الرئيسية", "main_menu")]))


async def invsup_volunteer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await check_forced_channel(update, context):
        return
    query = update.callback_query
    uid = query.from_user.id
    if uid == OWNER_ID:
        await query.answer("أنت المالك ولا تحتاج للترقي.", show_alert=True)
        return
    if not get_invsup_config()["enabled"]:
        await query.answer("⏸ هذه الخدمة متوقفة حالياً.", show_alert=True)
        return
    restriction = get_any_restriction_message(get_user(uid))
    if restriction:
        await query.edit_message_text(restriction, reply_markup=kb_single("🔙 القائمة الرئيسية", "main_menu"))
        return
    db = _invsup_load()
    first_time = str(uid) not in db["supervisors"]
    if first_time:
        db["supervisors"][str(uid)] = _new_supervisor_record(db, "volunteer")
        _invsup_save(db)
    link = invsup_link((await context.bot.get_me()).username, db["supervisors"][str(uid)]["code"])
    await query.edit_message_text(
        "🎉 <b>مبارك! لقد أصبحت مشرف دعوات</b>\n\n"
        "هذا رابط الدعوات الخاص بك، شاركه مع الأشخاص الجدد:\n"
        f"<code>{link}</code>\n\n"
        "كل عضو ينضم عبره يُسجَّل تحت اسمك، وتتابع أعدادهم من «🔗 رابط المشرفين».",
        parse_mode=ParseMode.HTML, disable_web_page_preview=True,
        reply_markup=kb_vertical([("🔗 رابط المشرفين", "invsup_panel"), ("🔙 القائمة الرئيسية", "main_menu")]))
    if first_time:
        user = query.from_user
        who = f"@{user.username}" if user.username else user.full_name
        await _safe_send(context, OWNER_ID,
                         f"🙋 <b>عضو تطوّع ليصبح مشرف دعوات</b>\n\n👤 {html.escape(str(who))} — <code>{uid}</code>")


# ==================== إدارة المالك ====================
def _owner_only_guard(update: Update) -> bool:
    return update.effective_user.id == OWNER_ID


async def invsup_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _owner_only_guard(update):
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    if context.user_data.get("mode") in INVSUP_MODES:
        context.user_data.pop("mode", None)
    cfg = get_invsup_config()
    db = _invsup_load()
    lines = []
    for sid in sorted(db["supervisors"], key=int):
        rep = _period_report(db, int(sid), "d1")
        lines.append(f"• <code>{sid}</code> — انضم {rep['joined']} | باعوا {rep['sold']}")
    text = (
        "🎟 <b>مشرفو الدعوة</b>\n\n"
        f"الحالة: <b>{'مفعّل' if cfg['enabled'] else 'متوقف'}</b>\n"
        f"👥 عدد المشرفين: <b>{len(db['supervisors'])}</b>\n"
        f"📝 نص الترقي: <b>{'مخصّص' if cfg['promo_custom'] else 'افتراضي'}</b>\n\n"
        "<b>اليوم:</b>\n" + ("\n".join(lines) if lines else "<i>لا يوجد مشرفو دعوة بعد</i>"))
    buttons = [
        ("➕ إضافة مشرف دعوة", "invsup_add"),
        ("🗑 حذف مشرف دعوة", "invsup_rm_menu"),
        ("📝 نص الترقي", "invsup_ptext"),
        ("🔍 فحص المشرفين", "invsup_insp"),
        ("⏸ إيقاف النظام" if cfg["enabled"] else "▶️ تشغيل النظام", "invsup_toggle"),
        ("🔙 الإدارية", "admin_management"),
    ]
    await query.edit_message_text(_clip(text), parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


async def invsup_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE, mode: str):
    query = update.callback_query
    context.user_data["mode"] = mode
    if mode == "invsup_ptext":
        cfg = get_invsup_config()
        await query.edit_message_text(
            "📝 أرسل الآن النص الذي سيظهر للعضو عند ضغطه على «الترقي لمشرف دعوات» "
            f"(حتى {PROMO_TEXT_MAX} حرفاً).\n\nالنص الحالي:\n──────────\n{cfg['promo_text']}",
            reply_markup=kb_vertical([("↩️ العودة للنص الافتراضي", "invsup_ptext_reset"),
                                      ("🔙 إلغاء", "invsup_menu")]))
        return
    await query.edit_message_text("➕ أرسل معرّف العضو الرقمي الذي تريد تعيينه مشرف دعوة:",
                                  reply_markup=kb_single("🔙 إلغاء", "invsup_menu"))


async def handle_invsup_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mode = context.user_data.get("mode")
    if not _owner_only_guard(update):
        return
    text = (update.message.text or "").strip()
    back = kb_single("🔙 مشرفو الدعوة", "invsup_menu")
    if mode == "invsup_ptext":
        if not text or len(text) > PROMO_TEXT_MAX:
            await update.message.reply_text(f"⚠️ أرسل نصاً من 1 إلى {PROMO_TEXT_MAX} حرفاً.")
            return
        _set_invsup_config(promo_text=text)
        context.user_data.pop("mode", None)
        await update.message.reply_text("✅ تم حفظ نص الترقي. هكذا سيظهر للأعضاء:\n──────────\n" + text,
                                        reply_markup=back)
        return
    if mode == "invsup_add":
        if not text.isdigit() or int(text) <= 0:
            await update.message.reply_text("⚠️ أرسل معرّفاً رقمياً صحيحاً.")
            return
        sid = int(text)
        if sid == OWNER_ID:
            await update.message.reply_text("⚠️ لا يمكن تعيين المالك مشرف دعوة.")
            return
        db = _invsup_load()
        if str(sid) in db["supervisors"]:
            await update.message.reply_text("ℹ️ هذا العضو مشرف دعوة بالفعل.", reply_markup=back)
            context.user_data.pop("mode", None)
            return
        db["supervisors"][str(sid)] = _new_supervisor_record(db, "owner")
        _invsup_save(db)
        context.user_data.pop("mode", None)
        await update.message.reply_text(f"✅ تم تعيين `{sid}` مشرف دعوة.",
                                        parse_mode=ParseMode.MARKDOWN, reply_markup=back)
        await _safe_send(context, sid, (
            "🎉 <b>تم تعيينك مشرف دعوة!</b>\n\n"
            "افتح /start ثم اضغط «🔗 رابط المشرفين» لتحصل على رابطك وتتابع المنضمين."))


async def invsup_ptext_reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _owner_only_guard(update):
        await update.callback_query.answer("🚫 مالك فقط.", show_alert=True)
        return
    _set_invsup_config(promo_text="")
    context.user_data.pop("mode", None)
    await update.callback_query.edit_message_text(
        "✅ عاد نص الترقي إلى النص الافتراضي.", reply_markup=kb_single("🔙 مشرفو الدعوة", "invsup_menu"))


async def invsup_rm_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _owner_only_guard(update):
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    db = _invsup_load()
    buttons = [(f"🗑 {sid}", f"invsup_rm:{sid}") for sid in sorted(db["supervisors"], key=int)]
    buttons.append(("🔙 مشرفو الدعوة", "invsup_menu"))
    text = "🗑 <b>اختر مشرف الدعوة المراد حذفه:</b>" if len(buttons) > 1 else "📭 لا يوجد مشرفو دعوة."
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


async def invsup_rm_execute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _owner_only_guard(update):
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    sid = query.data.split(":", 1)[1]
    db = _invsup_load()
    if db["supervisors"].pop(sid, None) is not None:
        _invsup_save(db)
        await _safe_send(context, int(sid), "ℹ️ تم إلغاء تعيينك كمشرف دعوة.")
    await query.edit_message_text(f"✅ تم حذف مشرف الدعوة {sid}.",
                                  reply_markup=kb_single("🔙 مشرفو الدعوة", "invsup_menu"))


async def invsup_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _owner_only_guard(update):
        await update.callback_query.answer("🚫 مالك فقط.", show_alert=True)
        return
    _set_invsup_config(enabled=not get_invsup_config()["enabled"])
    await invsup_menu(update, context)


# ==================== فحص المشرفين (المالك) ====================
def _clip(text: str) -> str:
    return text if len(text) <= 3900 else text[:3850] + "\n…"


async def invsup_inspect_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _owner_only_guard(update):
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.edit_message_text(
        "🔍 <b>فحص مشرفي الدعوة</b>\n\n"
        "👤 <b>فحص مشرف</b>: اختر المشرف ثم الفترة، فترى عدد المنضمين وعدد الحسابات التي باعوها، "
        "ثم تفلتر المنضمين من الأكثر بيعاً.\n"
        "📊 <b>فحص عام</b>: كل المشرفين لفترة تختارها، مرتبين بحسب المبيعات.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([("👤 فحص مشرف", "invsup_insp3"), ("📊 فحص عام", "invsup_insp1"),
                                  ("🔙 مشرفو الدعوة", "invsup_menu")]))


async def invsup_inspect_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    db = _invsup_load()
    buttons = [(f"👤 {sid}", f"invsup_p:{sid}") for sid in sorted(db["supervisors"], key=int)]
    buttons.append(("🔙 الفحص", "invsup_insp"))
    await query.edit_message_text("👤 <b>فحص مشرف</b>\n\nاختر المشرف:" if len(buttons) > 1 else "📭 لا يوجد مشرفون.",
                                  parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


async def invsup_inspect_periods(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """اختيار الفترة لمشرف: invsup_p:<sid>"""
    query = update.callback_query
    sid = query.data.split(":", 1)[1]
    if sid not in _invsup_load()["supervisors"]:
        await query.answer("المشرف غير موجود.", show_alert=True)
        return
    await query.edit_message_text(
        f"👤 المشرف <code>{sid}</code>\n\n📆 اختر الفترة:", parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([(label, f"invsup_pp:{sid}:{key}") for key, (label, _) in PERIODS.items()]
                                 + [("🔙 اختيار مشرف", "invsup_insp3")]))


async def invsup_inspect_person(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """invsup_pp:<sid>:<period> — ملخص المشرف للفترة."""
    query = update.callback_query
    _, sid, key = query.data.split(":")
    db = _invsup_load()
    if sid not in db["supervisors"] or key not in PERIODS:
        await query.answer("المشرف غير موجود.", show_alert=True)
        return
    rep = await asyncio.to_thread(_period_report, db, int(sid), key)
    info = db["supervisors"][sid]
    text = (
        f"👤 <b>المشرف <code>{sid}</code></b>\n"
        f"🗓 عُيّن: {html.escape(str(info.get('added_at', ''))[:10])}\n"
        f"📅 الفترة: <b>{PERIODS[key][0]}</b> (من {rep['start']})\n\n"
        f"👥 المنضمون: <b>{rep['joined']}</b>\n"
        f"📧 الحسابات التي باعوها: <b>{rep['sold']}</b>\n"
        f"   {_breakdown(rep)}\n"
        f"🧑‍💼 منضمون باعوا فعلاً: <b>{rep['sellers']}</b> من {rep['joined']}\n\n"
        "ℹ️ المحسوب هو ما باعه الأعضاء الذين انضموا عبر المشرف في هذه الفترة."
    )
    await query.edit_message_text(
        text, parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([("👥 فلترة المنضمين", f"invsup_f:{sid}:{key}:0"),
                                  ("📆 فترة أخرى", f"invsup_p:{sid}"),
                                  ("🔄 تحديث", f"invsup_pp:{sid}:{key}"),
                                  ("🔙 اختيار مشرف", "invsup_insp3")]))


async def invsup_inspect_filter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """invsup_f:<sid>:<period>:<page> — المنضمون مرتبين من الأكثر بيعاً إلى الأقل."""
    query = update.callback_query
    _, sid, key, page_raw = query.data.split(":")
    db = _invsup_load()
    if sid not in db["supervisors"] or key not in PERIODS:
        await query.answer("المشرف غير موجود.", show_alert=True)
        return
    rep = await asyncio.to_thread(_period_report, db, int(sid), key)
    rows = rep["rows"]
    pages = max(1, (len(rows) + FILTER_PAGE_SIZE - 1) // FILTER_PAGE_SIZE)
    page = min(max(0, int(page_raw) if page_raw.isdigit() else 0), pages - 1)
    chunk = rows[page * FILTER_PAGE_SIZE:(page + 1) * FILTER_PAGE_SIZE]
    lines = []
    for n, (uid, c) in enumerate(chunk, page * FILTER_PAGE_SIZE + 1):
        who = f"<code>{uid}</code>" + (f" {html.escape(c['label'])}" if c["label"] else "")
        lines.append(f"{n}. {who} — <b>{c['sold']}</b> إيميل"
                     + (f" (✅ {c['accepted']})" if c["sold"] else ""))
    text = (f"👥 <b>منضمو <code>{sid}</code></b> — {PERIODS[key][0]}\n"
            f"المنضمون {rep['joined']} | الحسابات المباعة {rep['sold']} — مرتبة من الأعلى إلى الأقل\n\n"
            + ("\n".join(lines) if lines else "<i>لا يوجد منضمون في هذه الفترة</i>")
            + (f"\n\nصفحة {page + 1}/{pages}" if pages > 1 else ""))
    nav = []
    if page > 0:
        nav.append(("⬅️ السابق", f"invsup_f:{sid}:{key}:{page - 1}"))
    if page < pages - 1:
        nav.append(("التالي ➡️", f"invsup_f:{sid}:{key}:{page + 1}"))
    buttons = ([nav] if nav else []) + [("🔙 ملخص المشرف", f"invsup_pp:{sid}:{key}")]
    await query.edit_message_text(_clip(text), parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


async def invsup_inspect_general_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.edit_message_text(
        "📊 <b>فحص عام</b>\n\n📆 اختر الفترة:", parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([(label, f"invsup_g:{key}") for key, (label, _) in PERIODS.items()]
                                 + [("🔙 الفحص", "invsup_insp")]))


async def invsup_inspect_general(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """invsup_g:<period> — كل المشرفين مرتبين بحسب المبيعات."""
    query = update.callback_query
    key = query.data.split(":", 1)[1]
    if key not in PERIODS:
        return
    db = _invsup_load()

    def build():
        return {sid: _period_report(db, int(sid), key) for sid in db["supervisors"]}
    reports = await asyncio.to_thread(build)
    ranked = sorted(reports, key=lambda s: (-reports[s]["sold"], -reports[s]["joined"], int(s)))
    lines = [f"{n}. <code>{sid}</code> — انضم {reports[sid]['joined']} | باعوا {reports[sid]['sold']}"
             for n, sid in enumerate(ranked, 1)]
    text = (f"📊 <b>فحص عام</b> — {PERIODS[key][0]}\n\n" + ("\n".join(lines) if lines else "<i>لا يوجد مشرفون</i>")
            + f"\n\n📈 الإجمالي: انضم {sum(r['joined'] for r in reports.values())} | "
              f"باعوا {sum(r['sold'] for r in reports.values())}")
    await query.edit_message_text(
        _clip(text), parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([("📆 فترة أخرى", "invsup_insp1"), ("🔙 الفحص", "invsup_insp")]))


# ==================== الموجّه ====================
_OWNER_ONLY_PREFIXES = ("invsup_insp1", "invsup_insp2", "invsup_insp3", "invsup_p:", "invsup_pp:",
                        "invsup_f:", "invsup_g:", "invsup_ptext_reset", "invsup_wk:")


async def invsup_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = update.callback_query.data
    if data == "invsup_panel":
        await invsup_panel(update, context)
    elif data == "invsup_promo":
        await invsup_promo(update, context)
    elif data == "invsup_vol":
        await invsup_volunteer(update, context)
    elif data == "invsup_menu":
        await invsup_menu(update, context)
    elif data in INVSUP_MODES or data == "invsup_insp" or data.startswith(_OWNER_ONLY_PREFIXES) \
            or data in ("invsup_rm_menu", "invsup_toggle") or data.startswith("invsup_rm:"):
        if not _owner_only_guard(update):
            await update.callback_query.answer("🚫 مالك فقط.", show_alert=True)
            return
        if data in INVSUP_MODES:
            await invsup_prompt(update, context, data)
        elif data == "invsup_ptext_reset":
            await invsup_ptext_reset(update, context)
        elif data == "invsup_insp":
            await invsup_inspect_menu(update, context)
        elif data in ("invsup_insp1", "invsup_insp2"):
            await invsup_inspect_general_pick(update, context)
        elif data == "invsup_insp3":
            await invsup_inspect_pick(update, context)
        elif data.startswith("invsup_p:"):
            await invsup_inspect_periods(update, context)
        elif data.startswith("invsup_pp:"):
            await invsup_inspect_person(update, context)
        elif data.startswith("invsup_f:"):
            await invsup_inspect_filter(update, context)
        elif data.startswith("invsup_g:"):
            await invsup_inspect_general(update, context)
        elif data.startswith("invsup_wk:"):
            await update.callback_query.answer("ℹ️ أُلغي نظام الهدايا والصرف التلقائي للمشرفين.", show_alert=True)
        elif data == "invsup_rm_menu":
            await invsup_rm_menu(update, context)
        elif data.startswith("invsup_rm:"):
            await invsup_rm_execute(update, context)
        elif data == "invsup_toggle":
            await invsup_toggle(update, context)


__all__ = [name for name in globals() if not name.startswith("__")]
