"""حماية الإحالات والاشتراك الإجباري واسترجاع النجوم.

1) رابط إحالة عضو (حصراً): Start ← القنوات الإجبارية ← Start ← تحقق إيموجي ←
   Start ← تحقق صورة 3 أرقام (أزرار) ← Start أخيرة فتُحتسب الإحالة.
   من يدخل عبر رابط المالك أو يوزر البوت مباشرة لا يمر بأي تحقق.
2) منع الرشق: 5 إحالات خلال دقيقة، أو 10 خلال 5 دقائق، أو 15 خلال 10 دقائق ⇒ تقييد
   استخدام نقاط صاحب الرابط بصمت (بلا إشعار له؛ تظهر له الرسالة عند محاولة الصرف فقط)
   ويرفع المالك التقييد يدوياً.
3) فحص إحالات عضو للمالك، وفحص الاشتراك الإجباري لكل قناة.
4) القناة الإجبارية تُحذف تلقائياً لحظة إزالة البوت من الإشراف فيها.
5) إرجاع نجوم الشحن بقرار المالك (إرجاع أو إبقاء).
"""

import io

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram_bot.core import *

GUARD_DB = DATA_DIR / "referral_guard.json"

# (عدد الإحالات, المدة بالثواني)
RG_FLOOD_RULES = ((5, 60), (10, 300), (15, 600))
RG_CHALLENGE_TTL = 600          # صلاحية التحقق الواحد
RG_MAX_FAILS = 5                # أخطاء متتالية قبل الإيقاف المؤقت
RG_LOCK_SECONDS = 600
RG_FORCED_CAP = 20000
RG_EVENTS_CAP = 5000
RG_PAGE_SIZE = 15
RG_INSPECT_STEP = "rg_inspect_input"
RG_REFUND_STEP = "rg_refund_input"
RG_LOGCHAT_STEP = "rg_logchat_input"
RG_LEFT_LIMIT = 5               # عدد المحالين المتتاليين (غادروا بلا أي استخدام للبوت) قبل تقييد المحيل (config: rg_left_limit)
RG_LEFT_WINDOW = 86400          # المغادرة تُحتسب إن حصلت خلال هذه المدة من وصول النقاط (ثانية)
RG_RECENT_PAGE = 8
_IRAQ_TZ = timezone(timedelta(hours=3))

RG_EMOJIS = [  # فواكه وخضروات: (الإيموجي, الاسم مع «ال»)
    ("🍉", "البطيخ"), ("🍓", "الفراولة"), ("🍊", "البرتقال"), ("🍎", "التفاح"), ("🍌", "الموز"),
    ("🍇", "العنب"), ("🍋", "الليمون"), ("🍒", "الكرز"), ("🍍", "الأناناس"), ("🍑", "الخوخ"),
    ("🥭", "المانجو"), ("🍐", "الكمثرى"), ("🥕", "الجزر"), ("🌽", "الذرة"), ("🍅", "الطماطم"),
    ("🥔", "البطاطا"), ("🍆", "الباذنجان"), ("🥒", "الخيار"), ("🥦", "البروكلي"), ("🧅", "البصل"),
]

# ==================== التخزين ====================
_STATE: Optional[dict] = None
_CODES_SCAN_AT = 0.0


def _state() -> dict:
    global _STATE
    if _STATE is None:
        data = load_json(GUARD_DB)
        for key in ("users", "events", "forced", "flow", "frozen", "payments", "codes", "watch", "unused"):
            if not isinstance(data.get(key), dict):
                data[key] = {}
        _STATE = data
    return _STATE


def _save() -> None:
    save_json(GUARD_DB, _state())


def _fmt_time(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts), _IRAQ_TZ).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "—"


def _fmt_time_sec(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts), _IRAQ_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return "—"


def _dur(seconds: int) -> str:
    if seconds == 60:
        return "دقيقة واحدة"
    return f"{seconds // 60} دقائق"


def note_user(user) -> None:
    """نحفظ الاسم/اليوزر لعرضهما في الفحص (سجل المستخدم نفسه لا يحتفظ بهما)."""
    if user is None:
        return
    st = _state()
    rec = {"name": user.full_name or "", "username": user.username or ""}
    if st["users"].get(str(user.id)) != rec:
        st["users"][str(user.id)] = rec
        _save()


def _label(uid: int) -> str:
    rec = _state()["users"].get(str(uid)) or {}
    name = tg_html_escape(rec.get("name") or "")
    uname = rec.get("username") or ""
    parts = [f"<code>{uid}</code>"]
    if name:
        parts.append(name)
    if uname and uname != "none":
        parts.append(f"@{tg_html_escape(uname)}")
    return " ".join(parts)


# ==================== رسائل مساعدة ====================
async def _reply(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str,
                 markup: Optional[InlineKeyboardMarkup] = None) -> None:
    """يعدّل رسالة الزر إن أمكن (وإلا يحذفها ويرسل جديدة)، أو يردّ على رسالة نصية."""
    query = update.callback_query
    if query:
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
            return
        except Exception:
            try:
                await query.message.delete()
            except Exception:
                pass
        await context.bot.send_message(update.effective_chat.id, text,
                                       parse_mode=ParseMode.HTML, reply_markup=markup)
        return
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def _ans(query, text: Optional[str] = None, show_alert: bool = False) -> None:
    """إجابة آمنة على الاستعلام (قد يكون الموجّه أجاب عليه مسبقاً)."""
    try:
        if text:
            await query.answer(text, show_alert=show_alert)
        else:
            await query.answer()
    except Exception:
        pass


def _kb(rows: List[list]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows])


# ==================== البحث عن صاحب الرابط ====================
def _scan_codes() -> Dict[str, int]:
    found: Dict[str, int] = {}
    for uid, enc in load_json_readonly(USERS_DB).items():
        try:
            code = decrypt_user_data(enc).get("referral_code")
        except Exception:
            continue
        if code:
            found[str(code)] = int(uid)
    return found


def index_code(code: str, user_id: int) -> None:
    """يُستدعى لحظة إنشاء رابط الإحالة كي لا نحتاج مسحاً لكل الأعضاء."""
    st = _state()
    if code and st["codes"].get(code) != int(user_id):
        st["codes"][code] = int(user_id)
        _save()


async def find_referrer(code: str) -> Optional[int]:
    global _CODES_SCAN_AT
    st = _state()
    if code in st["codes"]:
        return int(st["codes"][code])
    if not code or time.time() - _CODES_SCAN_AT < 3:      # حد أدنى 3 ثوانٍ بين مسحين
        await asyncio.sleep(max(0.0, 3 - (time.time() - _CODES_SCAN_AT)))
        if code in st["codes"]:
            return int(st["codes"][code])
    _CODES_SCAN_AT = time.time()
    found = await asyncio.to_thread(_scan_codes)
    st["codes"].update(found)
    _save()
    return int(st["codes"][code]) if code in st["codes"] else None


# ==================== منع الرشق ====================
def _flood_hit(times: List[float], at: float) -> Optional[Tuple[int, int]]:
    for count, secs in RG_FLOOD_RULES:
        if sum(1 for t in times if 0 <= at - t <= secs) >= count:
            return count, secs
    return None


def get_points_freeze_info(user_data: dict) -> Optional[dict]:
    info = user_data.get("points_frozen")
    return info if isinstance(info, dict) and info else None


