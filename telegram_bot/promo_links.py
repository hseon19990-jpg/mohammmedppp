"""رابط التشهير (للمالك فقط): روابط بأسماء، مع إحصائيات من دخل من كل رابط وماذا باع."""

from telegram_bot.core import *
from telegram_bot.invite_sup import _invitee_entries

PROMO_DB = DATA_DIR / "promo_links.json"
PROMO_PAYLOAD_PREFIX = "PR_"
PROMO_MODE = "promo_name"
PROMO_PAGE_SIZE = 5
PROMO_NAME_MAX = 40
PROMO_WEEK = timedelta(days=7)


def register_promo_join(user_id: int, payload: str, existed: bool) -> None:
    """يُحتسب العضو الجديد فقط، ومرة واحدة، للرابط الذي دخل منه أول مرة."""
    payload = (payload or "").strip()
    if existed or user_id == OWNER_ID or not payload.upper().startswith(PROMO_PAYLOAD_PREFIX):
        return
    db = load_json(PROMO_DB)
    link = db.get(payload[len(PROMO_PAYLOAD_PREFIX):].upper())
    if not link or any(user_id in item.get("users", []) for item in db.values()):
        return
    link.setdefault("users", []).append(user_id)
    link.setdefault("joined_at", {})[str(user_id)] = datetime.now(timezone.utc).isoformat()
    save_json(PROMO_DB, db)


def promo_link_stats(user_ids: list, since=None, until=None) -> dict:
    """joined: دخلوا، sellers: أشخاص باعوا، والباقي أعداد إيميلات.
    مع since/until تُحتسب الإيميلات التي وقتها داخل الفترة فقط (الدخول يحسبه المستدعي)."""
    stats = {"joined": len(user_ids), "sellers": 0, "accepted": 0, "checking": 0, "rejected": 0}
    for uid in user_ids:
        user_data = get_user(uid)
        entries, _ = _invitee_entries(user_data)
        if since is not None:
            entries = {k: e for k, e in entries.items() if e["at"] and since <= e["at"] < until}
        if not entries:
            continue
        stats["sellers"] += 1
        # المقبول مبدئياً وما زال في فترة الحجز (قبل الفحص الثاني) = جار الفحص
        held = {normalize_email(a.get("email", ""))
                for a in user_data.get("approved_accounts") or []
                if a.get("approved_with_leave") and not a.get("leave_confirmed")}
        for email, entry in entries.items():
            status = entry["status"]
            if status == "pending" or (status == "accepted" and email in held):
                stats["checking"] += 1
            else:
                stats[status] += 1
    return stats


def _menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ إنشاء رابط", callback_data="promo_new")],
        [InlineKeyboardButton("📊 فحص الروابط", callback_data="promo_list:0")],
        [InlineKeyboardButton("🔙 رجوع", callback_data="owner_panel")],
    ])


async def promo_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        return
    data = query.data
    if data.startswith(("promo_del:", "promo_delyes:")):
        action, code = data.split(":", 1)
        db = load_json(PROMO_DB)
        link = db.get(code)
        if not link:
            text, markup = "هذا الرابط ممسوح مسبقاً.", _menu_keyboard()
        elif action == "promo_del":
            text = f"🗑 تأكيد مسح رابط «{tg_html_escape(link['name'])}»؟ تنمسح إحصائياته أيضاً."
            markup = InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ نعم، امسحه", callback_data=f"promo_delyes:{code}")],
                [InlineKeyboardButton("🔙 إلغاء", callback_data="promo_menu")]])
        else:
            del db[code]
            save_json(PROMO_DB, db)
            text, markup = f"✅ تم مسح رابط «{tg_html_escape(link['name'])}».", _menu_keyboard()
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
    elif data == "promo_new":
        context.user_data["mode"] = PROMO_MODE
        await query.edit_message_text("✏️ أرسل اسماً لهذا الرابط:",
                                      reply_markup=kb_single("🔙 إلغاء", "promo_menu"))
    elif data.startswith("promo_list:"):
        await _show_list(query, int(data.split(":", 1)[1]))
    else:
        await query.edit_message_text("🔗 <b>رابط التشهير</b>", parse_mode=ParseMode.HTML,
                                      reply_markup=_menu_keyboard())


