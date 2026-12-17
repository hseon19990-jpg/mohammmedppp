"""مشرفو الدعوة (رابط المشرفين).

المالك يعيّن مشرفي دعوة. لكل مشرف رابط خاص؛ كل عضو جديد يدخل عبره:
  • لا يحتاج لتفعيل البوت الأول، يكفيه الانضمام للقنوات الإجبارية.
  • إذا باع إيميلاً في نفس يوم انضمامه يُحتسب للمشرف في عدّاد ذلك اليوم.

القاعدة اليومية (بتوقيت العراق، العداد يبدأ من جديد كل يوم):
  • إذا وصل عدد المدعوين الذين تم قبول إيميلهم إلى «الحد الأدنى للدعوات»
    يحصل المشرف على «ربح المشرفين» مرة واحدة في ذلك اليوم.
  • إيميل المدعو يُحتسب كمبيع بمجرد بيعه، لكن الصرف ينتظر قبول الإيميلات كلها.
  • إن رُفض إيميل مدعو نقص العدّاد؛ وقد يحتاج المشرف لجلب احتياط.

الحالة تُحسب ديناميكياً من سجلات الأعضاء (قيد المراجعة / مقبول / مرفوض)،
فلا حاجة لتعديل مسارات القبول والرفض الموجودة.
"""

from telegram_bot.core import *

INVITE_SUP_DB = DATA_DIR / "invite_supervisors.json"
INVSUP_PAYLOAD_PREFIX = "SUP_"
INVSUP_LOOKBACK_DAYS = 14          # أقدم يوم ننتظر فيه قبول الإيميلات
INVSUP_MODES = {"invsup_add", "invsup_min", "invsup_reward", "invsup_weekly"}
INSPECT_DAYS = 30                  # نافذة الفحص المفصّل


# ==================== التخزين والإعدادات ====================
def _invsup_load() -> dict:
    db = load_json(INVITE_SUP_DB)
    for key in ("supervisors", "invitees", "payouts", "notified", "weekly"):
        if not isinstance(db.get(key), dict):
            db[key] = {}
    return db


def _invsup_save(db: dict) -> None:
    save_json(INVITE_SUP_DB, db)


def get_invsup_config() -> dict:
    cfg = load_config().get("invite_sup")
    if not isinstance(cfg, dict):
        cfg = {}
    try:
        min_invites = max(1, int(cfg.get("min_invites", 15) or 15))
    except (TypeError, ValueError):
        min_invites = 15
    try:
        reward = max(0.0, float(cfg.get("reward", 3.0) or 0.0))
    except (TypeError, ValueError):
        reward = 3.0
    try:
        weekly = max(0.0, float(cfg.get("weekly_gift", 0.0) or 0.0))
    except (TypeError, ValueError):
        weekly = 0.0
    return {"enabled": bool(cfg.get("enabled", True)), "min_invites": min_invites,
            "reward": round(reward, 2), "weekly_gift": round(weekly, 2)}


def _set_invsup_config(**changes) -> None:
    config = load_config()
    cfg = dict(get_invsup_config())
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


# ==================== حساب الحالة ====================
def _invitee_status(uid: int) -> Tuple[str, str]:
    """(الحالة، وقت البيع الأول) — الحالة: none | pending | accepted | rejected."""
    ud = get_user(uid)
    if ud.get("approved_accounts"):
        status = "accepted"
    elif ud.get("pending_requests"):
        status = "pending"
    elif ud.get("rejected_requests"):
        status = "rejected"
    else:
        status = "none"
    return status, str(ud.get("last_sold_at") or "")


def _bucket_stats(db: dict, uids: List[str], day: str) -> Tuple[dict, bool]:
    """إحصاءات يوم واحد لمشرف. يعيد (الإحصاءات، هل تغيّر db)."""
    dirty = False
    stats = {"joined": len(uids), "pending": 0, "accepted": 0, "rejected": 0, "late": 0}
    for uid in uids:
        info = db["invitees"][uid]
        status, last_sold = _invitee_status(int(uid))
        if status != "none" and not info.get("sold_at"):
            joined = parse_iso_datetime(info.get("joined_at"))
            sold = parse_iso_datetime(last_sold)
            if not sold or (joined and sold < joined):
                sold = datetime.now(timezone.utc)
            info["sold_at"] = sold.isoformat()
            dirty = True
        if status == "none":
            continue
        sold_at = parse_iso_datetime(info.get("sold_at"))
        if not sold_at or _iraq_day(sold_at) != day:
            stats["late"] += 1          # باع في يوم غير يوم الانضمام: لا يُحتسب
            continue
        stats[status] += 1
    stats["sold"] = stats["pending"] + stats["accepted"]
    return stats, dirty


