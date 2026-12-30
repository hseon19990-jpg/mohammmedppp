"""مشرفو الدعوة (رابط المشرفين).

المالك يعيّن مشرفي دعوة، ويمكن للعضو أن يتطوّع ليصبح مشرفاً من زر «الترقي لمشرف دعوات».
لكل مشرف رابط خاص؛ كل عضو جديد يدخل عبره:
  • لا يحتاج لتفعيل البوت الأول، يكفيه الانضمام للقنوات الإجبارية.
  • يُسجَّل منضماً تحت هذا المشرف.

الهدايا: يحدد المالك لكل مشرف وضعاً: متوقف / يدوي. لا تسليم تلقائياً.
  • هدية الهدف (افتراضياً 15 بائعاً مقبولاً = 3$): تُحتسب بنظام 24 ساعة متحرك يبدأ من لحظة قبول
    أول عضو (وليس من منتصف الليل)، ويصل المالك إشعار ليسلّمها بيده.
  • الهدية الأسبوعية: نافذة 7×24 ساعة متحركة تبدأ من أول بيع مقبول، بهدف مبيعات يحدده المالك.

فحص المشرف (للمالك) يعرض لكل فترة (اليوم / أسبوع / شهر / شهرين / 6 أشهر):
  • عدد المنضمين في الفترة، وعدد من باعوا منهم (مقبول / قيد المراجعة / مرفوض).

  • قائمة المنضمين مرتّبة البائعون أولاً.
"""

from telegram_bot.core import *

INVITE_SUP_DB = DATA_DIR / "invite_supervisors.json"
INVSUP_PAYLOAD_PREFIX = "SUP_"
INVSUP_MODES = {"invsup_add", "invsup_ptext", "invsup_gset", "invsup_pset"}
PROMO_TEXT_MAX = 1500
FILTER_PAGE_SIZE = 25

# مفتاح الفترة ← (الاسم، عدد الأيام). تُحتسب بنظام 24 ساعة متحرك من لحظة الفحص
# (آخر N×24 ساعة) وليس بالأيام التقويمية.
PERIODS = {
    "d1": ("آخر 24 ساعة", 1),
    "w1": ("آخر أسبوع", 7),
    "m1": ("آخر شهر", 30),
    "m2": ("آخر شهرين", 60),
    "m3": ("آخر 3 أشهر", 90),
    "m6": ("آخر 6 أشهر", 180),
}

GIFT_MODES = ("off", "manual")
GIFT_MODE_LABEL = {"off": "⏸ متوقف", "manual": "✋ يدوي"}
GIFT_DEFAULTS = {"gift_target": 15, "gift_amount": 3.0, "weekly_target": 700, "weekly_amount": 0.0}
GIFT_JOB_SECONDS = 300
GIFT_PAGE_SIZE = 12

DEFAULT_PROMO_TEXT = (
    "🔝 التطوع لأدمن الدعوات\n\n"
    "كأدمن دعوات تحصل على رابط خاص بك، وكل عضو جديد ينضم عبر رابطك يُسجَّل تحت اسمك، "
    "وتتابع من البوت عدد المنضمين والبائعين والمقبولين والمرفوضين.\n\n"
    "اختر نوع التطوع: شهري أو يومي، لتعرف المطلوب منك وما ستحصل عليه."
)

# كل أرقام التطوع قابلة للتعديل من المالك (قائمة مشرفو الدعوة ← أرقام التطوع).
# المفتاح ← (الوصف، النوع، القيمة الافتراضية)
PLAN_SETTINGS = {
    "month_hours": ("⏱ ساعات الشهر", int, 720),
    "m1_usd": ("💵 الشهر 1 ($)", float, 140),
    "m2_usd": ("💵 الشهر 2 ($)", float, 180),
    "m3_usd": ("💵 الشهر 3 ($)", float, 218),
    "m1_iqd": ("🇮🇶 الشهر 1 (دينار)", int, 240_000),
    "m2_iqd": ("🇮🇶 الشهر 2 (دينار)", int, 305_000),
    "m3_iqd": ("🇮🇶 الشهر 3 (دينار)", int, 370_000),
    "per_member_usd": ("👤 مبلغ كل عضو إن قلّ العدد ($)", float, 0.10),
    "w1_usd": ("🎁 هدية أسبوعية م1 ($)", float, 13),
    "w2_usd": ("🎁 هدية أسبوعية م2 ($)", float, 15),
    "w3_usd": ("🎁 هدية أسبوعية م3 ($)", float, 17),
}
MONTH_ROWS = (("الشهر الأول", 1), ("الشهر الثاني", 2), ("الشهر الثالث", 3))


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


# ==================== إشعارات المشرف (دخول شخص / أول بيع) ====================
INVSUP_JOIN_MSG = "🎉 مبارك! لقد دخل شخص جديد عبر رابطك."
INVSUP_SALE_MSG = "💰 مبارك! لقد قام أحد الأشخاص الذين دعوتهم ببيع إيميل، وستحصل على نقاطك."


async def _invsup_notify(context: ContextTypes.DEFAULT_TYPE, user_id: int, sale: bool) -> None:
    """يرسل للمشرف إشعار دخول المدعو (مرة واحدة)، ثم إشعار أول بيع له (مرة واحدة).
    إشعار البيع لا يصل قبل إشعار الدخول؛ وإن لم يكن الدخول قد أُشعر به يُرسل أولاً."""
    try:
        if not get_invsup_config()["enabled"]:
            return
        db = _invsup_load()
        info = db["invitees"].get(str(user_id))
        if not isinstance(info, dict):
            return
        sid = info.get("sup")
        if str(sid) not in db["supervisors"]:
            return
        changed = False
        if not info.get("join_notified"):
            info["join_notified"] = True
            changed = True
            await _safe_send(context, int(sid), INVSUP_JOIN_MSG)
        if sale and not info.get("sale_notified"):
            info["sale_notified"] = True
            changed = True
            await _safe_send(context, int(sid), INVSUP_SALE_MSG)
        if changed:
            _invsup_save(db)
    except Exception:
        logger.exception("invsup notify failed for %s", user_id)