async def _show_list(query, page: int):
    links = list(load_json(PROMO_DB).values())[::-1]   # الأحدث أولاً
    if not links:
        await query.edit_message_text("لا توجد روابط بعد.", reply_markup=_menu_keyboard())
        return
    pages = (len(links) + PROMO_PAGE_SIZE - 1) // PROMO_PAGE_SIZE
    page = max(0, min(page, pages - 1))
    lines = [f"📊 <b>فحص الروابط</b> ({page + 1}/{pages})"]
    for link in links[page * PROMO_PAGE_SIZE:(page + 1) * PROMO_PAGE_SIZE]:
        s = promo_link_stats(link.get("users", []))
        lines.append(
            f"\n🔗 <b>{tg_html_escape(link['name'])}</b>\n"
            f"👥 دخلوا: {s['joined']}\n"
            f"🧑‍💼 أشخاص باعوا إيميل: {s['sellers']}\n"
            f"✅ إيميلات مقبولة: {s['accepted']}\n"
            f"⏳ جار الفحص: {s['checking']}\n"
            f"❌ مرفوضة: {s['rejected']}")
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ السابق", callback_data=f"promo_list:{page - 1}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton("التالي ➡️", callback_data=f"promo_list:{page + 1}"))
    rows = ([nav] if nav else []) + [[InlineKeyboardButton("🔙 رجوع", callback_data="promo_menu")]]
    await query.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML,
                                  reply_markup=InlineKeyboardMarkup(rows))


async def handle_promo_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    name = " ".join((update.message.text or "").split())
    db = load_json(PROMO_DB)
    if not name or len(name) > PROMO_NAME_MAX:
        await update.message.reply_text(f"⚠️ الاسم يجب ألا يتجاوز {PROMO_NAME_MAX} حرفاً. أرسل اسماً آخر:")
        return
    if any(item["name"].casefold() == name.casefold() for item in db.values()):
        await update.message.reply_text("⚠️ هذا الاسم مستخدم. أرسل اسماً آخر:")
        return
    code = secrets.token_hex(4).upper()
    while code in db:
        code = secrets.token_hex(4).upper()
    username = (await context.bot.get_me()).username
    db = load_json(PROMO_DB)
    db[code] = {"name": name, "created_at": datetime.now(timezone.utc).isoformat(), "users": []}
    save_json(PROMO_DB, db)
    context.user_data.pop("mode", None)
    await update.message.reply_text(
        f"✅ تم إنشاء رابط «{tg_html_escape(name)}»:\n\n"
        f"<code>https://t.me/{username}?start={PROMO_PAYLOAD_PREFIX}{code}</code>",
        parse_mode=ParseMode.HTML, reply_markup=_menu_keyboard())


async def promo_weekly_job(context: ContextTypes.DEFAULT_TYPE):
    """يفحص كل ساعة: كل رابط أكمل أسبوعاً (من إنشائه أو من آخر تقرير) يُرسل تقريره للمالك."""
    now = datetime.now(timezone.utc)
    for code, link in load_json(PROMO_DB).items():
        since = parse_iso_datetime(link.get("reported_until") or link.get("created_at"))
        if since is None or now - since < PROMO_WEEK:
            continue
        # إن توقف البوت أكثر من أسبوع يغطي تقرير واحد كل الأسابيع الفائتة
        until = since + PROMO_WEEK * ((now - since) // PROMO_WEEK)
        joined = 0
        for uid in link.get("users", []):
            at = parse_iso_datetime(link.get("joined_at", {}).get(str(uid)) or link["created_at"])
            joined += bool(at and since <= at < until)
        stats = promo_link_stats(link.get("users", []), since, until)
        stats["joined"] = joined
        text = (f"📅 <b>التقرير الأسبوعي</b>\n\n"
                f"رابط <b>{tg_html_escape(link['name'])}</b> جلب لك {joined} شخص\n"
                f"🧑‍💼 باعوا إيميلات: {stats['sellers']}\n"
                f"✅ تم قبول: {stats['accepted']}\n"
                f"⏳ في الانتظار: {stats['checking']}\n"
                f"❌ رُفض: {stats['rejected']}")
        markup = None
        if not any(stats.values()):
            text += "\n\n⚠️ هذا الرابط لا يفيدك، قم بمسحه."
            markup = kb_single("🗑 مسح الرابط", f"promo_del:{code}")
        try:
            await context.bot.send_message(OWNER_ID, text, parse_mode=ParseMode.HTML, reply_markup=markup)
        except Exception:
            logger.exception("promo weekly report failed")
            continue          # يُعاد بعد ساعة
        db = load_json(PROMO_DB)
        if code in db:
            db[code]["reported_until"] = until.isoformat()
            save_json(PROMO_DB, db)