def add_freeze_reason(user_id: int, text: str, kind: str = "manual",
                      uids: Optional[List[int]] = None, merge: bool = False) -> str:
    """يقيّد النقاط ويسجّل السبب (يمكن تعدد الأسباب).

    يعيد: new (تقييد جديد) | added (سبب إضافي لعضو مقيّد) | updated (تحديث سبب موجود).
    """
    user = get_user(user_id)
    info = get_points_freeze_info(user)
    state = "new"
    now_iso = datetime.now(timezone.utc).isoformat()
    if info:
        info = dict(info)
        state = "added"
        if not isinstance(info.get("reasons"), list) or not info["reasons"]:
            info["reasons"] = [{"kind": "legacy", "text": str(info.get("reason") or "—"),
                                "at": time.time(), "uids": []}]
    else:
        info = {"at": now_iso, "reason": text, "reasons": []}
    reasons = list(info["reasons"])
    existing = next((r for r in reasons if merge and r.get("kind") == kind), None)
    if existing is not None:
        existing.update({"text": text, "at": time.time(), "uids": list(uids or [])})
        state = "updated" if state == "added" else state
    else:
        reasons.append({"kind": kind, "text": text, "at": time.time(), "uids": list(uids or [])})
    del reasons[:-50]
    info["reasons"] = reasons
    distinct = []
    for r in reasons:
        if r.get("text") and r["text"] not in distinct:
            distinct.append(r["text"])
    info["reason"] = " + ".join(distinct)[:300]
    user["points_frozen"] = info
    save_user(user_id, user)
    st = _state()
    st["frozen"][str(user_id)] = info
    _save()
    return state


def freeze_points(user_id: int, reason: str) -> bool:
    """تقييد صامت لاستخدام النقاط. يعيد True إن كان التقييد جديداً."""
    return add_freeze_reason(user_id, reason, kind="manual") == "new"


def unfreeze_points(user_id: int) -> bool:
    user = get_user(user_id)
    was = bool(get_points_freeze_info(user))
    user["points_frozen"] = {}
    save_user(user_id, user)
    st = _state()
    if st["frozen"].pop(str(user_id), None) is not None:
        _save()
    return was


async def _flood_action(context: ContextTypes.DEFAULT_TYPE, referrer_id: int,
                        hit: Tuple[int, int], at: float) -> None:
    count, secs = hit
    st = _state()
    flagged: List[int] = []
    for ev in st["events"].get(str(referrer_id), []):
        if 0 <= at - float(ev.get("at", 0)) <= secs:
            ev["flag"] = 1
            flagged.append(int(ev.get("uid", 0)))
    _save()
    if referrer_id == OWNER_ID:
        return
    reason = f"رشق: {count} إحالات خلال {_dur(secs)}"
    if add_freeze_reason(referrer_id, reason, kind="flood", uids=flagged) != "new":
        return
    try:
        await context.bot.send_message(
            OWNER_ID,
            f"🚩 <b>رشق إحالات</b>\n\nالعضو: {_label(referrer_id)}\n"
            f"السبب: {reason}\n"
            "قُيّدت نقاطه بصمت (لم يُبلَّغ). سيُرفض صرفها حتى ترفع التقييد.",
            parse_mode=ParseMode.HTML,
            reply_markup=_kb([[("🔬 فحص إحالاته", f"rg_ins:{referrer_id}:0"),
                               ("❓ السبب", f"rg_why:{referrer_id}")],
                              [("🔓 رفع التقييد", f"rg_unfreeze:{referrer_id}")]]))
    except Exception:
        logger.exception("Could not notify owner about flood")