def _group_invitees(db: dict, sid: Optional[int] = None, min_day: str = "") -> Dict[Tuple[int, str], List[str]]:
    groups: Dict[Tuple[int, str], List[str]] = {}
    for uid, info in db["invitees"].items():
        if sid is not None and info.get("sup") != sid:
            continue
        if min_day and info.get("day", "") < min_day:
            continue
        groups.setdefault((info.get("sup"), info.get("day")), []).append(uid)
    return groups


def _paid(db: dict, sid: int, day: str) -> bool:
    return day in db["payouts"].get(str(sid), {})


def _total_earned(db: dict, sid: int) -> float:
    return sum(float(p.get("amount", 0)) for p in db["payouts"].get(str(sid), {}).values())


def _status_line(stats: dict, cfg: dict, paid: bool, day_open: bool) -> str:
    need = cfg["min_invites"]
    if paid:
        return "✅ تم صرف ربح هذا اليوم"
    if stats["accepted"] >= need:
        return "✅ اكتمل الشرط، سيُصرف الربح خلال لحظات"
    if stats["sold"] >= need:
        return (f"⏳ جلبت {stats['sold']} وجميعهم باعوا، لكن يجب انتظار قبول "
                f"الإيميلات الـ{need} الخاصة بهم ({stats['accepted']}/{need} مقبول)")
    if day_open:
        return f"ينقصك {need - stats['sold']} مدعوّين يبيعون إيميلاً قبل نهاية اليوم"
    return "❌ انتهى اليوم دون إكمال الحد الأدنى"


# ==================== الصرف والإشعارات ====================
def _credit_supervisor(sid: int, amount: float, day: str, note: str = "") -> None:
    ud = get_user(sid)
    ud["balance"] = clamp_money(float(ud.get("balance", 0.0)) + amount)
    ud["total_credited_balance"] = clamp_money(float(ud.get("total_credited_balance", 0.0)) + amount)
    add_transaction(ud, "credit", amount, note or f"ربح مشرف الدعوة ({day})")
    save_user(sid, ud)


async def _safe_send(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str, markup=None) -> None:
    try:
        kwargs = {"reply_markup": markup} if markup else {}
        await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML, **kwargs)
    except Exception:
        logger.warning("invsup: could not message %s", chat_id)


# ==================== الأسبوع والهدية الأسبوعية ====================
def _anchor_day(db: dict, sid) -> datetime:
    """يوم بداية أسابيع المشرف = يوم تعيينه (بتوقيت العراق)."""
    info = db["supervisors"].get(str(sid)) or {}
    added = parse_iso_datetime(info.get("added_at")) or datetime.now(timezone.utc)
    return datetime.strptime(_iraq_day(added), "%Y-%m-%d")