async def invsup_notify_join(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> None:
    """يُستدعى بعد /start: إن كان المستخدم مدعواً عبر رابط مشرف ولم يُشعَر المشرف بعد."""
    await _invsup_notify(context, user_id, sale=False)


async def invsup_notify_first_sale(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> None:
    """يُستدعى بعد كل عملية بيع؛ يُرسل الإشعار لأول بيع فقط."""
    await _invsup_notify(context, user_id, sale=True)


# ==================== الإحصاءات (نظام 24 ساعة متحرك) ====================
def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _fmt_iraq(moment: datetime) -> str:
    return (moment + timedelta(hours=IRAQ_TZ_OFFSET_HOURS)).strftime("%Y-%m-%d %H:%M")


def _invitee_joined_at(info: dict) -> Optional[datetime]:
    moment = parse_iso_datetime(info.get("joined_at"))
    if moment:
        return moment
    try:  # سجلات قديمة فيها اليوم فقط
        return (datetime.strptime(str(info.get("day") or ""), "%Y-%m-%d").replace(tzinfo=timezone.utc)
                - timedelta(hours=IRAQ_TZ_OFFSET_HOURS))
    except ValueError:
        return None


def _record_time(rec: dict) -> Optional[datetime]:
    return parse_iso_datetime(rec.get("timestamp") or rec.get("approval_time")
                              or rec.get("rejected_at") or rec.get("completed_at"))


def _invitee_entries(ud: dict) -> Tuple[Dict[str, dict], str]:
    """حسابات العضو: كل إيميل مرة واحدة بحالته ووقته. يعيد (entries, label)."""
    entries: Dict[str, dict] = {}
    label = ""

    def put(rec: dict, n: int, status: str) -> None:
        key = normalize_email(rec.get("email", "")) or f"_rec{n}"
        decided = parse_iso_datetime(rec.get("approval_time") if status == "accepted"
                                     else rec.get("rejected_at") if status == "rejected" else None)
        entries[key] = {"status": status, "at": _record_time(rec), "decided_at": decided or _record_time(rec)}

    for n, rec in enumerate(ud.get("rejected_requests") or []):
        if isinstance(rec, dict):
            put(rec, n, "rejected")
    for n, rec in enumerate(ud.get("pending_requests") or []):
        if isinstance(rec, dict):
            put(rec, 1000 + n, "pending")
    for n, rec in enumerate(ud.get("approved_accounts") or []):
        if isinstance(rec, dict):
            put(rec, 2000 + n, "accepted")
    for n, rec in enumerate(ud.get("rejected_requests") or []):
        if isinstance(rec, dict) and rec.get("rejected_from_approved"):
            put(rec, n, "rejected")
    for group in ("pending_requests", "approved_accounts", "rejected_requests"):
        for rec in ud.get(group) or []:
            uname = str(rec.get("user_username") or "") if isinstance(rec, dict) else ""
            if uname and uname != "لا يوجد":
                label = "@" + uname.lstrip("@")
                break
        if label:
            break
    return entries, label


def _first_sale(entries: Dict[str, dict], statuses=("accepted", "pending", "rejected")) -> Tuple[bool, Optional[datetime]]:
    """هل باع العضو، ومتى كان أول بيع له. العضو يُحسب مرة واحدة مهما باع."""
    sales = [e for e in entries.values() if e["status"] in statuses]
    times = [e["at"] for e in sales if e["at"] is not None]
    return bool(sales), min(times) if times else None


_STATUSES = ("accepted", "pending", "rejected")
_STATUS_LABEL = {"accepted": "✅ مقبول", "pending": "⏳ قيد الانتظار", "rejected": "❌ مرفوض"}


def _member_status(entries: Dict[str, dict]) -> Tuple[str, Optional[datetime]]:
    """حالة العضو الواحد: مقبول إن قُبل له أي حساب، وإلا منتظر، وإلا مرفوض؛ مع وقت أول قرار بها."""
    for status in _STATUSES:
        times = [e["decided_at"] for e in entries.values() if e["status"] == status]
        if times:
            return status, min((t for t in times if t is not None), default=None)
    return "", None


def _sales_report(db: dict, sid: int, since: Optional[datetime] = None, until: Optional[datetime] = None) -> dict:
    """joined = من انضم داخل النافذة، sold = من كان أول بيع له داخلها (عضو واحد = بيع واحد).
    accepted / pending / rejected = أعضاء وقع قبولهم أو انتظارهم أو رفضهم داخلها.
    بدون since/until: الكلي منذ البداية."""
    def inside(moment: Optional[datetime]) -> bool:
        if since is None and until is None:
            return True
        return bool(moment and (since is None or moment >= since) and (until is None or moment < until))

    rows = []
    counts = dict.fromkeys(("joined", "sold") + _STATUSES, 0)
    for uid, info in db["invitees"].items():
        if str(info.get("sup")) != str(sid):
            continue
        try:
            entries, label = _invitee_entries(get_user(int(uid)))
        except Exception:
            logger.exception("invsup: unreadable data for invitee %s", uid)
            entries, label = {}, ""
        has_sale, first_at = _first_sale(entries)
        status, decided_at = _member_status(entries)
        joined_in = inside(_invitee_joined_at(info))
        sold_in = has_sale and inside(first_at)
        status_in = bool(status) and inside(decided_at)
        counts["joined"] += joined_in
        counts["sold"] += sold_in
        if status_in:
            counts[status] += 1
        if joined_in or sold_in or status_in:
            rows.append((int(uid), {"label": label, "sold": int(has_sale), "status": status}))
    order = {"accepted": 0, "pending": 1, "rejected": 2, "": 3}
    rows.sort(key=lambda r: (order[r[1]["status"]], r[0]))
    return {**counts, "rows": rows}


def _breakdown(rep: dict) -> str:
    return (f"✅ مقبول {rep['accepted']} | انضم {rep['joined']} | باع {rep['sold']} | "
            f"منتظر {rep['pending']} | مرفوض {rep['rejected']}")


_PLAN_LABELS = {"monthly": "📅 شهري", "daily": "☀️ يومي"}


def _plan_label(info: dict) -> str:
    return _PLAN_LABELS.get(info.get("plan"), "غير محدد")


def _counts_block(rep: dict) -> str:
    return (f"✅ <b>البائعون المقبولون: {rep['accepted']}</b>\n"
            f"👥 انضموا: <b>{rep['joined']}</b>\n"
            f"💰 باعوا: <b>{rep['sold']}</b>\n"
            f"⏳ المنتظر: <b>{rep['pending']}</b>\n"
            f"❌ المرفوض: <b>{rep['rejected']}</b>")


def _period_report(db: dict, sid: int, key: str) -> dict:
    """نافذة متحركة: آخر N×24 ساعة من الآن."""
    since = _utcnow() - timedelta(hours=24 * PERIODS[key][1])
    return {"start": _fmt_iraq(since), **_sales_report(db, sid, since)}


# ==================== الهدايا (يسلّمها المالك) ====================
def get_plan_settings() -> dict:
    raw = load_config().get("invite_sup")
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key, (_label, typ, default) in PLAN_SETTINGS.items():
        try:
            value = typ(raw.get(key, default))
        except (TypeError, ValueError):
            value = default
        out[key] = value if value > 0 else default
    return out


def _num(value) -> str:
    return f"{value:g}"


def _month_required(level: int, ps: dict) -> int:
    """العدد المطلوب خلال الشهر = أعضاء المستوى اليومي × (ساعات الشهر ÷ 24)."""
    from telegram_bot.admin_levels import get_level_settings
    return int(round(get_level_settings(level)["members"] * ps["month_hours"] / 24))


def get_gift_settings() -> dict:
    raw = load_config().get("invite_sup")
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key, default in GIFT_DEFAULTS.items():
        try:
            value = type(default)(raw.get(key, default))
        except (TypeError, ValueError):
            value = default
        out[key] = value if value >= 0 else default
    return out


def _gift_mode(info: dict) -> str:
    g = info.get("gift")
    mode = g.get("mode") if isinstance(g, dict) else "off"
    if mode == "auto":   # إعداد قديم: صار التسليم بيد المالك
        return "manual"
    return mode if mode in GIFT_MODES else "off"


def _accepted_times(users: dict, invs: list, since: datetime) -> list:
    """وقت قبول كل بائع مقبول من منضمي المشرف منذ since (العضو مرة واحدة)."""
    times = []
    for uid, _inv in invs:
        ud = users.get(uid)
        if isinstance(ud, dict):
            status, at = _member_status(_invitee_entries(ud)[0])
            if status == "accepted" and at and at >= since:
                times.append(at)
    return sorted(times)


def _advance_window(g: dict, pfx: str, hours: int, since: datetime, now: datetime,
                    anchors: List[datetime], target: int) -> List[tuple]:
    """نافذة متحركة طولها hours ساعة تبدأ من أول مرجع (anchor) بعد نهاية النافذة السابقة.
    تعيد [(بداية, نهاية, عدد)] لكل نافذة بلغت الهدف (مرة واحدة لكل نافذة)."""
    reached = []
    for _ in range(2000):
        start = parse_iso_datetime(g.get(pfx + "_start"))
        if start is None:
            floor = parse_iso_datetime(g.get(pfx + "_end")) or since
            start = next((a for a in anchors if a >= floor), None)
            if start is None:
                break
            g[pfx + "_start"] = start.isoformat()
            g[pfx + "_paid"] = False
        end = start + timedelta(hours=hours)
        count = sum(1 for a in anchors if start <= a < end)
        if count >= target and not g.get(pfx + "_paid"):
            g[pfx + "_paid"] = True
            reached.append((start, end, count))
        if now >= end:
            g[pfx + "_end"] = end.isoformat()
            g[pfx + "_start"] = None
            g[pfx + "_paid"] = False
            continue
        break
    return reached


async def invsup_gift_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """يفحص المشرفين الذين لهم هدايا وينبّه المالك عند اكتمال الهدف."""
    if not get_invsup_config()["enabled"]:
        return
    gs = get_gift_settings()
    daily_on = gs["gift_amount"] > 0 and gs["gift_target"] > 0
    weekly_on = gs["weekly_amount"] > 0 and gs["weekly_target"] > 0
    if not (daily_on or weekly_on):
        return
    db = _invsup_load()
    active = {sid: info for sid, info in db["supervisors"].items() if _gift_mode(info) != "off"}
    if not active:
        return
    users = load_json_readonly(USERS_DB)
    now = _utcnow()
    by_sup: Dict[str, list] = {}
    for uid, inv in db["invitees"].items():
        by_sup.setdefault(str(inv.get("sup")), []).append((uid, inv))
    events = []   # (sid, kind, amount, mode, count, start)
    for sid, info in active.items():
        g = info["gift"]
        before = dict(g)
        mode = _gift_mode(info)
        since = parse_iso_datetime(g.get("since")) or now
        invs = by_sup.get(sid, [])
        if daily_on:
            accepted = _accepted_times(users, invs, since)
            for start, _end, count in _advance_window(g, "d", 24, since, now, accepted, gs["gift_target"]):
                events.append((sid, "daily", gs["gift_amount"], mode, count, start))
        if weekly_on:
            sales = []
            for uid, _inv in invs:
                ud = users.get(uid)
                if isinstance(ud, dict):
                    _sold, first_at = _first_sale(_invitee_entries(ud)[0], ("accepted",))
                    if first_at and first_at >= since:
                        sales.append(first_at)
            sales.sort()
            for start, _end, count in _advance_window(g, "w", 24 * 7, since, now, sales, gs["weekly_target"]):
                events.append((sid, "weekly", gs["weekly_amount"], mode, count, start))
        if g != before:
            info["gift"] = g
    if not events:
        _invsup_save(db)
        return
    log = db.setdefault("gift_log", [])
    for sid, kind, amount, mode, count, start in events:
        log.append({"sup": int(sid), "kind": kind, "amount": amount, "mode": mode, "count": count,
                    "window_start": start.isoformat(), "at": now.isoformat(), "delivered": False})
    db["gift_log"] = log[-500:]
    _invsup_save(db)   # نحفظ الحالة قبل الصرف حتى لا يتكرر أبداً
    for sid, kind, amount, mode, count, start in events:
        name = "هدية الهدف اليومي (24 ساعة)" if kind == "daily" else "الهدية الأسبوعية (7 أيام)"
        what = f"البائعون المقبولون: {count}"
        await _safe_send(context, OWNER_ID,
                         f"🔔 <b>مشرف أكمل الهدف — سلّم الهدية يدوياً</b>\n\n👤 <code>{sid}</code>\n{name}\n"
                         f"📊 {what} (النافذة بدأت {_fmt_iraq(start)})\n💰 المبلغ: <b>${amount:.2f}</b>")
        await _safe_send(context, int(sid),
                         f"🎉 <b>أكملت الهدف!</b>\n\n{name}\n📊 {what}\n"
                         "⏳ سيسلّمك المالك هديتك قريباً.")


# ==================== لوحة المشرف ====================
async def invsup_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """إن تعذر عرض اللوحة يصل المشرف ردّ، ويصل المالك سبب الخطأ."""
    try:
        await _show_invsup_panel(update, context)
    except Exception as exc:
        if "not modified" in str(exc).lower():   # ضغط «تحديث» ولم يتغير شيء
            return
        logger.exception("invsup panel failed")
        uid = update.callback_query.from_user.id
        await _safe_send(context, uid, "⚠️ تعذر فتح رابط المشرفين الآن. وصل الخطأ إلى المالك.")
        await _safe_send(context, OWNER_ID, (
            f"⚠️ <b>خطأ في رابط المشرفين</b>\n👤 <code>{uid}</code>\n"
            f"<code>{html.escape(f'{type(exc).__name__}: {exc}'[:500])}</code>"))


async def _show_invsup_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
    total = await asyncio.to_thread(_sales_report, db, uid)
    text = (
        "🔗 <b>رابط المشرفين</b>\n\n"
        "شارك هذا الرابط مع الأشخاص الجدد:\n"
        f"<code>{link}</code>\n\n"
        "ℹ️ من يدخل عبر رابطك لا يحتاج لتفعيل البوت الأول، يكفيه الانضمام للقنوات الإجبارية.\n\n"
        f"📋 نوع اشتراكك: <b>{_plan_label(info)}</b>\n\n"
        f"📅 <b>اليوم (آخر 24 ساعة)</b>\n{_counts_block(today)}\n\n"
        f"🗓 <b>الكلي</b>\n{_counts_block(total)}"
    )
    month = info.get("month") if info.get("plan") == "monthly" else None
    if info.get("plan") == "monthly":
        start = parse_iso_datetime((month or {}).get("start"))
        if start:
            end = start + timedelta(hours=get_plan_settings()["month_hours"])
            rep = await asyncio.to_thread(_sales_report, db, uid, start, end)
            text += (f"\n\n📆 <b>شهرك رقم {int(month.get('idx', 1))}</b> (ينتهي {_fmt_iraq(end)})\n"
                     f"{_counts_block(rep)}")
        else:
            text += "\n\n📆 يبدأ شهرك من أول عضو ينضم عبر رابطك."
    text += _gift_progress_text(str(uid), info, db)
    if not cfg["enabled"]:
        text += "\n\n⏸ النظام متوقف مؤقتاً من المالك."
    await query.edit_message_text(
        text, parse_mode=ParseMode.HTML, disable_web_page_preview=True,
        reply_markup=kb_vertical([("🔄 تحديث", "invsup_panel"), ("🔙 القائمة الرئيسية", "main_menu")]))


def _gift_progress_text(sid: str, info: dict, db: dict) -> str:
    """تقدم المشرف نحو هدية الهدف في النافذة الحالية (24 ساعة)."""
    if _gift_mode(info) == "off":
        return ""
    gs = get_gift_settings()
    g = info.get("gift") or {}
    start = parse_iso_datetime(g.get("d_start"))
    now = _utcnow()
    if gs["gift_amount"] <= 0:
        return ""
    if not start or now >= start + timedelta(hours=24):
        return (f"\n\n🎁 <b>هدية الهدف</b>: اجلب <b>{gs['gift_target']}</b> بائعين مقبولين خلال 24 ساعة "
                f"لتحصل على <b>${gs['gift_amount']:.2f}</b>.\n⏱ تبدأ المدة من قبول أول بائع من منضميك.")
    invs = [(u, inv) for u, inv in db["invitees"].items() if str(inv.get("sup")) == sid]
    accepted = _accepted_times(load_json_readonly(USERS_DB), invs, start)
    count = sum(1 for m in accepted if m < start + timedelta(hours=24))
    left = start + timedelta(hours=24) - now
    hours, rem = divmod(int(left.total_seconds()), 3600)
    mark = "✅" if g.get("d_paid") or count >= gs["gift_target"] else "⏳"
    return (f"\n\n🎁 <b>هدية الهدف</b>: {count}/{gs['gift_target']} {mark} — "
            f"${gs['gift_amount']:.2f}\n⏱ المتبقي من الـ24 ساعة: {hours}س {rem // 60}د")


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
        reply_markup=kb_vertical([("📅 تطوع شهري", "invsup_monthly"),
                                  ("☀️ تطوع يومي", "invsup_daily"),
                                  ("🔙 القائمة الرئيسية", "main_menu")]))


async def invsup_plan_monthly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """التطوع الشهري: العدد المطلوب خلال الشهر = أعضاء المستوى × أيام الشهر، والمبلغ الشهري."""
    ps = get_plan_settings()
    lines = []
    for month, level in MONTH_ROWS:
        lines.append(f"🗓 <b>{month}</b>: ما لا يقل عن <b>{_month_required(level, ps)}</b> بائع مقبول ← "
                     f"<b>${_num(ps[f'm{level}_usd'])}</b> أو ما يقارب <b>{ps[f'm{level}_iqd']:,}</b> دينار عراقي")
    text = ("📅 <b>التطوع الشهري</b>\n\n"
            "يجب أن يصل عدد البائعين المقبولين من أعضائك خلال الشهر إلى العدد المطلوب، "
            "لتحصل على المبلغ التالي:\n\n" + "\n\n".join(lines)
            + f"\n\n⚠️ إذا كان العدد أقل من المطلوب خلال الشهر، تحصل على "
              f"<b>${ps['per_member_usd']:.2f}</b> عن كل بائع مقبول."
            "\n\n📌 <i>سعر الدينار العراقي تقريبي ويتغير مع تغير سعر الصرف.</i>")
    await update.callback_query.edit_message_text(
        text, parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([("🙋 تطوع لأكون مشرفاً", "invsup_vol:monthly"), ("🔙 رجوع", "invsup_promo")]))


async def invsup_plan_daily(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """التطوع اليومي: المستويات الثلاثة بعدد الأعضاء والمبلغ + الهدية الأسبوعية."""
    from telegram_bot.admin_levels import LEVELS, get_level_settings
    ps = get_plan_settings()
    blocks = []
    for level, meta in LEVELS.items():
        cfg = get_level_settings(level)
        money = f"${cfg['salary']:.2f}" if cfg["salary"] > 0 else "يُحدد لاحقاً"
        blocks.append(f"<b>{meta['emblem']} {meta['name']}</b>\n"
                      f"✅ البائعون المقبولون: <b>{cfg['members']}</b> يومياً\n"
                      f"💰 المبلغ المحصل عليه: <b>{money}</b>\n"
                      f"🎁 الهدية الأسبوعية: <b>${_num(ps[f'w{level}_usd'])}</b>")
    text = ("☀️ <b>التطوع اليومي</b>\n\n"
            "يجب عليك جلب أعضاء ينضمون للبوت ويفعّلونه عبر رابطك ويقومون ببيع إيميل، "
            "وسوف تحصل على التالي، وسوف تحصل أيضاً على هدية أسبوعية:\n\n" + "\n\n".join(blocks))
    await update.callback_query.edit_message_text(
        text, parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([("🙋 تطوع لأكون مشرفاً", "invsup_vol:daily"), ("🔙 رجوع", "invsup_promo")]))


# ---------- شهر المتطوع الشهري: كل 720 ساعة من أول عضو يجلبه ----------
async def invsup_monthly_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """يرسل للمالك تقريراً عند انقضاء كل شهر (ساعات الشهر) للمتطوعين بالنظام الشهري.
    يبدأ الشهر الأول لحظة جلب أول عضو، وكل شهر بعده يبدأ فور انتهاء السابق."""
    if not get_invsup_config()["enabled"]:
        return
    ps = get_plan_settings()
    hours = timedelta(hours=ps["month_hours"])
    db = _invsup_load()
    now = _utcnow()
    events = []
    changed = False
    for sid, info in db["supervisors"].items():
        if info.get("plan") != "monthly":
            continue
        m = info.get("month")
        if not isinstance(m, dict):
            m = info["month"] = {"idx": 1}
        start = parse_iso_datetime(m.get("start"))
        if start is None:
            floor = parse_iso_datetime(info.get("added_at")) or now
            joins = sorted(x for x in (_invitee_joined_at(inv) for inv in db["invitees"].values()
                                       if str(inv.get("sup")) == sid) if x and x >= floor)
            if not joins:
                continue
            start = joins[0]
            m["start"] = start.isoformat()
            changed = True
        while now >= start + hours:
            end = start + hours
            events.append((sid, int(m.get("idx", 1)), start, end, _sales_report(db, int(sid), start, end)))
            m["idx"] = int(m.get("idx", 1)) + 1
            start = end
            m["start"] = start.isoformat()
            changed = True
    if changed:
        _invsup_save(db)   # نحفظ قبل الإرسال حتى لا يتكرر الإشعار
    for sid, idx, start, end, st in events:
        level = min(max(idx, 1), 3)
        need = _month_required(level, ps)
        usd_full, iqd_full = ps[f"m{level}_usd"], ps[f"m{level}_iqd"]
        if st["accepted"] >= need:
            usd, state = usd_full, "✅ أكمل العدد المطلوب (المبلغ الكامل)"
        else:
            usd, state = round(st["accepted"] * ps["per_member_usd"], 2), "⚠️ أقل من المطلوب (مبلغ كل بائع مقبول)"
        iqd = int(round(usd * iqd_full / usd_full)) if usd_full else 0
        await _safe_send(context, OWNER_ID, (
            f"📅 <b>متطوع شهري أنهى شهره</b>\n\n"
            f"👤 المشرف: <code>{sid}</code>\n"
            f"🗓 الشهر رقم <b>{idx}</b> ({_fmt_iraq(start)} ← {_fmt_iraq(end)})\n\n"
            f"✅ <b>البائعون المقبولون: {st['accepted']}</b> من <b>{need}</b> مطلوب\n"
            f"📊 خلال الشهر: {_breakdown(st)}\n\n"
            f"{state}\n"
            f"💰 الأرباح المقدرة: <b>${_num(usd)}</b> ≈ <b>{iqd:,}</b> دينار عراقي\n"
            f"ℹ️ سلّم المبلغ يدوياً. الدينار تقريبي بحسب سعر الصرف."))


# ---------- أرقام التطوع (المالك) ----------
async def invsup_plan_values(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if context.user_data.get("mode") in INVSUP_MODES:
        context.user_data.pop("mode", None)
    ps = get_plan_settings()
    rows = []
    for month, level in MONTH_ROWS:
        rows.append(f"{month}: يلزم <b>{_month_required(level, ps)}</b> عضو")
    text = ("📋 <b>أرقام التطوع</b>\n\nاضغط على أي رقم لتغييره. تظهر الأرقام للأعضاء في شاشتي "
            "التطوع الشهري واليومي.\n\n"
            f"ℹ️ العدد المطلوب شهرياً = أعضاء المستوى اليومي × (ساعات الشهر ÷ 24):\n" + "\n".join(rows)
            + "\n\nأعضاء المستويات ومبالغها اليومية تُعدَّل من «مستويات الأدمن».")
    buttons = [(f"{label}: {ps[key]:,}" if typ is int else f"{label}: {ps[key]:g}", f"invsup_ps:{key}")
               for key, (label, typ, _d) in PLAN_SETTINGS.items()]
    buttons.append([("🏅 أعضاء ومبالغ المستويات", "alvl_menu")])
    buttons.append([("🔙 مشرفو الدعوة", "invsup_menu")])
    await query.edit_message_text(_clip(text), parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


async def invsup_plan_value_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    key = query.data.split(":", 1)[1]
    if key not in PLAN_SETTINGS:
        return
    label, typ, _d = PLAN_SETTINGS[key]
    context.user_data["mode"] = "invsup_pset"
    context.user_data["invsup_pkey"] = key
    await query.edit_message_text(
        f"{label}\n\n📌 الحالي: {get_plan_settings()[key]:g}\n\nأرسل الرقم الجديد:",
        reply_markup=kb_single("🔙 إلغاء", "invsup_pl"))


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
    plan = query.data.split(":", 1)[1] if ":" in query.data else ""
    plan = plan if plan in ("monthly", "daily") else ""
    db = _invsup_load()
    first_time = str(uid) not in db["supervisors"]
    if first_time:
        db["supervisors"][str(uid)] = _new_supervisor_record(db, "volunteer")
        if plan:
            db["supervisors"][str(uid)]["plan"] = plan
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
                         f"🙋 <b>عضو تطوّع ليصبح مشرف دعوات</b>\n\n👤 {html.escape(str(who))} — <code>{uid}</code>"
                         + {"monthly": "\n📅 النوع: تطوع شهري", "daily": "\n☀️ النوع: تطوع يومي"}.get(plan, ""))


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
        total = _sales_report(db, int(sid))
        lines.append(f"• <code>{sid}</code> ({_plan_label(db['supervisors'][sid])})\n   اليوم: {_breakdown(rep)}\n   الكلي: {_breakdown(total)}")
    text = (
        "🎟 <b>مشرفو الدعوة</b>\n\n"
        f"الحالة: <b>{'مفعّل' if cfg['enabled'] else 'متوقف'}</b>\n"
        f"👥 عدد المشرفين: <b>{len(db['supervisors'])}</b>\n"
        f"📝 نص الترقي: <b>{'مخصّص' if cfg['promo_custom'] else 'افتراضي'}</b>\n\n"
        "<b>آخر 24 ساعة:</b>\n" + ("\n".join(lines) if lines else "<i>لا يوجد مشرفو دعوة بعد</i>"))
    buttons = [
        ("➕ إضافة مشرف دعوة", "invsup_add"),
        ("🗑 حذف مشرف دعوة", "invsup_rm_menu"),
        ("📝 نص الترقي", "invsup_ptext"),
        ("🔍 فحص المشرفين", "invsup_insp"),
        ("🎁 هدايا المشرفين", "invsup_gf:0"),
        ("📋 أرقام التطوع", "invsup_pl"),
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
    if mode == "invsup_pset":
        key = context.user_data.get("invsup_pkey")
        if key not in PLAN_SETTINGS:
            context.user_data.pop("mode", None)
            return
        typ = PLAN_SETTINGS[key][1]
        try:
            value = typ(text.replace("٫", ".").replace(",", ""))
            if value <= 0 or value > 100_000_000:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ أرسل رقماً صحيحاً أكبر من صفر.")
            return
        _set_invsup_config(**{key: round(value, 2) if typ is float else value})
        context.user_data.pop("mode", None)
        await update.message.reply_text("✅ تم الحفظ.", reply_markup=kb_single("🔙 أرقام التطوع", "invsup_pl"))
        return
    if mode == "invsup_gset":
        key = context.user_data.get("invsup_gkey")
        if key not in GIFT_SETTING_LABELS:
            context.user_data.pop("mode", None)
            return
        try:
            value = GIFT_SETTING_LABELS[key][1](text.replace("٫", "."))
            if value < 0 or value > 1_000_000 or (GIFT_SETTING_LABELS[key][1] is int and value < 1):
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ أرسل رقماً صحيحاً (الأهداف 1 فأكثر، والمبالغ 0 فأكثر).")
            return
        if isinstance(value, float):
            value = round(value, 2)
        _set_invsup_config(**{key: value})
        context.user_data.pop("mode", None)
        await update.message.reply_text("✅ تم الحفظ.", reply_markup=kb_single("🔙 هدايا المشرفين", "invsup_gf:0"))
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


# ==================== هدايا المشرفين (المالك) ====================
GIFT_SETTING_LABELS = {
    "gift_target": ("🎯 هدف 24 ساعة (بائعين مقبولين)", int, "عدد البائعين المقبولين المطلوب خلال 24 ساعة"),
    "gift_amount": ("💰 هدية الهدف ($)", float, "مبلغ هدية الهدف بالدولار"),
    "weekly_target": ("📆 هدف الأسبوع (بائعين)", int, "عدد البائعين المقبولين خلال 7 أيام"),
    "weekly_amount": ("🎁 هدية الأسبوع ($)", float, "مبلغ الهدية الأسبوعية بالدولار (0 = متوقفة)"),
}


def _fmt_setting(key: str, value) -> str:
    return f"${value:.2f}" if GIFT_SETTING_LABELS[key][1] is float else str(value)


async def invsup_gifts_screen(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0):
    query = update.callback_query
    if context.user_data.get("mode") in INVSUP_MODES:
        context.user_data.pop("mode", None)
    gs = get_gift_settings()
    db = _invsup_load()
    sids = sorted(db["supervisors"], key=int)
    pages = max(1, (len(sids) + GIFT_PAGE_SIZE - 1) // GIFT_PAGE_SIZE)
    page = min(max(0, page), pages - 1)
    text = (
        "🎁 <b>هدايا المشرفين</b>\n\n"
        f"🎯 هدية الهدف: <b>{gs['gift_target']}</b> بائع مقبول خلال 24 ساعة ← <b>${gs['gift_amount']:.2f}</b>\n"
        f"📆 الهدية الأسبوعية: <b>{gs['weekly_target']}</b> بائع جديد خلال 7 أيام ← "
        f"<b>${gs['weekly_amount']:.2f}</b>{' (متوقفة)' if gs['weekly_amount'] <= 0 else ''}\n\n"
        "⏱ العدّ بنظام 24 ساعة متحرك: تبدأ المدة من قبول أول بائع "
        "وتنتهي بعد 24 ساعة (أو 7×24)، ثم تبدأ مدة جديدة عند أول قبول بعدها.\n\n"
        "✋ <b>يدوي</b>: يصلك إشعار عند اكتمال المشرف للهدف وتسلّمه بيدك.\n"
        "اضغط على المشرف لتبديل وضعه: متوقف ← يدوي.")
    buttons = [(f"{label}: {_fmt_setting(key, gs[key])}", f"invsup_gs:{key}")
               for key, (label, _t, _h) in GIFT_SETTING_LABELS.items()]
    for sid in sids[page * GIFT_PAGE_SIZE:(page + 1) * GIFT_PAGE_SIZE]:
        buttons.append((f"{GIFT_MODE_LABEL[_gift_mode(db['supervisors'][sid])]} · {sid}",
                        f"invsup_gm:{sid}:{page}"))
    nav = []
    if page > 0:
        nav.append(("⬅️ السابق", f"invsup_gf:{page - 1}"))
    if page < pages - 1:
        nav.append(("التالي ➡️", f"invsup_gf:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([("📜 سجل الهدايا", "invsup_gl")])
    buttons.append([("🔙 مشرفو الدعوة", "invsup_menu")])
    await query.edit_message_text(_clip(text), parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


async def invsup_gift_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """invsup_gm:<sid>:<page> — تبديل وضع هدية المشرف."""
    query = update.callback_query
    _, sid, page = query.data.split(":")
    db = _invsup_load()
    info = db["supervisors"].get(sid)
    if info is None:
        await query.answer("المشرف غير موجود.", show_alert=True)
        return
    old = _gift_mode(info)
    new = GIFT_MODES[(GIFT_MODES.index(old) + 1) % len(GIFT_MODES)]
    g = info.get("gift") if isinstance(info.get("gift"), dict) else {}
    if old == "off":   # بداية جديدة: لا صرف بأثر رجعي لما قبل التفعيل
        g = {"since": _utcnow().isoformat()}
    g["mode"] = new
    info["gift"] = g
    _invsup_save(db)
    await query.answer(f"{sid}: {GIFT_MODE_LABEL[new]}")
    await invsup_gifts_screen(update, context, int(page) if page.isdigit() else 0)


async def invsup_gift_setting_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    key = query.data.split(":", 1)[1]
    if key not in GIFT_SETTING_LABELS:
        return
    label, _typ, hint = GIFT_SETTING_LABELS[key]
    context.user_data["mode"] = "invsup_gset"
    context.user_data["invsup_gkey"] = key
    await query.edit_message_text(
        f"{label}\n{hint}\n\n📌 الحالي: {_fmt_setting(key, get_gift_settings()[key])}\n\nأرسل الرقم الجديد:",
        reply_markup=kb_single("🔙 إلغاء", "invsup_gf:0"))


async def invsup_gift_log(update: Update, context: ContextTypes.DEFAULT_TYPE):
    log = _invsup_load().get("gift_log") or []
    lines = []
    for e in reversed(log[-15:]):
        kind = "يومية" if e.get("kind") == "daily" else "أسبوعية"
        mode = "🤖 تلقائي" if e.get("mode") == "auto" else "✋ يدوي"
        when = _fmt_iraq(parse_iso_datetime(e.get("at")) or _utcnow())
        lines.append(f"• <code>{e.get('sup')}</code> — {kind} ${float(e.get('amount', 0)):.2f} — {mode} — {when}")
    await update.callback_query.edit_message_text(
        "📜 <b>آخر الهدايا</b> (بتوقيت العراق)\n\n" + ("\n".join(lines) if lines else "<i>لا توجد هدايا بعد</i>"),
        parse_mode=ParseMode.HTML, reply_markup=kb_single("🔙 هدايا المشرفين", "invsup_gf:0"))


# ==================== فحص المشرفين (المالك) ====================
def _clip(text: str) -> str:
    return text if len(text) <= 3900 else text[:3850].rsplit("\n", 1)[0] + "\n…"


async def invsup_inspect_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _owner_only_guard(update):
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.edit_message_text(
        "🔍 <b>فحص مشرفي الدعوة</b>\n\n"
        "👤 <b>فحص مشرف</b>: اختر المشرف ثم الفترة، فترى عدد المنضمين وعدد من باعوا منهم، "
        "ثم تفلتر المنضمين البائعين أولاً.\n"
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
        f"📋 الاشتراك: <b>{_plan_label(info)}</b>\n"
        f"📅 الفترة: <b>{PERIODS[key][0]}</b> (من {rep['start']})\n\n"
        f"👥 المنضمون: <b>{rep['joined']}</b>\n"
        f"💰 الذين باعوا: <b>{rep['sold']}</b>\n"
        f"✅ المقبول: <b>{rep['accepted']}</b>\n"
        f"⏳ المنتظر: <b>{rep['pending']}</b>\n"
        f"❌ المرفوض: <b>{rep['rejected']}</b>\n\n"
        "ℹ️ الفترات آخر N×24 ساعة من لحظة الفحص. كل عضو يُحسب بيعاً مرة واحدة، بتاريخ أول بيع له."
    )
    await query.edit_message_text(
        text, parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([("👥 فلترة المنضمين", f"invsup_f:{sid}:{key}:0"),
                                  ("📆 فترة أخرى", f"invsup_p:{sid}"),
                                  ("🔄 تحديث", f"invsup_pp:{sid}:{key}"),
                                  ("🔙 اختيار مشرف", "invsup_insp3")]))


async def invsup_inspect_filter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """invsup_f:<sid>:<period>:<page> — المنضمون مرتبين البائعون أولاً."""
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
        lines.append(f"{n}. {who} — " + _STATUS_LABEL.get(c["status"], "لم يبع"))
    text = (f"👥 <b>منضمو <code>{sid}</code></b> — {PERIODS[key][0]}\n"
            f"{_breakdown(rep)}\nالمقبولون أولاً\n\n"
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
    ranked = sorted(reports, key=lambda s: (-reports[s]["accepted"], -reports[s]["sold"], int(s)))
    lines = [f"{n}. <code>{sid}</code> — {_breakdown(reports[sid])}"
             for n, sid in enumerate(ranked, 1)]
    text = (f"📊 <b>فحص عام</b> — {PERIODS[key][0]}\n\n" + ("\n".join(lines) if lines else "<i>لا يوجد مشرفون</i>")
            + "\n\n📈 الإجمالي: " + _breakdown(
                {k: sum(r[k] for r in reports.values()) for k in ("joined", "sold") + _STATUSES}))
    await query.edit_message_text(
        _clip(text), parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([("📆 فترة أخرى", "invsup_insp1"), ("🔙 الفحص", "invsup_insp")]))


# ==================== الموجّه ====================
_OWNER_ONLY_PREFIXES = ("invsup_insp1", "invsup_insp2", "invsup_insp3", "invsup_p:", "invsup_pp:",
                        "invsup_f:", "invsup_g:", "invsup_ptext_reset", "invsup_wk:",
                        "invsup_gf:", "invsup_gm:", "invsup_gs:", "invsup_gl", "invsup_pl", "invsup_ps:")


async def invsup_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = update.callback_query.data
    if data == "invsup_panel":
        await invsup_panel(update, context)
    elif data == "invsup_promo":
        await invsup_promo(update, context)
    elif data == "invsup_vol" or data.startswith("invsup_vol:"):
        await invsup_volunteer(update, context)
    elif data == "invsup_monthly":
        await invsup_plan_monthly(update, context)
    elif data == "invsup_daily":
        await invsup_plan_daily(update, context)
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
            await update.callback_query.answer("ℹ️ استخدم زر «🎁 هدايا المشرفين» في قائمة مشرفي الدعوة.", show_alert=True)
        elif data.startswith("invsup_gf:"):
            await invsup_gifts_screen(update, context, int(data.split(":", 1)[1] or 0))
        elif data.startswith("invsup_gm:"):
            await invsup_gift_toggle(update, context)
        elif data.startswith("invsup_gs:"):
            await invsup_gift_setting_prompt(update, context)
        elif data == "invsup_gl":
            await invsup_gift_log(update, context)
        elif data == "invsup_pl":
            await invsup_plan_values(update, context)
        elif data.startswith("invsup_ps:"):
            await invsup_plan_value_prompt(update, context)
        elif data == "invsup_rm_menu":
            await invsup_rm_menu(update, context)
        elif data.startswith("invsup_rm:"):
            await invsup_rm_execute(update, context)
        elif data == "invsup_toggle":
            await invsup_toggle(update, context)


__all__ = [name for name in globals() if not name.startswith("__")]