async def _register_referral(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """يُستدعى مرة واحدة لكل عضو جاء برابط إحالة: يحدد صاحب الرابط ويسجل الانضمام ويفحص الرشق."""
    uid = update.effective_user.id
    user = get_user(uid)
    ref2 = user.get("ref2")
    if not isinstance(ref2, dict) or ref2.get("status") != "pending" or ref2.get("gchecked"):
        return
    referrer_id = await find_referrer(str(ref2.get("code") or ""))
    if not referrer_id or referrer_id == uid:
        ref2["status"] = "invalid"
    elif referrer_id == OWNER_ID:
        ref2["status"] = "owner_link"       # رابط المالك: لا تحقق ولا مكافأة
    else:
        ref2["referrer_id"] = referrer_id
    ref2["gchecked"] = True
    user["ref2"] = ref2
    save_user(uid, user)
    if ref2.get("status") != "pending":
        return
    try:
        joined_at = datetime.fromisoformat(str(ref2.get("started_at"))).timestamp()
    except (TypeError, ValueError):
        joined_at = time.time()
    st = _state()
    events = st["events"].setdefault(str(referrer_id), [])
    if any(int(e.get("uid", 0)) == uid for e in events):
        return
    events.append({"uid": uid, "at": joined_at, "done": 0, "flag": 0})
    del events[:-RG_EVENTS_CAP]
    _save()
    await _notify_watch(context, referrer_id, uid, "joined")
    hit = _flood_hit([float(e["at"]) for e in events], joined_at)
    if hit:
        await _flood_action(context, referrer_id, hit, joined_at)


async def rg_on_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """أول ما يُستدعى في /start (قبل بوابة القنوات)."""
    try:
        note_user(update.effective_user)
        await _register_referral(update, context)
    except Exception:
        logger.exception("referral guard registration failed")


# ==================== التحققان ====================
def _lock_text(flow: dict) -> str:
    left = max(1, int((float(flow.get("locked_until", 0)) - time.time()) // 60) + 1)
    return f"⏳ أخطأت مرات كثيرة. حاول مجدداً بعد <b>{left}</b> دقيقة (أرسل /start)."


def _make_digits_image(text: str) -> bytes:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    width, height = 360, 140
    base = random.randint(228, 248)
    img = Image.new("RGB", (width, height), (base, base, random.randint(base - 6, base)))
    draw = ImageDraw.Draw(img)
    for _ in range(900):
        shade = random.randint(120, 215)
        draw.point((random.randint(0, width - 1), random.randint(0, height - 1)), fill=(shade, shade, shade))
    for _ in range(6):
        shade = random.randint(150, 200)
        draw.line([(random.randint(0, width), random.randint(0, height)),
                   (random.randint(0, width), random.randint(0, height))], fill=(shade, shade, shade), width=1)
    font = None
    try:
        font = ImageFont.load_default(size=88)
    except Exception:
        for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                     "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"):
            try:
                font = ImageFont.truetype(path, 84)
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default()
    x = 28
    for ch in text:
        layer = Image.new("RGBA", (110, 120), (0, 0, 0, 0))
        ImageDraw.Draw(layer).text(
            (18, 8), ch, font=font,
            fill=(random.randint(10, 90), random.randint(10, 90), random.randint(10, 90), 255))
        layer = layer.rotate(random.uniform(-24, 24), resample=Image.BICUBIC)
        img.paste(layer, (x + random.randint(-4, 4), random.randint(4, 14)), layer)
        x += 104
    draw = ImageDraw.Draw(img)
    for _ in range(4):  # خطوط الشخط فوق الأرقام
        color = (random.randint(20, 120), random.randint(20, 120), random.randint(20, 120))
        draw.line([(random.randint(0, 50), random.randint(25, 115)),
                   (random.randint(width - 60, width), random.randint(25, 115))],
                  fill=color, width=random.randint(2, 4))
    img = img.filter(ImageFilter.GaussianBlur(0.5))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _digit_options(answer: str) -> List[str]:
    options = {answer}
    while len(options) < 6:
        if random.random() < 0.6:       # بدائل قريبة: نغيّر رقماً واحداً
            pos = random.randrange(3)
            digit = random.choice([d for d in "0123456789" if d != answer[pos]])
            cand = answer[:pos] + digit + answer[pos + 1:]
        else:
            cand = f"{random.randint(100, 999)}"
        options.add(cand)
    result = list(options)
    random.shuffle(result)
    return result


async def _issue_emoji(update: Update, context: ContextTypes.DEFAULT_TYPE, flow: dict) -> None:
    target = random.choice(RG_EMOJIS)
    others = random.sample([e for e in RG_EMOJIS if e[0] != target[0]], 5)
    options = others + [target]
    random.shuffle(options)
    cid = secrets.token_hex(3)
    flow.update({"stage": "emoji", "cid": cid, "answer": options.index(target), "issued": time.time()})
    _state()["flow"][str(update.effective_user.id)] = flow
    _save()
    buttons = [InlineKeyboardButton(e[0], callback_data=f"rg_e:{cid}:{i}") for i, e in enumerate(options)]
    markup = InlineKeyboardMarkup([buttons[:3], buttons[3:]])
    await _reply(update, context,
                 "🛡 <b>التحقق (1/2)</b>\n\nقم باختيار <b>" + target[1] + "</b>", markup)


async def _issue_digits(update: Update, context: ContextTypes.DEFAULT_TYPE, flow: dict) -> None:
    answer = f"{random.randint(100, 999)}"
    options = _digit_options(answer)
    cid = secrets.token_hex(3)
    flow.update({"stage": "digits", "cid": cid, "answer": options.index(answer), "issued": time.time()})
    _state()["flow"][str(update.effective_user.id)] = flow
    _save()
    image = await asyncio.to_thread(_make_digits_image, answer)
    buttons = [InlineKeyboardButton(o, callback_data=f"rg_d:{cid}:{i}") for i, o in enumerate(options)]
    markup = InlineKeyboardMarkup([buttons[:3], buttons[3:]])
    if update.callback_query:
        try:
            await update.callback_query.message.delete()
        except Exception:
            pass
    await context.bot.send_photo(
        update.effective_chat.id, photo=io.BytesIO(image),
        caption="🛡 التحقق (2/2)\n\nاختر الرقم المكتوب في الصورة:", reply_markup=markup)


async def _advance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    uid = update.effective_user.id
    flow = _state()["flow"].get(str(uid)) or {}
    if float(flow.get("locked_until", 0)) > time.time():
        await _reply(update, context, _lock_text(flow))
        return True
    stage = flow.get("stage")
    if stage in ("wait_digits", "digits"):
        await _issue_digits(update, context, flow)
    elif stage == "wait_final":
        await _finish(update, context)
    else:
        await _issue_emoji(update, context, flow)
    return True


async def _finish(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    from telegram_bot.members import main_menu
    from telegram_bot.store import _credit_ref2_referrer
    uid = update.effective_user.id
    result = await _credit_ref2_referrer(context, uid)
    st = _state()
    st["flow"].pop(str(uid), None)
    ref2 = get_user(uid).get("ref2") or {}
    referrer_id = ref2.get("referrer") or ref2.get("referrer_id")
    if result == "paid" and referrer_id:
        events = st["events"].get(str(referrer_id), [])
        now = time.time()
        for ev in events:
            if int(ev.get("uid", 0)) == uid:
                ev["done"] = now
        st["unused"][str(uid)] = int(referrer_id)   # نراقب: هل يستخدم البوت بعد وصول النقاط؟
        _save()
        done_times = [float(e["done"]) for e in events if e.get("done")]
        hit = _flood_hit(done_times, now)
        if hit:
            await _flood_action(context, int(referrer_id), hit, now)
        await _notify_referral_groups(context, uid, int(referrer_id))
        await _notify_watch(context, int(referrer_id), uid, "done")
        text = "✅ تم التحقق بنجاح واحتُسبت الإحالة لصديقك. أهلاً بك!"
    elif result == "invalid":
        _save()
        text = "⚠️ رابط الإحالة غير صالح."
    else:
        _save()
        text = "ℹ️ هذه الإحالة محتسبة مسبقاً."
    await context.bot.send_message(update.effective_chat.id, text)
    await main_menu(update, context)


async def rg_process_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """يعيد True إن عرض شاشة تحقق بدل القائمة الرئيسية."""
    uid = update.effective_user.id
    ref2 = get_user(uid).get("ref2")
    if not isinstance(ref2, dict) or ref2.get("status") != "pending":
        return False
    if not ref2.get("gchecked"):
        await _register_referral(update, context)
        ref2 = get_user(uid).get("ref2")
        if not isinstance(ref2, dict) or ref2.get("status") != "pending":
            return False
    query = update.callback_query
    if query and query.data == "check_forced_channel":
        await _reply(update, context,
                     "✅ تم التأكد من اشتراكك في القنوات.\n\nاضغط <b>Start</b> للمتابعة إلى التحقق.",
                     _kb([[("▶️ Start", "rg_next")]]))
        return True
    return await _advance(update, context)


async def rg_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    uid = update.effective_user.id
    ref2 = get_user(uid).get("ref2")
    if not isinstance(ref2, dict) or ref2.get("status") != "pending":
        await _ans(query, "لا يوجد تحقق مطلوب.", True)
        return
    kind, _, rest = (query.data or "").partition(":")
    cid, _, idx = rest.partition(":")
    expected = "emoji" if kind == "rg_e" else "digits"
    st = _state()
    flow = st["flow"].get(str(uid)) or {}
    if float(flow.get("locked_until", 0)) > time.time():
        await _ans(query, "⏳ حاول لاحقاً.", True)
        await _reply(update, context, _lock_text(flow))
        return
    if (flow.get("stage") != expected or flow.get("cid") != cid or not idx.isdigit()
            or time.time() - float(flow.get("issued", 0)) > RG_CHALLENGE_TTL):
        await _ans(query, "انتهت صلاحية هذا التحقق، أرسلنا لك تحققاً جديداً.", True)
        await _advance(update, context)
        return
    if int(idx) == int(flow.get("answer", -1)):
        flow["fails"] = 0
        flow["stage"] = "wait_digits" if expected == "emoji" else "wait_final"
        st["flow"][str(uid)] = flow
        _save()
        await _ans(query, "✅ صحيح")
        nxt = ("اضغط <b>Start</b> للانتقال إلى التحقق الثاني." if expected == "emoji"
               else "اضغط <b>Start</b> الأخيرة حتى تُحتسب الإحالة.")
        await _reply(update, context, "✅ إجابة صحيحة!\n\n" + nxt, _kb([[("▶️ Start", "rg_next")]]))
        return
    flow["fails"] = int(flow.get("fails", 0)) + 1
    if flow["fails"] >= RG_MAX_FAILS:
        flow["fails"] = 0
        flow["locked_until"] = time.time() + RG_LOCK_SECONDS
        st["flow"][str(uid)] = flow
        _save()
        await _ans(query, "❌ إجابة خاطئة.", True)
        await _reply(update, context, _lock_text(flow))
        return
    st["flow"][str(uid)] = flow
    _save()
    await _ans(query, "❌ إجابة خاطئة، جرّب تحققاً جديداً.", True)
    if expected == "emoji":
        await _issue_emoji(update, context, flow)
    else:
        await _issue_digits(update, context, flow)


async def rg_member_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """أزرار التحقق: تُوجَّه قبل إجابة الموجّه العامة كي تظهر تنبيهات الخطأ للعضو."""
    if not await check_forced_channel(update, context):
        await _ans(update.callback_query)
        return
    await rg_answer(update, context)


# ==================== إحصائيات الاشتراك الإجباري ====================
def record_forced_seen(channel: str, user_id: int, joined: bool) -> None:
    """تُستدعى من بوابة القنوات: من ظهرت له القناة ثم انضم لاحقاً يُحسب منضماً عبر الاشتراك الإجباري."""
    st = _state()
    ch = st["forced"].setdefault(str(channel), {"missing": {}, "joined": {}})
    key = str(user_id)
    if joined:
        if key in ch["missing"] and key not in ch["joined"]:
            ch["joined"][key] = time.time()
            ch["missing"].pop(key, None)
            _save()
    elif key not in ch["missing"] and key not in ch["joined"]:
        if len(ch["missing"]) >= RG_FORCED_CAP:
            ch["missing"].pop(next(iter(ch["missing"])), None)
        ch["missing"][key] = time.time()
        _save()


async def rg_forced_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await _ans(query)
    channels = get_forced_channels()
    st = _state()
    now = time.time()
    lines = ["📊 <b>فحص الاشتراك الإجباري</b>", ""]
    if not channels:
        lines.append("لا توجد قنوات إجبارية.")
    for item in channels:
        key = str(item["channel"])
        title = key
        count = "؟"
        admin = "❓"
        try:
            chat = await context.bot.get_chat(key)
            title = tg_html_escape(chat.title or key)
            count = str(await context.bot.get_chat_member_count(chat.id))
            member = await context.bot.get_chat_member(chat.id, context.bot.id)
            admin = "✅" if member.status in {"administrator", "creator"} else "❌"
        except Exception:
            pass
        data = st["forced"].get(key) or {"missing": {}, "joined": {}}
        joined = [float(t) for t in data["joined"].values()]
        day = sum(1 for t in joined if now - t <= 86400)
        week = sum(1 for t in joined if now - t <= 7 * 86400)
        lines += [f"📢 <b>{title}</b> (<code>{tg_html_escape(key)}</code>)",
                  f"👥 أعضاء القناة الآن: <b>{count}</b>",
                  f"✅ انضموا عبر الاشتراك الإجباري للبوت: <b>{len(joined)}</b>",
                  f"   • آخر 24 ساعة: {day} — آخر 7 أيام: {week}",
                  f"⏳ ظهرت لهم القناة ولم ينضموا بعد: {len(data['missing'])}",
                  f"🛡 البوت مشرف: {admin}", ""]
    lines.append("<i>يُحسب المنضم فقط إن ظهرت له بوابة الاشتراك ثم انضم بعدها.</i>")
    await _reply(update, context, "\n".join(lines), _kb([[("🔙 رجوع", "forced_channel")]]))


# ==================== حذف القناة عند إزالة الإشراف ====================
def _same_channel(stored: str, chat) -> bool:
    stored = str(stored).strip().lower()
    if stored == str(chat.id):
        return True
    username = getattr(chat, "username", None)
    return bool(username) and stored == f"@{username}".lower()


async def _drop_forced_channel(context: ContextTypes.DEFAULT_TYPE, channel: str, why: str) -> None:
    config = load_config()
    channels = get_forced_channels(config)
    kept = [c for c in channels if str(c["channel"]) != str(channel)]
    if len(kept) == len(channels):
        return
    set_forced_channels(config, kept)
    save_config(config)
    try:
        await context.bot.send_message(
            OWNER_ID,
            f"⚠️ أُزيلت القناة <code>{tg_html_escape(channel)}</code> من الاشتراك الإجباري تلقائياً لأن "
            f"البوت لم يعد مشرفاً فيها ({tg_html_escape(why)}).\nأعد البوت مشرفاً ثم أضفها من جديد.",
            parse_mode=ParseMode.HTML)
    except Exception:
        pass


async def rg_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    event = update.my_chat_member
    if event is not None and event.chat.type == "private":
        if event.new_chat_member.status in ("kicked", "left"):
            try:
                await _on_user_left_bot(context, int(event.chat.id))
            except Exception:
                logger.exception("referral left-bot handling failed")
        return
    if not event or event.new_chat_member.status in ("administrator", "creator"):
        return
    for item in list(get_forced_channels()):
        if _same_channel(item["channel"], event.chat):
            await _drop_forced_channel(context, str(item["channel"]), "أُزيل من الإشراف")


async def rg_admin_check_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """فحص دوري احتياطي إن فاتنا تحديث إزالة الإشراف."""
    for item in list(get_forced_channels()):
        channel = str(item["channel"])
        try:
            member = await context.bot.get_chat_member(channel, context.bot.id)
            removed = member.status not in ("administrator", "creator")
        except Exception as exc:
            msg = str(exc).lower()
            removed = any(k in msg for k in ("kicked", "chat not found", "forbidden", "not a member"))
        if removed:
            await _drop_forced_channel(context, channel, "فحص دوري")


# ==================== إشعارات الإحالات (الجروبات + المراقبة) ====================
def get_ref_log_chat() -> str:
    return str(load_config().get("ref_log_group") or "").strip()


def _log_targets() -> List[str]:
    """إشعارات الإحالات تصل لجروب الإحالات فقط (لا جروب الطلبات ولا الأرقام)."""
    chat = get_ref_log_chat()
    return [chat] if chat else []


def _person(uid: int) -> str:
    rec = _state()["users"].get(str(uid)) or {}
    name = tg_html_escape(rec.get("name") or "—")
    uname = rec.get("username") or ""
    uname_txt = f"@{tg_html_escape(uname)}" if uname and uname != "none" else "بلا يوزر"
    return f"{name} ({uname_txt})\n🆔 <code>{uid}</code>"


async def _notify_referral_groups(context: ContextTypes.DEFAULT_TYPE, uid: int, referrer_id: int) -> None:
    """عند اكتمال إحالة: المحيل والمحال وآيديهما، وقت الإحالة بالثواني، حالة التقييد، وعدد الإحالات."""
    now = time.time()
    events = _state()["events"].get(str(referrer_id), [])
    done_times = [float(e["done"]) for e in events if e.get("done")]
    today = datetime.fromtimestamp(now, _IRAQ_TZ).date()
    total = len(done_times)
    today_count = sum(1 for t in done_times if datetime.fromtimestamp(t, _IRAQ_TZ).date() == today)
    info = get_points_freeze_info(get_user(referrer_id))
    if info:
        status = f"🔒 مقيّد\n📝 السبب: {tg_html_escape(str(info.get('reason') or '—'))}"
    else:
        status = "🔓 غير مقيّد"
    text = ("🎉 <b>إحالة جديدة</b>\n\n"
            f"🤝 <b>المحيل:</b> {_person(referrer_id)}\n\n"
            f"👤 <b>المحال:</b> {_person(uid)}\n\n"
            f"⏰ <b>وقت الإحالة:</b> {_fmt_time_sec(now)}\n\n"
            f"📌 <b>حالة المحيل:</b> {status}\n\n"
            f"📊 <b>عدد إحالاته:</b> {total}\n"
            f"📅 <b>إحالات اليوم:</b> {today_count}")
    markup = _kb([[("🔬 فحص المحيل", f"rg_ins:{referrer_id}:0")]])
    for chat_id in _log_targets():
        try:
            await context.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=markup)
        except Exception:
            logger.warning("Could not send referral notice to %s", chat_id)


async def _notify_watch(context: ContextTypes.DEFAULT_TYPE, referrer_id: int, uid: int, stage: str) -> None:
    """العضو تحت المراقبة: كل إحالة جديدة تصل للمالك."""
    if str(referrer_id) not in _state()["watch"]:
        return
    head = "👁 <b>مراقبة:</b> دخل شخص برابط إحالته" if stage == "joined" else "👁 <b>مراقبة:</b> أكمل إحالته وانحسبت"
    text = (f"{head}\n\n🤝 المحيل: {_person(referrer_id)}\n\n👤 المُحال: {_person(uid)}\n\n"
            f"⏰ {_fmt_time(time.time())}")
    try:
        await context.bot.send_message(OWNER_ID, text, parse_mode=ParseMode.HTML,
                                       reply_markup=_kb([[("🔬 فحص", f"rg_ins:{referrer_id}:0")]]))
    except Exception:
        logger.exception("Could not notify owner about watched referral")


# ==================== مغادرة المُحال بعد وصول النقاط ====================
async def _on_user_left_bot(context: ContextTypes.DEFAULT_TYPE, uid: int) -> None:
    """المُحال حظر البوت/غادر: إن كان ذلك بعد وصول نقاط المحيل نقيّد نقاط المحيل حتى يسمح المالك."""
    user = get_user(uid)
    ref2 = user.get("ref2")
    if not isinstance(ref2, dict) or ref2.get("status") != "paid":
        return
    referrer_id = ref2.get("referrer") or ref2.get("referrer_id")
    if not referrer_id:
        return
    referrer_id = int(referrer_id)
    st = _state()
    now = time.time()
    events = st["events"].setdefault(str(referrer_id), [])
    ev = next((e for e in events if int(e.get("uid", 0)) == uid), None)
    if ev is None:
        try:
            paid_at = datetime.fromisoformat(str(ref2.get("paid_at"))).timestamp()
        except (TypeError, ValueError):
            paid_at = 0
        ev = {"uid": uid, "at": paid_at or now, "done": paid_at, "flag": 0}
        events.append(ev)
    if ev.get("left"):
        return
    ev["left"] = now
    _save()
    if referrer_id == OWNER_ID or not ev.get("done"):
        return
    st["unused"].pop(str(uid), None)
    if now - float(ev["done"]) > RG_LEFT_WINDOW:
        return
    try:
        limit = max(1, int(load_config().get("rg_left_limit") or RG_LEFT_LIMIT))
    except (TypeError, ValueError):
        limit = RG_LEFT_LIMIT

    def _bad(e: dict) -> bool:      # غادر خلال المدة ولم يستخدم البوت إطلاقاً
        return bool(e.get("left") and e.get("done") and not e.get("used")
                    and 0 <= float(e["left"]) - float(e["done"]) <= RG_LEFT_WINDOW)

    done_evs = sorted((e for e in events if e.get("done")), key=lambda e: float(e["done"]))
    run = None
    for i in range(len(done_evs) - limit + 1):
        window = done_evs[i:i + limit]
        if all(_bad(e) for e in window) and any(int(e.get("uid", 0)) == uid for e in window):
            run = window
            break
    if run is None:
        return      # يكفي أن يكون واحد من المتتاليين استخدم البوت أو لم يغادر حتى لا يحدث تقييد
    uids = [int(e["uid"]) for e in run]
    text = f"{len(uids)} محالين متتاليين غادروا البوت بعد وصول النقاط بدون أي استخدام"
    state = add_freeze_reason(referrer_id, text, kind="left", uids=uids, merge=True)
    if state == "updated":
        return
    try:
        await context.bot.send_message(
            OWNER_ID,
            f"🚪 <b>تقييد نقاط بسبب مغادرة محالين</b>\n\nالعضو: {_label(referrer_id)}\n"
            f"السبب: {text}\nنقاطه مقيّدة حتى تسمح له.",
            parse_mode=ParseMode.HTML,
            reply_markup=_kb([[("❓ السبب", f"rg_why:{referrer_id}"),
                               ("🔬 فحص", f"rg_ins:{referrer_id}:0")],
                              [("🔓 رفع التقييد", f"rg_unfreeze:{referrer_id}")]]))
    except Exception:
        logger.exception("Could not notify owner about left referrals")


async def rg_mark_activity(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """أي زر أو رسالة من محال بعد وصول نقاط محيله = استخدم البوت (لا يُحسب مخالفاً)."""
    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None or chat.type != "private":
        return
    st = _state()
    referrer_id = st["unused"].pop(str(user.id), None)
    if referrer_id is None:
        return
    for ev in st["events"].get(str(referrer_id), []):
        if int(ev.get("uid", 0)) == user.id:
            ev["used"] = time.time()
    _save()


async def rg_why(update: Update, context: ContextTypes.DEFAULT_TYPE, member_id: int) -> None:
    """زر «السبب»: أسباب تقييد العضو مع المحالين المعنيين."""
    info = get_points_freeze_info(get_user(member_id))
    rows = [[("🔬 فحص", f"rg_ins:{member_id}:0")]]
    if not info:
        await _reply(update, context, f"🔓 العضو {_label(member_id)} غير مقيّد.", _kb(rows + [[("🔙 رجوع", "rg_frozen")]]))
        return
    icons = {"flood": "🚩", "left": "🚪", "manual": "✋", "legacy": "ℹ️"}
    reasons = info.get("reasons") or [{"kind": "legacy", "text": info.get("reason", "—"), "uids": []}]
    lines = [f"❓ <b>سبب التقييد</b> — {_label(member_id)}", "",
             f"🕒 قُيّد منذ: {_fmt_time(datetime.fromisoformat(info['at']).timestamp()) if info.get('at') else '—'}",
             f"📌 عدد الأسباب: <b>{len(reasons)}</b>", ""]
    events = {int(e.get("uid", 0)): e for e in _state()["events"].get(str(member_id), [])}
    for i, r in enumerate(reasons, 1):
        lines.append(f"{i}) {icons.get(r.get('kind'), '•')} <b>{tg_html_escape(r.get('text', ''))}</b>")
        if r.get("at"):
            lines.append(f"   🕒 {_fmt_time(r['at'])}")
        uids = [int(x) for x in (r.get("uids") or [])]
        for u in uids[:10]:
            ev = events.get(u, {})
            extra = ""
            if ev.get("done"):
                extra += f" — وصلت النقاط {_fmt_time(ev['done'])}"
            if ev.get("left"):
                extra += f" — غادر {_fmt_time(ev['left'])}"
            lines.append(f"   • {_label(u)}{extra}")
        if len(uids) > 10:
            lines.append(f"   … و{len(uids) - 10} آخرين")
        lines.append("")
    rows.append([("🔓 رفع التقييد", f"rg_unfreeze:{member_id}")])
    rows.append([("🔙 المقيّدون", "rg_frozen")])
    await _reply(update, context, "\n".join(lines)[:3900], _kb(rows))


# ==================== آخر المشاركين + المراقبة ====================
async def rg_recent(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int) -> None:
    items = []
    for rid, evs in _state()["events"].items():
        for e in evs:
            items.append((float(e.get("at", 0)), int(e.get("uid", 0)), int(rid), e))
    items.sort(key=lambda x: -x[0])
    pages = max(1, (len(items) + RG_RECENT_PAGE - 1) // RG_RECENT_PAGE)
    page = max(0, min(page, pages - 1))
    chunk = items[page * RG_RECENT_PAGE:(page + 1) * RG_RECENT_PAGE]
    lines = ["🕒 <b>آخر المشاركين (الإحالات)</b>", "", f"الإجمالي: <b>{len(items)}</b> — اضغط على المحيل لفحصه ومراقبته", ""]
    rows: List[list] = []
    if not chunk:
        lines.append("لا توجد إحالات مسجّلة بعد.")
    for at, uid, rid, e in chunk:
        icon = "🚪" if e.get("left") else ("🚩" if e.get("flag") else ("✅" if e.get("done") else "⏳"))
        lines.append(f"{icon} {_label(uid)}\n   ← محيله: {_label(rid)} — {_fmt_time(at)}")
        rows.append([(f"🔬 فحص المحيل {rid}", f"rg_ins:{rid}:0")])
    lines.append("\n✅ اكتملت  ⏳ لم تكتمل  🚪 غادر  🚩 مشبوه")
    if pages > 1:
        lines.append(f"صفحة {page + 1}/{pages}")
    nav = []
    if page > 0:
        nav.append(("◀️ الأحدث", f"rg_recent:{page - 1}"))
    if page + 1 < pages:
        nav.append(("الأقدم ▶️", f"rg_recent:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([("🔄 تحديث", f"rg_recent:{page}"), ("🔙 رجوع", "rg_panel")])
    await _reply(update, context, "\n".join(lines)[:3900], _kb(rows))


async def rg_watch_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE, member_id: int) -> None:
    st = _state()
    if st["watch"].pop(str(member_id), None) is None:
        st["watch"][str(member_id)] = {"since": time.time()}
        await _ans(update.callback_query, "👁 تم تفعيل المراقبة: كل إحالاته الجاية توصلك.", True)
    else:
        await _ans(update.callback_query, "👁 أُوقفت المراقبة.")
    _save()
    await _show_inspect(update, context, member_id, 0)


async def rg_watchlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    watch = _state()["watch"]
    if not watch:
        await _reply(update, context, "👁 لا يوجد أعضاء تحت المراقبة.\nافتح فحص أي عضو واضغط «مراقبة إحالاته الجاية».",
                     _kb([[("🕒 آخر المشاركين", "rg_recent:0"), ("🔙 رجوع", "rg_panel")]]))
        return
    lines = ["👁 <b>الأعضاء تحت المراقبة</b>", ""]
    rows: List[list] = []
    for uid, info in list(watch.items())[:30]:
        lines.append(f"• {_label(int(uid))} — منذ {_fmt_time((info or {}).get('since', 0))}")
        rows.append([(f"🔬 {uid}", f"rg_ins:{uid}:0"), (f"🛑 إيقاف {uid}", f"rg_watch:{uid}")])
    rows.append([("🔙 رجوع", "rg_panel")])
    await _reply(update, context, "\n".join(lines)[:3900], _kb(rows))


# ==================== عدّاد أكثر المحيلين (24 ساعة) ====================
async def rg_top24(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    now = time.time()
    day = 86400
    rows_data = []
    for rid, evs in _state()["events"].items():
        done = sum(1 for e in evs if e.get("done") and now - float(e["done"]) <= day)
        joined = sum(1 for e in evs if now - float(e.get("at", 0)) <= day)
        left = sum(1 for e in evs if e.get("left") and now - float(e["left"]) <= day)
        if done or joined:
            rows_data.append((done, joined, left, int(rid)))
    rows_data.sort(key=lambda x: (-x[0], -x[1]))
    lines = ["🏆 <b>أكثر المحيلين — آخر 24 ساعة</b>", ""]
    buttons: List[list] = []
    if not rows_data:
        lines.append("لا توجد إحالات خلال آخر 24 ساعة.")
    medals = ["🥇", "🥈", "🥉"]
    for i, (done, joined, left, rid) in enumerate(rows_data[:15]):
        medal = medals[i] if i < 3 else f"{i + 1}."
        lines.append(f"{medal} {_label(rid)}\n   ✅ مكتملة: <b>{done}</b> — دخلوا: {joined}" + (f" — 🚪 غادروا: {left}" if left else ""))
        if i < 5:
            buttons.append([(f"🔬 {rid}", f"rg_ins:{rid}:0")])
    lines.append(f"\n🕒 حتى {_fmt_time(now)}")
    buttons.append([("🔄 تحديث", "rg_top24"), ("🔙 رجوع", "rg_panel")])
    await _reply(update, context, "\n".join(lines)[:3900], _kb(buttons))


# ==================== جروب وصول الإحالات + وصف البوت ====================
def _mask_id(uid: int) -> str:
    """يخفي الرقمين الأوسطين من الآيدي: 54665464°°73984"""
    t = str(uid)
    if len(t) < 5:
        return t
    mid = len(t) // 2
    return t[:mid - 1] + "°°" + t[mid + 1:]


async def rg_member_top24(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """مصنفين الإحالة لآخر 24 ساعة (للأعضاء): آيدي مخفي الوسط + عدد الإحالات."""
    now = time.time()
    rows_data = []
    for rid, evs in _state()["events"].items():
        if int(rid) == OWNER_ID:
            continue
        done = sum(1 for e in evs if e.get("done") and now - float(e["done"]) <= 86400)
        if done:
            rows_data.append((done, int(rid)))
    rows_data.sort(key=lambda x: -x[0])
    lines = ["🏆 <b>مصنفين الإحالة — آخر 24 ساعة</b>", ""]
    if not rows_data:
        lines.append("لا توجد إحالات خلال آخر 24 ساعة.")
    medals = ["🥇", "🥈", "🥉"]
    for i, (done, rid) in enumerate(rows_data[:10]):
        medal = medals[i] if i < 3 else f"{i + 1}."
        lines.append(f"{medal} <code>{_mask_id(rid)}</code> — <b>{done}</b>")
    await _reply(update, context, "\n".join(lines), _kb([[("🔙 رابط الإحالة", "referral_menu")]]))


async def rg_logchat_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["step"] = RG_LOGCHAT_STEP
    current = get_ref_log_chat()
    await _reply(update, context,
                 "📣 <b>جروب وصول الإحالات</b>\n\n"
                 f"الحالي: <code>{tg_html_escape(current) if current else 'غير مضبوط'}</code>\n\n"
                 "1) أضف يوزر البوت للجروب (يفضّل مشرف)\n"
                 "2) أرسل هنا آيدي الجروب (مثل <code>-1001234567890</code>) أو @يوزر\n\n"
                 "كل إحالة تكتمل تصل إلى هذا الجروب فقط (لا تصل لجروب الطلبات أو الأرقام)، "
                 "وفيها المحيل والمحال وآيديهما ووقت الإحالة وحالة التقييد وعدد الإحالات.",
                 _kb([[("🗑 إزالة الجروب", "rg_logchat_off")], [("🔙 رجوع", "rg_panel")]]))


async def handle_rg_logchat_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user.id != OWNER_ID:
        return
    context.user_data.pop("step", None)
    chat_id = normalize_chat_id(update.message.text or "")
    back = _kb([[("🔙 رجوع", "rg_panel")]])
    if not chat_id or not (chat_id.startswith("@") or chat_id.lstrip("-").isdigit()):
        await update.message.reply_text("⚠️ المعرف غير صحيح.", reply_markup=back)
        return
    try:
        await context.bot.send_message(chat_id, "✅ تم ربط هذا الجروب لاستقبال إشعارات الإحالات.")
    except Exception as exc:
        await update.message.reply_text(
            f"⚠️ ما قدرت أرسل للجروب ({tg_html_escape(str(exc))[:120]}).\nتأكد أن البوت داخل الجروب ثم أعد المحاولة.",
            parse_mode=ParseMode.HTML, reply_markup=back)
        return
    config = load_config()
    config["ref_log_group"] = chat_id
    save_config(config)
    await update.message.reply_text(f"✅ حُفظ جروب وصول الإحالات: {chat_id}", reply_markup=back)


async def rg_logchat_off(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config = load_config()
    config.pop("ref_log_group", None)
    save_config(config)
    await _ans(update.callback_query, "🗑 أُزيل الجروب.")
    await rg_panel(update, context)


async def rg_clear_desc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """الكتابة الكبيرة قبل زر Start هي وصف البوت في تيليجرام؛ نمسحها من هنا."""
    ok = True
    try:
        await context.bot.set_my_description("")
        await context.bot.set_my_short_description("")
    except Exception:
        ok = False
        logger.exception("Could not clear bot description")
    await _ans(update.callback_query, "🧹 تم مسح وصف البوت." if ok else "⚠️ تعذر المسح، جرّب /setdescription من BotFather.", True)
    await rg_panel(update, context)


# ==================== لوحة المالك ====================
async def rg_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("step", None)
    st = _state()
    log_chat = get_ref_log_chat()
    await _reply(update, context,
                 "🛡 <b>حماية الإحالات والنجوم</b>\n\n"
                 f"🔒 أعضاء نقاطهم مقيّدة: <b>{len(st['frozen'])}</b>\n"
                 f"👁 تحت المراقبة: <b>{len(st['watch'])}</b>\n"
                 f"📣 جروب الإحالات: <code>{tg_html_escape(log_chat) if log_chat else 'غير مضبوط'}</code>\n"
                 "قاعدة الرشق: 5 إحالات/دقيقة أو 10/5 دقائق أو 15/10 دقائق.",
                 _kb([[("🕒 آخر المشاركين", "rg_recent:0")],
                      [("🏆 أكثر المحيلين (24 ساعة)", "rg_top24")],
                      [("🔬 فحص إحالات عضو", "rg_inspect"), ("👁 المراقَبون", "rg_watchlist")],
                      [("🔒 المقيّدون", "rg_frozen")],
                      [("📣 جروب وصول الإحالات", "rg_logchat")],
                      [("📊 فحص الاشتراك الإجباري", "rg_forced_stats")],
                      [("🧹 مسح وصف البوت (كتابة Start)", "rg_cleardesc")],
                      [("↩️ إرجاع النجوم", "rg_refund")],
                      [("🔙 لوحة المالك", "owner_panel")]]))


async def rg_inspect_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["step"] = RG_INSPECT_STEP
    await _reply(update, context, "🔬 أرسل يوزر العضو أو الـ ID لأعرض الإحالات التي أجراها.",
                 _kb([[("🔙 رجوع", "rg_panel")]]))


async def handle_rg_inspect_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user.id != OWNER_ID:
        return
    from telegram_bot.owner import resolve_member_id
    context.user_data.pop("step", None)
    member_id = resolve_member_id(update.message.text or "")
    if member_id is None:
        await update.message.reply_text("⚠️ لم أجد هذا العضو.", reply_markup=_kb([[("🔙 رجوع", "rg_panel")]]))
        return
    await _show_inspect(update, context, member_id, 0)


async def _show_inspect(update: Update, context: ContextTypes.DEFAULT_TYPE, member_id: int, page: int) -> None:
    user = get_user(member_id)
    events = sorted(_state()["events"].get(str(member_id), []), key=lambda e: -float(e.get("at", 0)))
    done = sum(1 for e in events if e.get("done"))
    flagged = sum(1 for e in events if e.get("flag"))
    pages = max(1, (len(events) + RG_PAGE_SIZE - 1) // RG_PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    frozen = get_points_freeze_info(user)
    lines = [f"🔬 <b>إحالات العضو</b> {_label(member_id)}", "",
             f"👥 المسجّلون عبر رابطه: <b>{len(events)}</b>",
             f"✅ اكتمل تحققهم واحتُسبوا: <b>{done}</b> (عدّاد البوت: {int(user.get('total_referrals', 0) or 0)})",
             f"⏳ لم يكتمل تحققهم: <b>{len(events) - done}</b>",
             f"🚩 مشبوهون (رشق): <b>{flagged}</b>",
             f"💰 أرباح الإحالات: <code>${float(user.get('referral_earnings', 0.0) or 0.0):.2f}</code>"]
    left_n = sum(1 for e in events if e.get("left"))
    if left_n:
        lines.append(f"🚪 غادروا البوت: <b>{left_n}</b>")
    if str(member_id) in _state()["watch"]:
        lines.append("👁 <b>تحت المراقبة</b> — إحالاته الجاية توصلك")
    if frozen:
        lines.append(f"🔒 النقاط مقيّدة — {tg_html_escape(frozen.get('reason', ''))}")
    lines.append("")
    chunk = events[page * RG_PAGE_SIZE:(page + 1) * RG_PAGE_SIZE]
    if not chunk:
        lines.append("لا توجد إحالات مسجّلة.")
    for ev in chunk:
        icon = "🚪" if ev.get("left") else ("🚩" if ev.get("flag") else ("✅" if ev.get("done") else "⏳"))
        done_txt = f" ← أكمل {_fmt_time(ev['done'])}" if ev.get("done") else ""
        left_txt = f" ← غادر {_fmt_time(ev['left'])}" if ev.get("left") else ""
        lines.append(f"{icon} {_label(int(ev['uid']))} — {_fmt_time(ev.get('at'))}{done_txt}{left_txt}")
    if pages > 1:
        lines.append(f"\nصفحة {page + 1}/{pages}")
    nav = []
    if page > 0:
        nav.append(("◀️ السابق", f"rg_ins:{member_id}:{page - 1}"))
    if page + 1 < pages:
        nav.append(("التالي ▶️", f"rg_ins:{member_id}:{page + 1}"))
    rows = [nav] if nav else []
    watching = str(member_id) in _state()["watch"]
    rows.append([("🛑 إيقاف المراقبة" if watching else "👁 مراقبة إحالاته الجاية", f"rg_watch:{member_id}")])
    rows.append([("🔓 رفع التقييد", f"rg_unfreeze:{member_id}"), ("❓ السبب", f"rg_why:{member_id}")] if frozen
                else [("🔒 تقييد النقاط", f"rg_freeze:{member_id}")])
    rows.append([("🔬 عضو آخر", "rg_inspect"), ("🔙 رجوع", "rg_panel")])
    text = "\n".join(lines)
    await _reply(update, context, text[:3900], _kb(rows))


async def rg_frozen_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    frozen = _state()["frozen"]
    if not frozen:
        await _reply(update, context, "🔒 لا يوجد أعضاء مقيّدون.", _kb([[("🔙 رجوع", "rg_panel")]]))
        return
    lines = ["🔒 <b>الأعضاء المقيّدة نقاطهم</b>", ""]
    rows: List[list] = []
    for uid, info in list(frozen.items())[:30]:
        lines.append(f"• {_label(int(uid))} — {tg_html_escape((info or {}).get('reason', ''))}")
        rows.append([(f"❓ السبب {uid}", f"rg_why:{uid}"), (f"🔬 {uid}", f"rg_ins:{uid}:0"),
                     (f"🔓 رفع {uid}", f"rg_unfreeze:{uid}")])
    rows.append([("🔙 رجوع", "rg_panel")])
    await _reply(update, context, "\n".join(lines)[:3900], _kb(rows))


# ==================== إرجاع النجوم ====================
def record_topup_payment(uid: int, charge_id: str, stars: int) -> None:
    st = _state()
    st["payments"][str(charge_id)] = {"uid": int(uid), "stars": int(stars), "at": time.time(), "refunded": False}
    if len(st["payments"]) > 20000:
        for key in list(st["payments"])[:2000]:
            st["payments"].pop(key, None)
    _save()


def _api_base(context: ContextTypes.DEFAULT_TYPE) -> str:
    base = getattr(context.bot, "base_url", None)
    return str(base) if base else f"https://api.telegram.org/bot{BOT_TOKEN}"


async def _tg_call(context: ContextTypes.DEFAULT_TYPE, method: str, payload: dict) -> dict:
    import httpx
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(f"{_api_base(context)}/{method}", json=payload)
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(str(data.get("description") or "Telegram error"))
    return data


async def _lookup_stars(context: ContextTypes.DEFAULT_TYPE, charge_id: str) -> Optional[int]:
    """يبحث عن مبلغ الدفعة في سجل نجوم البوت لدى تيليجرام (للدفعات القديمة غير المسجّلة)."""
    try:
        for offset in range(0, 500, 100):
            data = await _tg_call(context, "getStarTransactions", {"offset": offset, "limit": 100})
            txs = (data.get("result") or {}).get("transactions") or []
            for tx in txs:
                if str(tx.get("id")) == charge_id:
                    return int(tx.get("amount"))
            if len(txs) < 100:
                break
    except Exception:
        logger.warning("getStarTransactions lookup failed")
    return None


def _find_charge_owner(charge_id: str) -> Optional[int]:
    rec = _state()["payments"].get(charge_id)
    if rec:
        return int(rec["uid"])
    for uid, enc in load_json_readonly(USERS_DB).items():
        try:
            if charge_id in [str(x) for x in (decrypt_user_data(enc).get("topup_charge_ids") or [])]:
                return int(uid)
        except Exception:
            continue
    return None


async def rg_refund_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["step"] = RG_REFUND_STEP
    await _reply(update, context,
                 "↩️ <b>إرجاع النجوم</b>\n\nأرسل يوزر الشاحن أو الـ ID، أو معرّف عملية الشحن "
                 "(telegram_payment_charge_id).",
                 _kb([[("🔙 رجوع", "rg_panel")]]))


async def handle_rg_refund_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user.id != OWNER_ID:
        return
    from telegram_bot.owner import resolve_member_id
    context.user_data.pop("step", None)
    text = (update.message.text or "").strip()
    back = _kb([[("↩️ بحث آخر", "rg_refund"), ("🔙 رجوع", "rg_panel")]])
    uid: Optional[int] = None
    charges: List[str] = []
    owner_of = _find_charge_owner(text) if len(text) >= 8 and not text.startswith("@") and not text.isdigit() else None
    if owner_of:
        uid, charges = owner_of, [text]
    else:
        uid = resolve_member_id(text)
        if uid is None:
            await update.message.reply_text("⚠️ لم أجد عضواً أو عملية بهذا المعرّف.", reply_markup=back)
            return
        pays = [(k, v) for k, v in _state()["payments"].items() if int(v["uid"]) == uid]
        pays.sort(key=lambda kv: -float(kv[1].get("at", 0)))
        charges = [k for k, _ in pays]
        for cid in reversed([str(x) for x in (get_user(uid).get("topup_charge_ids") or [])]):
            if cid not in charges:
                charges.append(cid)
    charges = charges[:10]
    if not charges:
        await update.message.reply_text("ℹ️ لا توجد عمليات شحن نجوم مسجّلة لهذا العضو.", reply_markup=back)
        return
    context.user_data["rg_refund_list"] = {"uid": uid, "charges": charges}
    lines = [f"↩️ <b>عمليات شحن</b> {_label(uid)}", ""]
    rows: List[list] = []
    for i, cid in enumerate(charges):
        rec = _state()["payments"].get(cid) or {}
        stars = f"{rec['stars']}⭐" if rec.get("stars") else "؟⭐"
        state = " (مُرجَعة)" if rec.get("refunded") else ""
        when = _fmt_time(rec["at"]) if rec.get("at") else "—"
        lines.append(f"{i + 1}. {stars} — {when}{state}\n   <code>{tg_html_escape(cid)}</code>")
        rows.append([(f"{i + 1}) {stars}{state}", f"rg_rf:{i}")])
    rows.append([("🔙 رجوع", "rg_panel")])
    await update.message.reply_text("\n".join(lines)[:3900], parse_mode=ParseMode.HTML, reply_markup=_kb(rows))


def _refund_target(context: ContextTypes.DEFAULT_TYPE, raw_index: str) -> Optional[Tuple[int, str]]:
    data = context.user_data.get("rg_refund_list") or {}
    if not raw_index.isdigit() or int(raw_index) >= len(data.get("charges", [])):
        return None
    return int(data["uid"]), data["charges"][int(raw_index)]


async def rg_refund_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = _refund_target(context, update.callback_query.data.partition(":")[2])
    if not target:
        await _ans(update.callback_query, "انتهت الجلسة، ابحث من جديد.", True)
        return
    uid, cid = target
    idx = update.callback_query.data.partition(":")[2]
    rec = _state()["payments"].get(cid) or {}
    stars = rec.get("stars")
    lines = ["↩️ <b>إرجاع نجوم</b>", "", f"العضو: {_label(uid)}",
             f"النجوم: <b>{stars if stars else 'غير معروفة'}</b>",
             f"المعرّف: <code>{tg_html_escape(cid)}</code>", ""]
    if rec.get("refunded"):
        lines.append("⚠️ هذه العملية أُرجعت سابقاً.")
    else:
        lines.append("عند الإرجاع تُعاد النجوم للعضو في تيليجرام ويُخصم ما يعادلها من رصيده هنا.")
    await _reply(update, context, "\n".join(lines),
                 _kb([[("↩️ إرجاع النجوم", f"rg_rf_do:{idx}"), ("✋ إبقاؤها", "rg_rf_keep")],
                      [("🔙 رجوع", "rg_refund")]]))


async def rg_refund_do(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    target = _refund_target(context, query.data.partition(":")[2])
    if not target:
        await _ans(query, "انتهت الجلسة، ابحث من جديد.", True)
        return
    uid, cid = target
    st = _state()
    rec = st["payments"].get(cid) or {}
    if rec.get("refunded"):
        await _ans(query, "أُرجعت سابقاً.", True)
        return
    await _ans(query, "⏳ جاري الإرجاع...")
    try:
        native = getattr(context.bot, "refund_star_payment", None)
        if native:
            await native(user_id=uid, telegram_payment_charge_id=cid)
        else:
            await _tg_call(context, "refundStarPayment", {"user_id": uid, "telegram_payment_charge_id": cid})
    except Exception as exc:
        await _reply(update, context, f"❌ رفض تيليجرام الإرجاع:\n<code>{tg_html_escape(str(exc)[:300])}</code>",
                     _kb([[("🔙 رجوع", "rg_refund")]]))
        return
    stars = rec.get("stars") or await _lookup_stars(context, cid)
    st["payments"].setdefault(cid, {"uid": uid, "stars": stars or 0, "at": time.time()})
    st["payments"][cid]["refunded"] = True
    _save()
    note = ""
    taken = 0
    if stars:
        from telegram_bot.tasks import TASK_STAR_CENTS
        user = get_user(uid)
        available = money_to_cents(user.get("balance", 0))
        taken = min(max(available, 0), int(stars) * TASK_STAR_CENTS)
        user["balance"] = cents_to_money(available - taken)
        if taken > 0:
            add_transaction(user, "debit", taken / 100, f"Stars refunded by owner ({stars} stars)")
        save_user(uid, user)
        short = int(stars) * TASK_STAR_CENTS - taken
        note = f"💸 خُصم من رصيده ${taken / 100:.2f}" + (f" (ناقص ${short / 100:.2f}: رصيده لم يكفِ)" if short > 0 else "")
        try:
            await context.bot.send_message(uid, f"↩️ تم إرجاع {stars} ⭐ إليك." + (f"\nخُصم ${taken / 100:.2f} من رصيدك." if taken else ""))
        except Exception:
            pass
    else:
        note = "⚠️ لم أستطع معرفة عدد النجوم لخصمه من الرصيد؛ عدّله يدوياً من «خصم/منح نقاط»."
    await _reply(update, context, f"✅ أُرجعت النجوم للعضو {_label(uid)}.\n{note}",
                 _kb([[("↩️ إرجاع آخر", "rg_refund"), ("🔙 رجوع", "rg_panel")]]))


# ==================== الموجّه ====================
async def rg_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data or ""
    if data == "rg_next":
        if not await rg_process_start(update, context):
            from telegram_bot.members import main_menu
            await main_menu(update, context)
        return
    if data.startswith(("rg_e:", "rg_d:")):
        await rg_answer(update, context)
        return
    if data == "rg_mtop":
        await rg_member_top24(update, context)
        return
    if update.effective_user.id != OWNER_ID:
        await _ans(query, "🚫 مالك فقط.", True)
        return
    if data == "rg_panel":
        await rg_panel(update, context)
    elif data == "rg_inspect":
        await rg_inspect_prompt(update, context)
    elif data.startswith("rg_ins:"):
        _, uid, page = (data.split(":") + ["0", "0"])[:3]
        await _show_inspect(update, context, int(uid), int(page))
    elif data == "rg_frozen":
        await rg_frozen_list(update, context)
    elif data.startswith("rg_why:"):
        await rg_why(update, context, int(data.partition(":")[2]))
    elif data.startswith("rg_recent:"):
        await rg_recent(update, context, int(data.partition(":")[2] or 0))
    elif data.startswith("rg_watch:"):
        await rg_watch_toggle(update, context, int(data.partition(":")[2]))
    elif data == "rg_watchlist":
        await rg_watchlist(update, context)
    elif data == "rg_top24":
        await rg_top24(update, context)
    elif data == "rg_logchat":
        await rg_logchat_prompt(update, context)
    elif data == "rg_logchat_off":
        await rg_logchat_off(update, context)
    elif data == "rg_cleardesc":
        await rg_clear_desc(update, context)
    elif data.startswith("rg_unfreeze:") or data.startswith("rg_freeze:"):
        uid = int(data.partition(":")[2])
        if data.startswith("rg_unfreeze:"):
            unfreeze_points(uid)
            await _ans(query, "🔓 رُفع التقييد.")
        else:
            freeze_points(uid, "تقييد يدوي من المالك")
            await _ans(query, "🔒 قُيّدت نقاطه.")
        await _show_inspect(update, context, uid, 0)
    elif data == "rg_forced_stats":
        await rg_forced_stats(update, context)
    elif data == "rg_refund":
        await rg_refund_prompt(update, context)
    elif data.startswith("rg_rf:"):
        await rg_refund_view(update, context)
    elif data.startswith("rg_rf_do:"):
        await rg_refund_do(update, context)
    elif data == "rg_rf_keep":
        await _ans(query, "✋ أُبقيت النجوم.")
        await rg_panel(update, context)


__all__ = [name for name in globals() if not name.startswith("__")]