def _week_days(db: dict, sid, any_day: str) -> List[str]:
    """الأسبوع الخاص بالمشرف: 7 أيام متتالية تبدأ من يوم تعيينه ثم تتكرر كل 7 أيام.
    مثال: عُيّن يوم الثلاثاء ⇒ أسبوعه من الثلاثاء إلى الاثنين التالي."""
    anchor = _anchor_day(db, sid)
    offset = (datetime.strptime(any_day, "%Y-%m-%d") - anchor).days
    start = anchor + timedelta(days=7 * (offset // 7))
    return [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]


def _week_complete(db: dict, sid: int, days: List[str]) -> bool:
    return all(_paid(db, sid, d) for d in days)


def _week_label(days: List[str]) -> str:
    return f"{days[0]} → {days[-1]}"


def _weekly_requests(db: dict, cfg: dict, today: str, now: datetime) -> List[Tuple[int, str, Any]]:
    """يُنشئ طلبات موافقة المالك للأسابيع المكتملة (كل أيامها السبعة مصروفة)."""
    out = []
    if cfg["weekly_gift"] <= 0:
        return out
    for sid in db["supervisors"]:
        weeks = {tuple(_week_days(db, sid, _iraq_day(now - timedelta(days=7 * i)))) for i in range(5)}
        anchor = _anchor_day(db, sid).strftime("%Y-%m-%d")
        for days in sorted(weeks):
            if days[0] < anchor:
                continue
            key = days[0]
            if db["weekly"].get(sid, {}).get(key) or not _week_complete(db, int(sid), list(days)):
                continue
            db["weekly"].setdefault(sid, {})[key] = {
                "status": "awaiting", "amount": cfg["weekly_gift"], "requested_at": now.isoformat()}
            markup = kb_vertical([
                (f"✅ منح ${cfg['weekly_gift']:.2f}", f"invsup_wk:ok:{sid}:{key}"),
                ("❌ عدم المنح", f"invsup_wk:no:{sid}:{key}"),
                ("🔍 فحص المشرف", f"invsup_p:{sid}")])
            out.append((OWNER_ID, (
                f"🎁 <b>طلب هدية أسبوعية</b>\n\n"
                f"👤 المشرف: <code>{sid}</code>\n"
                f"📅 الأسبوع: {_week_label(list(days))}\n"
                f"أكمل الحد اليومي (<b>{cfg['min_invites']}</b>) في الأيام السبعة كلها ✅\n"
                f"💰 قيمة الهدية: <b>${cfg['weekly_gift']:.2f}</b>\n\nهل تمنحه الهدية؟"), markup))
    return out


async def invsup_weekly_decision(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _owner_only_guard(update):
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    _, action, sid, week = query.data.split(":")
    db = _invsup_load()
    rec = db["weekly"].get(sid, {}).get(week)
    if not rec or rec.get("status") != "awaiting":
        await query.answer("تمت معالجة هذا الطلب سابقاً.", show_alert=True)
        return
    now = datetime.now(timezone.utc).isoformat()
    if action == "ok":
        rec.update(status="paid", decided_at=now)
        _credit_supervisor(int(sid), float(rec["amount"]), week, f"هدية أسبوعية لمشرف الدعوة ({week})")
        _invsup_save(db)
        await _safe_send(context, int(sid), (
            f"🎁 <b>هدية أسبوعية!</b>\n\nأكملت الحد اليومي طوال أسبوع كامل، "
            f"فأُضيف <b>${float(rec['amount']):.2f}</b> إلى رصيدك. استمر 👏"))
        text = f"✅ مُنحت الهدية الأسبوعية (${float(rec['amount']):.2f}) للمشرف {sid}."
    else:
        rec.update(status="declined", decided_at=now)
        _invsup_save(db)
        text = f"❌ لم تُمنح الهدية الأسبوعية للمشرف {sid}."
    await query.edit_message_text(text, reply_markup=kb_single("🔙 مشرفو الدعوة", "invsup_menu"))


async def invsup_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """مهمة دورية: تصرف الأرباح المستحقة وتُرسل تنبيهات التقدّم للمشرفين."""
    cfg = get_invsup_config()
    if not cfg["enabled"]:
        return
    db = _invsup_load()
    if not db["supervisors"] or not db["invitees"]:
        return
    now = datetime.now(timezone.utc)
    today = _iraq_day(now)
    min_day = _iraq_day(now - timedelta(days=INVSUP_LOOKBACK_DAYS))
    need = cfg["min_invites"]
    dirty = False
    outbox: List[Tuple[int, str]] = []

    for (sid, day), uids in _group_invitees(db, min_day=min_day).items():
        if str(sid) not in db["supervisors"] or _paid(db, sid, day):
            continue
        stats, changed = _bucket_stats(db, uids, day)
        dirty = dirty or changed
        day_open = day == today
        last = db["notified"].setdefault(str(sid), {}).setdefault(
            day, {"sold": 0, "accepted": 0, "rejected": 0, "closed": False})

        if cfg["reward"] > 0 and stats["accepted"] >= need:
            _credit_supervisor(sid, cfg["reward"], day)       # لا await بين الفحص والحفظ: صرف واحد فقط
            db["payouts"].setdefault(str(sid), {})[day] = {
                "amount": cfg["reward"], "min": need, "paid_at": now.isoformat()}
            dirty = True
            outbox.append((sid, (
                f"🎉 <b>مبروك! حصلت على ربح مشرف الدعوة</b>\n\n"
                f"📅 يوم {day}: تم قبول إيميلات <b>{stats['accepted']}</b> من مدعوّيك\n"
                f"💰 أُضيف إلى رصيدك: <b>${cfg['reward']:.2f}</b>")))
            outbox.append((OWNER_ID, (
                f"💼 <b>ربح مشرف دعوة صُرف</b>\n\n👤 <code>{sid}</code>\n"
                f"📅 {day} — 👥 {stats['accepted']} مقبول\n💰 ${cfg['reward']:.2f}")))
            continue

        message = ""
        if stats["rejected"] > last["rejected"]:
            message = (f"⚠️ <b>رُفض إيميل أحد مدعوّيك</b>\n\n"
                       f"العدّاد الآن: <b>{stats['sold']}/{need}</b> باعوا، "
                       f"و<b>{stats['accepted']}/{need}</b> مقبول.\n")
            if day_open:
                message += "جلب المزيد من الأشخاص اليوم يعوّض الناقص."
            else:
                message += "انتهى هذا اليوم، لا يمكن إضافة مدعوّين جدد إليه."
        elif stats["sold"] >= need and stats["accepted"] < need and \
                (stats["sold"], stats["accepted"]) != (last["sold"], last["accepted"]):
            spare = stats["sold"] - need
            message = (f"📧 <b>لقد قمت بجلب {stats['sold']} شخصاً، وجميعهم قاموا بالبيع.</b>\n\n"
                       f"لكن يجب عليك انتظار قبول الإيميلات الـ{need} الخاصة بهم "
                       f"(مقبول الآن: {stats['accepted']}/{need}).\n")
            message += ("💡 ننصحك بجلب المزيد احتياطاً؛ فإذا رُفض أحد الإيميلات يكون لديك بديل."
                        if spare == 0 else
                        f"💡 لديك {spare} احتياطياً إضافياً يغطي أي رفض.")
        if not day_open and not last["closed"] and stats["sold"] < need:
            message = (f"📅 انتهى يوم {day}: بعت {stats['sold']} من {need} فقط، "
                       f"لذلك لا ربح لهذا اليوم وبدأ عدّاد جديد.")
            last["closed"] = True
        if message:
            outbox.append((sid, message))
        last.update({"sold": stats["sold"], "accepted": stats["accepted"], "rejected": stats["rejected"]})
        dirty = True

    for item in _weekly_requests(db, cfg, today, now):
        outbox.append(item)
        dirty = True

    # تنظيف سجلّ الإشعارات القديم
    for sid_key in list(db["notified"]):
        for day_key in list(db["notified"][sid_key]):
            if day_key < min_day:
                del db["notified"][sid_key][day_key]
                dirty = True
    if dirty:
        _invsup_save(db)
    for chat_id, text, *markup in [(o[0], o[1], *o[2:]) for o in outbox]:
        await _safe_send(context, chat_id, text, markup[0] if markup else None)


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
    today = _iraq_day(datetime.now(timezone.utc))
    uids = _group_invitees(db, sid=uid).get((uid, today), [])
    stats, dirty = _bucket_stats(db, uids, today)
    if dirty:
        _invsup_save(db)
    paid = _paid(db, uid, today)
    text = (
        "🔗 <b>رابط المشرفين</b>\n\n"
        "شارك هذا الرابط مع الأشخاص الجدد:\n"
        f"<code>{link}</code>\n\n"
        "ℹ️ من يدخل عبر رابطك لا يحتاج لتفعيل البوت الأول، يكفيه الانضمام للقنوات الإجبارية.\n\n"
        f"📅 <b>اليوم ({today}) — يتجدد العدّاد منتصف الليل بتوقيت العراق</b>\n"
        f"👥 انضموا عبر رابطك: <b>{stats['joined']}</b>\n"
        f"📧 باعوا إيميلاً: <b>{stats['sold']}/{cfg['min_invites']}</b>\n"
        f"✅ قُبلت إيميلاتهم: <b>{stats['accepted']}/{cfg['min_invites']}</b>\n"
        f"❌ رُفضت: <b>{stats['rejected']}</b>\n"
        f"💰 ربح اليوم عند الإكمال: <b>${cfg['reward']:.2f}</b>\n\n"
        f"{_status_line(stats, cfg, paid, True)}\n\n"
        f"🏦 مجموع ما ربحته: <b>${_total_earned(db, uid):.2f}</b>\n\n"
        f"📌 شروط الربح: ادعُ <b>{cfg['min_invites']}</b> شخصاً جديداً يبيعون إيميلاً في نفس يوم "
        "انضمامهم، ويجب أن تُقبل إيميلاتهم كلها. يُنصح بجلب عدد أكبر احتياطاً."
    )
    if not cfg["enabled"]:
        text += "\n\n⏸ النظام متوقف مؤقتاً من المالك."
    await query.edit_message_text(
        text, parse_mode=ParseMode.HTML, disable_web_page_preview=True,
        reply_markup=kb_vertical([("🔄 تحديث", "invsup_panel"), ("🔙 القائمة الرئيسية", "main_menu")]))


# ==================== إدارة المالك ====================
def _owner_only_guard(update: Update) -> bool:
    return update.effective_user.id == OWNER_ID


async def invsup_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _owner_only_guard(update):
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    for key in ("mode",):
        if context.user_data.get(key) in INVSUP_MODES:
            context.user_data.pop(key, None)
    cfg = get_invsup_config()
    db = _invsup_load()
    today = _iraq_day(datetime.now(timezone.utc))
    groups = _group_invitees(db, min_day=today)
    dirty = False
    lines = []
    for sid in sorted(db["supervisors"], key=int):
        stats, changed = _bucket_stats(db, groups.get((int(sid), today), []), today)
        dirty = dirty or changed
        paid = "✅" if _paid(db, int(sid), today) else ""
        lines.append(f"• <code>{sid}</code> — انضم {stats['joined']} | باع {stats['sold']} | "
                     f"مقبول {stats['accepted']}/{cfg['min_invites']} {paid}")
    if dirty:
        _invsup_save(db)
    text = (
        "🎟 <b>مشرفو الدعوة</b>\n\n"
        f"الحالة: <b>{'مفعّل' if cfg['enabled'] else 'متوقف'}</b>\n"
        f"🎯 الحد الأدنى للدعوات (يومياً): <b>{cfg['min_invites']}</b>\n"
        f"💰 ربح المشرفين (يومياً): <b>${cfg['reward']:.2f}</b>\n"
        f"🎁 الهدية الأسبوعية: <b>${cfg['weekly_gift']:.2f}</b>\n"
        f"👥 عدد المشرفين: <b>{len(db['supervisors'])}</b>\n\n"
        f"<b>تقدّم اليوم ({today}):</b>\n" + ("\n".join(lines) if lines else "<i>لا يوجد مشرفو دعوة بعد</i>"))
    buttons = [
        ("➕ إضافة مشرف دعوة", "invsup_add"),
        ("🗑 حذف مشرف دعوة", "invsup_rm_menu"),
        ("🎯 الحد الأدنى للدعوات", "invsup_min"),
        ("💰 ربح المشرفين", "invsup_reward"),
        ("🎁 الهدية الأسبوعية", "invsup_weekly"),
        ("🔍 فحص المشرفين", "invsup_insp"),
        ("⏸ إيقاف النظام" if cfg["enabled"] else "▶️ تشغيل النظام", "invsup_toggle"),
        ("🔙 الإدارية", "admin_management"),
    ]
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


async def invsup_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE, mode: str):
    query = update.callback_query
    cfg = get_invsup_config()
    prompts = {
        "invsup_add": "➕ أرسل معرّف العضو الرقمي الذي تريد تعيينه مشرف دعوة:",
        "invsup_min": (f"🎯 أرسل الحد الأدنى لعدد الأشخاص الذين يجب على المشرف دعوتهم يومياً "
                       f"(الحالي: {cfg['min_invites']}):"),
        "invsup_weekly": (f"🎁 أرسل قيمة الهدية الأسبوعية بالدولار (تُعرض عليك للموافقة قبل صرفها، "
                          f"أرسل 0 للإيقاف) — الحالية: ${cfg['weekly_gift']:.2f}:"),
        "invsup_reward": (f"💰 أرسل ربح المشرف اليومي بالدولار عند إكمال الحد "
                          f"(الحالي: ${cfg['reward']:.2f}):"),
    }
    context.user_data["mode"] = mode
    await query.edit_message_text(prompts[mode], reply_markup=kb_single("🔙 إلغاء", "invsup_menu"))


async def handle_invsup_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mode = context.user_data.get("mode")
    if not _owner_only_guard(update):
        return
    text = (update.message.text or "").strip()
    back = kb_single("🔙 مشرفو الدعوة", "invsup_menu")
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
        db["supervisors"][str(sid)] = {"code": secrets.token_hex(4).upper(),
                                       "added_at": datetime.now(timezone.utc).isoformat()}
        _invsup_save(db)
        context.user_data.pop("mode", None)
        await update.message.reply_text(f"✅ تم تعيين `{sid}` مشرف دعوة.",
                                        parse_mode=ParseMode.MARKDOWN, reply_markup=back)
        await _safe_send(context, sid, (
            "🎉 <b>تم تعيينك مشرف دعوة!</b>\n\n"
            "افتح /start ثم اضغط «🔗 رابط المشرفين» لتحصل على رابطك وتتابع عدّادك اليومي."))
        return
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        await update.message.reply_text("⚠️ أرسل رقماً.")
        return
    if mode == "invsup_weekly":
        if value < 0 or value > 1000:
            await update.message.reply_text("⚠️ المبلغ يجب أن يكون بين 0 و1000.")
            return
        _set_invsup_config(weekly_gift=round(value, 2))
        reply = (f"✅ الهدية الأسبوعية: ${value:.2f}" if value else "✅ أُوقفت الهدية الأسبوعية.")
    elif mode == "invsup_min":
        if value < 1 or value > 10000 or int(value) != value:
            await update.message.reply_text("⚠️ أرسل عدداً صحيحاً بين 1 و10000.")
            return
        _set_invsup_config(min_invites=int(value))
        reply = f"✅ الحد الأدنى للدعوات اليومي: {int(value)}"
    else:
        if value < 0 or value > 1000:
            await update.message.reply_text("⚠️ المبلغ يجب أن يكون بين 0 و1000.")
            return
        _set_invsup_config(reward=round(value, 2))
        reply = f"✅ ربح المشرفين اليومي: ${value:.2f}"
    context.user_data.pop("mode", None)
    await update.message.reply_text(reply, reply_markup=back)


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


# ==================== الفحص بثلاثة مستويات ====================
def _days_stats(db: dict, sid: int, days: List[str], groups: dict) -> Tuple[Dict[str, dict], bool]:
    result, dirty = {}, False
    for day in days:
        stats, changed = _bucket_stats(db, groups.get((sid, day), []), day)
        dirty = dirty or changed
        result[day] = stats
    return result, dirty


def _strip(db: dict, sid: int, days: List[str], per_day: Dict[str, dict], cfg: dict, today: str) -> str:
    icons = []
    for d in days:
        st = per_day.get(d) or {"sold": 0, "joined": 0}
        if _paid(db, sid, d):
            icons.append("✅")
        elif d > today:
            icons.append("▫️")
        elif st["sold"] >= cfg["min_invites"]:
            icons.append("⏳")
        elif d == today:
            icons.append("🔸")
        else:
            icons.append("❌" if st["joined"] else "▪️")
    return "".join(icons)


def _inspect_data(db: dict, cfg: dict):
    now = datetime.now(timezone.utc)
    today = _iraq_day(now)
    window = [_iraq_day(now - timedelta(days=i)) for i in range(INSPECT_DAYS - 1, -1, -1)]
    groups = _group_invitees(db, min_day=window[0])
    rows, dirty = {}, False
    for sid in db["supervisors"]:
        per_day, changed = _days_stats(db, int(sid), window, groups)
        dirty = dirty or changed
        rows[sid] = per_day
    return today, window, rows, dirty


def _clip(text: str) -> str:
    return text if len(text) <= 3900 else text[:3850] + "\n…"


async def invsup_inspect_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _owner_only_guard(update):
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.edit_message_text(
        "🔍 <b>فحص مشرفي الدعوة</b>\n\n"
        "1️⃣ <b>عام</b>: ملخص كل المشرفين اليوم والأسبوع.\n"
        "2️⃣ <b>عام مفصّل</b>: الأكثر جلباً وبيعاً وقبولاً وربحاً ومواظبة.\n"
        "3️⃣ <b>شخصي</b>: كل تفاصيل مشرف واحد يوماً بيوم.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([("1️⃣ فحص عام", "invsup_insp1"), ("2️⃣ فحص عام مفصّل", "invsup_insp2"),
                                  ("3️⃣ فحص شخصي", "invsup_insp3"), ("🔙 مشرفو الدعوة", "invsup_menu")]))


async def invsup_inspect_general(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    cfg = get_invsup_config()
    db = _invsup_load()
    today, window, rows, dirty = _inspect_data(db, cfg)
    if dirty:
        _invsup_save(db)
    lines = []
    for sid in sorted(rows, key=lambda s: (-rows[s][today]["accepted"], int(s))):
        t = rows[sid][today]
        week = _week_days(db, sid, today)
        lines.append(f"• <code>{sid}</code> {_strip(db, int(sid), week, rows[sid], cfg, today)}\n"
                     f"   أسبوعه: {week[0][5:]} → {week[-1][5:]}\n"
                     f"   اليوم: انضم {t['joined']} | باع {t['sold']} | مقبول {t['accepted']}/{cfg['min_invites']}")
    text = (f"1️⃣ <b>فحص عام</b>\n📅 {today} — لكل مشرف أسبوعه الخاص (يبدأ من يوم تعيينه)\n"
            "✅ مصروف  ⏳ بانتظار القبول  🔸 اليوم  ❌ فائت  ▫️ قادم\n\n"
            + ("\n".join(lines) if lines else "<i>لا يوجد مشرفون</i>"))
    await query.edit_message_text(_clip(text), parse_mode=ParseMode.HTML,
                                  reply_markup=kb_vertical([("🔄 تحديث", "invsup_insp1"), ("🔙 الفحص", "invsup_insp")]))


async def invsup_inspect_detailed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    cfg = get_invsup_config()
    db = _invsup_load()
    today, window, rows, dirty = _inspect_data(db, cfg)
    if dirty:
        _invsup_save(db)
    agg = {}
    for sid, per_day in rows.items():
        agg[sid] = {
            "joined": sum(s["joined"] for s in per_day.values()),
            "sold": sum(s["sold"] for s in per_day.values()),
            "accepted": sum(s["accepted"] for s in per_day.values()),
            "rejected": sum(s["rejected"] for s in per_day.values()),
            "earned": sum(float(p.get("amount", 0)) + 0 for d, p in db["payouts"].get(sid, {}).items() if d >= window[0]),
            "days_paid": sum(1 for d in window if _paid(db, int(sid), d)),
            "gifts": sum(1 for r in db["weekly"].get(sid, {}).values() if r.get("status") == "paid"),
        }
    def board(title, key, fmt=lambda v: str(v)):
        ranked = sorted(agg, key=lambda s: -agg[s][key])[:5]
        body = "\n".join(f"{i}. <code>{s}</code> — {fmt(agg[s][key])}" for i, s in enumerate(ranked, 1) if agg[s][key])
        return f"<b>{title}</b>\n{body or '—'}"
    parts = [f"2️⃣ <b>فحص عام مفصّل</b> (آخر {INSPECT_DAYS} يوماً)\n",
             board("👥 الأكثر جلباً", "joined"), board("📧 الأكثر بيعاً (مدعوون باعوا)", "sold"),
             board("✅ الأكثر قبولاً", "accepted"), board("❌ الأكثر رفضاً", "rejected"),
             board("💰 الأكثر ربحاً", "earned", lambda v: f"${v:.2f}"),
             board("📆 الأكثر مواظبة (أيام أكمل فيها الحد)", "days_paid", lambda v: f"{v} يوم"),
             board("🎁 هدايا أسبوعية", "gifts")]
    totals = (f"\n📊 <b>الإجمالي:</b> {len(agg)} مشرف | انضم {sum(a['joined'] for a in agg.values())} | "
              f"قُبل {sum(a['accepted'] for a in agg.values())} | "
              f"صُرف ${sum(a['earned'] for a in agg.values()):.2f}")
    await query.edit_message_text(_clip("\n\n".join(parts) + totals), parse_mode=ParseMode.HTML,
                                  reply_markup=kb_vertical([("🔄 تحديث", "invsup_insp2"), ("🔙 الفحص", "invsup_insp")]))


async def invsup_inspect_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    db = _invsup_load()
    buttons = [(f"👤 {sid}", f"invsup_p:{sid}") for sid in sorted(db["supervisors"], key=int)]
    buttons.append(("🔙 الفحص", "invsup_insp"))
    await query.edit_message_text("3️⃣ <b>فحص شخصي</b>\n\nاختر المشرف:" if len(buttons) > 1 else "📭 لا يوجد مشرفون.",
                                  parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


_STATUS_ICON = {"accepted": "✅ مقبول", "pending": "⏳ قيد المراجعة", "rejected": "❌ مرفوض", "none": "💤 لم يبع"}


async def invsup_inspect_person(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    sid = query.data.split(":", 1)[1]
    cfg = get_invsup_config()
    db = _invsup_load()
    if sid not in db["supervisors"]:
        await query.answer("المشرف غير موجود.", show_alert=True)
        return
    today, window, rows, dirty = _inspect_data(db, cfg)
    if dirty:
        _invsup_save(db)
    per_day = rows[sid]
    info = db["supervisors"][sid]
    week = _week_days(db, sid, today)
    day_lines = []
    for d in reversed(window[-14:]):
        s = per_day[d]
        if not s["joined"] and not _paid(db, int(sid), d):
            continue
        mark = "💰" if _paid(db, int(sid), d) else ("🔸" if d == today else ("⏳" if s["sold"] >= cfg["min_invites"] else "❌"))
        late = f" | متأخر {s['late']}" if s["late"] else ""
        day_lines.append(f"{mark} {d}: انضم {s['joined']} | باع {s['sold']} | مقبول {s['accepted']} | "
                         f"مرفوض {s['rejected']}{late}")
    gifts = db["weekly"].get(sid, {})
    gift_lines = [f"• {k}: {({'paid': '✅ منحت', 'declined': '❌ رُفضت', 'awaiting': '⏳ بانتظارك'}).get(v.get('status'), '?')} "
                  f"(${float(v.get('amount', 0)):.2f})" for k, v in sorted(gifts.items(), reverse=True)[:5]]
    mine = sorted(((u, i) for u, i in db["invitees"].items() if i.get("sup") == int(sid)),
                  key=lambda x: x[1].get("joined_at", ""), reverse=True)[:25]
    inv_lines = []
    for u, i in mine:
        status, _ = _invitee_status(int(u))
        late = ""
        sa = parse_iso_datetime(i.get("sold_at"))
        if sa and _iraq_day(sa) != i.get("day"):
            late = " (باع بعد يوم الانضمام — لا يُحتسب)"
        inv_lines.append(f"• <code>{u}</code> {i.get('day')} — {_STATUS_ICON[status]}{late}")
    all_paid = db["payouts"].get(sid, {})
    text = (
        f"3️⃣ <b>فحص شخصي — <code>{sid}</code></b>\n"
        f"🗓 عُيّن: {str(info.get('added_at', ''))[:10]}\n"
        f"🏦 مجموع الأرباح اليومية: <b>${sum(float(p.get('amount', 0)) for p in all_paid.values()):.2f}</b> "
        f"({len(all_paid)} يوم)\n"
        f"📆 أسبوعه الحالي {_week_label(week)}:\n{_strip(db, int(sid), week, per_day, cfg, today)}  "
        f"({sum(1 for d in week if _paid(db, int(sid), d))}/7)\n\n"
        f"<b>الأيام (آخر 14):</b>\n" + ("\n".join(day_lines) or "—") + "\n\n"
        f"<b>الهدايا الأسبوعية:</b>\n" + ("\n".join(gift_lines) or "—") + "\n\n"
        f"<b>آخر المدعوين ({len(mine)}):</b>\n" + ("\n".join(inv_lines) or "—"))
    await query.edit_message_text(_clip(text), parse_mode=ParseMode.HTML,
                                  reply_markup=kb_vertical([("🔄 تحديث", f"invsup_p:{sid}"), ("🔙 اختيار مشرف", "invsup_insp3")]))


async def invsup_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = update.callback_query.data
    if data == "invsup_panel":
        await invsup_panel(update, context)
    elif data == "invsup_menu":
        await invsup_menu(update, context)
    elif data in INVSUP_MODES:
        if not _owner_only_guard(update):
            await update.callback_query.answer("🚫 مالك فقط.", show_alert=True)
            return
        await invsup_prompt(update, context, data)
    elif data == "invsup_insp":
        await invsup_inspect_menu(update, context)
    elif data in ("invsup_insp1", "invsup_insp2", "invsup_insp3") or data.startswith("invsup_p:") \
            or data.startswith("invsup_wk:"):
        if not _owner_only_guard(update):
            await update.callback_query.answer("🚫 مالك فقط.", show_alert=True)
            return
        if data == "invsup_insp1":
            await invsup_inspect_general(update, context)
        elif data == "invsup_insp2":
            await invsup_inspect_detailed(update, context)
        elif data == "invsup_insp3":
            await invsup_inspect_pick(update, context)
        elif data.startswith("invsup_p:"):
            await invsup_inspect_person(update, context)
        else:
            await invsup_weekly_decision(update, context)
    elif data == "invsup_rm_menu":
        await invsup_rm_menu(update, context)
    elif data.startswith("invsup_rm:"):
        await invsup_rm_execute(update, context)
    elif data == "invsup_toggle":
        await invsup_toggle(update, context)


__all__ = [name for name in globals() if not name.startswith("__")]
