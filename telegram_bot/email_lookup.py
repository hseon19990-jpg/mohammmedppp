"""سجل الإيميلات المحذوفة + فحص إيميلات متعددة (نص و/أو ملف) — للمالك فقط.

١) سجل المحذوفات: كل إيميل يحذفه العضو من قائمة طلباته يُسجَّل هنا (الإيميل فقط، بدون
   كلمات مرور) ليستطيع المالك مراجعته لاحقاً من زر «🗑 الإيميلات المحذوفة».
٢) فحص الإيميلات: يبحث في سجلات البوت (مقبول / منتظر / مرفوض / محذوف) وليس فحص
   تشغيل الحساب. يقبل نصاً أو ملفاً (.txt/.csv) أو الاثنين معاً، بأي عدد من الإيميلات.
"""

import csv

from telegram_bot.core import *

DELETED_EMAILS_DB = DATA_DIR / "deleted_emails.json"
DELETED_LOG_MAX = 5000
DELETED_PAGE_SIZE = 10
EMAIL_CHECK_MAX_EMAILS = 2000
EMAIL_CHECK_MAX_FILE_BYTES = 2 * 1024 * 1024
EMAIL_CHECK_SINGLE_DETAIL_LIMIT = 1  # إيميل واحد = التقرير المفصّل القديم

_MAIL_RE = re.compile(r"[A-Za-z0-9._%+\-']+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_CANCEL_WORDS = {"إلغاء", "الغاء", "cancel"}


# ═══════════════════════════════════════════════════════════════════
# سجل الإيميلات المحذوفة
# ═══════════════════════════════════════════════════════════════════
def log_deleted_email(uid: int, record: dict, source: str = "member_delete",
                      actor_id: Optional[int] = None) -> None:
    """يسجّل إيميلاً حُذف. لا يرفع أي استثناء حتى لا يعطّل عملية الحذف نفسها."""
    try:
        data = load_json(DELETED_EMAILS_DB)
        items = data.get("items", [])
        items.append({
            "email": clean_email(record.get("email", "")),
            "uid": int(uid),
            "name": str(record.get("user_name") or ""),
            "username": str(record.get("user_username") or ""),
            "amount": float(record.get("amount", 0.0) or 0.0),
            "account_type": str(record.get("account_type") or ""),
            "submitted_at": str(record.get("timestamp") or ""),
            "deleted_at": datetime.now(timezone.utc).isoformat(),
            "source": source,
            "actor_id": actor_id if actor_id is not None else int(uid),
        })
        data["items"] = items[-DELETED_LOG_MAX:]
        save_json(DELETED_EMAILS_DB, data)
    except Exception:
        logger.exception("could not log deleted email")


def _deleted_items() -> List[dict]:
    items = load_json(DELETED_EMAILS_DB).get("items", [])
    return [i for i in items if isinstance(i, dict)]


def _fmt_time(value: Any) -> str:
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(value)[:16]


def _seller_label(uid: Any, name: str = "", username: str = "") -> str:
    parts = []
    if name and name not in ("Unknown", "unknown", "None"):
        parts.append(tg_html_escape(name))
    if username and username not in ("none", "None", "لا يوجد"):
        parts.append("@" + tg_html_escape(username.lstrip("@")))
    parts.append(f"<code>{uid}</code>")
    return " — ".join(parts)


def _deleted_page_text(items: List[dict], page: int, pages: int) -> str:
    start = page * DELETED_PAGE_SIZE
    lines = [f"🗑 <b>الإيميلات المحذوفة</b>  ({len(items)})",
             f"الصفحة {page + 1}/{pages} — الأحدث أولاً", ""]
    for n, item in enumerate(items[start:start + DELETED_PAGE_SIZE], start + 1):
        lines.append(f"{n}. <code>{tg_html_escape(item.get('email', ''))}</code>")
        lines.append(f"   👤 {_seller_label(item.get('uid'), item.get('name', ''), item.get('username', ''))}")
        lines.append(f"   🕒 حُذف: {_fmt_time(item.get('deleted_at'))} · 💵 ${float(item.get('amount', 0) or 0):.2f}")
    return "\n".join(lines)


async def deleted_emails_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """callback: deleted_emails  أو  deleted_emails:<page>"""
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.answer()
    try:
        page = max(0, int(query.data.split(":")[1]))
    except (IndexError, ValueError):
        page = 0
    items = sorted(_deleted_items(), key=lambda i: str(i.get("deleted_at") or ""), reverse=True)
    if not items:
        await _safe_edit(
            query,
            "🗑 <b>الإيميلات المحذوفة</b>\n\nلا توجد إيميلات محذوفة مسجّلة.\n"
            "<i>التسجيل يبدأ من لحظة تفعيل هذه الميزة؛ ما حُذف قبلها لم يكن يُحفظ.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))
        return
    pages = (len(items) + DELETED_PAGE_SIZE - 1) // DELETED_PAGE_SIZE
    page = min(page, pages - 1)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ السابق", callback_data=f"deleted_emails:{page - 1}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton("التالي ➡️", callback_data=f"deleted_emails:{page + 1}"))
    rows = [nav] if nav else []
    rows.append([InlineKeyboardButton("📄 تصدير الكل CSV", callback_data="deleted_emails_csv")])
    rows.append([InlineKeyboardButton("🔙 لوحة المالك", callback_data="owner_panel")])
    await _safe_edit(query, _deleted_page_text(items, page, pages),
                     parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))


async def deleted_emails_csv(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.answer("⏳")
    items = sorted(_deleted_items(), key=lambda i: str(i.get("deleted_at") or ""), reverse=True)
    rows = [[i.get("email", ""), i.get("name", ""), i.get("username", ""), i.get("uid", ""),
             f"{float(i.get('amount', 0) or 0):.2f}", _fmt_time(i.get("submitted_at")),
             _fmt_time(i.get("deleted_at")), i.get("source", "")] for i in items]
    await context.bot.send_document(
        query.message.chat_id,
        document=_csv_bytes(["الإيميل", "الاسم", "اليوزر", "الآيدي", "المبلغ $", "وقت الإرسال",
                             "وقت الحذف", "المصدر"], rows),
        filename="deleted_emails.csv")


# ═══════════════════════════════════════════════════════════════════
# فحص إيميلات متعددة
# ═══════════════════════════════════════════════════════════════════
def _csv_bytes(header: List[str], rows: List[list]) -> io.BytesIO:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    writer.writerows(rows)
    out = io.BytesIO(buf.getvalue().encode("utf-8-sig"))  # utf-8-sig ليفتح بالعربي في إكسل
    return out


def extract_emails(text: str) -> List[str]:
    """كل الإيميلات في النص بترتيب ظهورها، بدون تكرار (بحسب قاعدة جوجل الموحّدة)."""
    seen, out = set(), []
    for match in _MAIL_RE.finditer(text or ""):
        email = match.group(0)
        key = normalize_email(email)
        if key and key not in seen:
            seen.add(key)
            out.append(email)
    return out


def search_many(emails: List[str]) -> Dict[str, List[dict]]:
    """يمرّ على قاعدة المستخدمين مرة واحدة ويجمع سجلات كل الإيميلات المطلوبة."""
    wanted = {normalize_email(e) for e in emails if normalize_email(e)}
    found: Dict[str, List[dict]] = {k: [] for k in wanted}
    users = load_json(USERS_DB)
    for raw_uid, encrypted in users.items():
        try:
            uid = int(raw_uid)
        except (TypeError, ValueError):
            continue
        user_data = decrypt_user_data(encrypted)
        for rtype, field in (("approved", "approved_accounts"), ("pending", "pending_requests"),
                             ("rejected", "rejected_requests")):
            for idx, rec in enumerate(user_data.get(field, []) or []):
                if not isinstance(rec, dict):
                    continue
                key = normalize_email(rec.get("email", ""))
                if key in wanted:
                    found[key].append({"record_type": rtype, "user_id": uid, "index": idx,
                                       "data": rec, "user_data": user_data})
    for item in _deleted_items():
        key = normalize_email(item.get("email", ""))
        if key in wanted:
            found[key].append({"record_type": "deleted", "user_id": item.get("uid"),
                               "index": 0, "data": item, "user_data": {}})
    return found


_STATUS_ICON = {"approved": "✅ مقبول", "pending": "⏳ منتظر", "rejected": "❌ مرفوض", "deleted": "🗑 محذوف"}


def _summary_status(matches: List[dict]) -> str:
    if not matches:
        return "📭 غير موجود"
    counts: Dict[str, int] = {}
    for m in matches:
        counts[m["record_type"]] = counts.get(m["record_type"], 0) + 1
    parts = []
    for rtype in ("approved", "pending", "rejected", "deleted"):
        if rtype in counts:
            label = _STATUS_ICON[rtype]
            parts.append(label if counts[rtype] == 1 else f"{label} ×{counts[rtype]}")
    return " + ".join(parts)


def _match_seller(m: dict) -> str:
    data = m["data"]
    return _seller_label(m.get("user_id"), str(data.get("user_name") or data.get("name") or ""),
                         str(data.get("user_username") or data.get("username") or ""))


def build_summary(emails: List[str], found: Dict[str, List[dict]]) -> Tuple[List[str], dict]:
    """يرجع (أسطر العرض، إحصائيات)."""
    stats = {"total": len(emails), "missing": 0, "approved": 0, "pending": 0, "rejected": 0, "deleted": 0}
    lines = []
    for i, email in enumerate(emails, 1):
        matches = found.get(normalize_email(email), [])
        types = {m["record_type"] for m in matches}
        if not matches:
            stats["missing"] += 1
        for rtype in types:
            stats[rtype] += 1
        line = f"{i}. <code>{tg_html_escape(email)}</code>\n   {_summary_status(matches)}"
        sellers = []
        for m in matches:
            label = _match_seller(m)
            if label not in sellers:
                sellers.append(label)
        if sellers:
            line += "\n   👤 " + " | ".join(sellers[:3])
        lines.append(line)
    return lines, stats


def build_csv(emails: List[str], found: Dict[str, List[dict]]) -> io.BytesIO:
    rows = []
    for email in emails:
        matches = found.get(normalize_email(email), [])
        if not matches:
            rows.append([email, "غير موجود", "", "", "", "", ""])
            continue
        for m in matches:
            data = m["data"]
            when = data.get("completed_at") or data.get("approval_time") or data.get("rejected_at") \
                or data.get("deleted_at") or data.get("timestamp") or ""
            rows.append([email, _STATUS_ICON[m["record_type"]].split(" ", 1)[1], m.get("user_id", ""),
                         data.get("user_name") or data.get("name") or "",
                         data.get("user_username") or data.get("username") or "",
                         f"{float(data.get('amount', 0) or 0):.2f}", _fmt_time(when)])
    return _csv_bytes(["الإيميل", "الحالة", "آيدي البائع", "الاسم", "اليوزر", "المبلغ $", "الوقت"], rows)


def _chunk_lines(header: str, lines: List[str], limit: int = 3800) -> List[str]:
    chunks, current = [], header
    for line in lines:
        if len(current) + len(line) + 2 > limit:
            chunks.append(current)
            current = ""
        current += ("\n\n" if current else "") + line
    if current:
        chunks.append(current)
    return chunks


async def _read_message_text(update: Update) -> Tuple[str, Optional[str]]:
    """يجمع نص الرسالة/الكابشن + محتوى الملف إن وُجد. يرجع (النص الكامل، رسالة خطأ)."""
    message = update.message
    parts = [message.text or message.caption or ""]
    doc = message.document
    if doc:
        if doc.file_size and doc.file_size > EMAIL_CHECK_MAX_FILE_BYTES:
            return "", "⚠️ الملف أكبر من 2MB. قسّمه إلى ملفات أصغر."
        try:
            tg_file = await doc.get_file()
            data = bytes(await tg_file.download_as_bytearray())
        except Exception:
            logger.exception("email check: could not download file")
            return "", "⚠️ تعذّر تنزيل الملف. أعد إرساله."
        for enc in ("utf-8-sig", "utf-16", "cp1256", "latin-1"):
            try:
                parts.append(data.decode(enc))
                break
            except (UnicodeDecodeError, UnicodeError):
                continue
    return "\n".join(parts), None


async def process_email_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """يُستدعى من رسالة نصية أو ملف (مع/بدون كابشن) أثناء step == check_email_input."""
    if update.effective_user.id != OWNER_ID:
        return
    message = update.message
    text_only = (message.text or "").strip()
    if text_only.casefold() in _CANCEL_WORDS:
        context.user_data.pop("step", None)
        await message.reply_text("❌ تم الإلغاء.", reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))
        return

    full_text, error = await _read_message_text(update)
    if error:
        await message.reply_text(error)
        return
    emails = extract_emails(full_text)
    again = kb_vertical([("🔍 فحص إيميل آخر", "check_email_by_address"),
                         ("🗑 الإيميلات المحذوفة", "deleted_emails"),
                         ("🔙 لوحة المالك", "owner_panel")])
    if not emails:
        await message.reply_text("⚠️ لم أجد أي إيميل في الرسالة أو الملف. أرسل إيميلاً أو أكثر "
                                 "(أو ملف .txt/.csv)، أو «إلغاء».")
        return
    truncated = 0
    if len(emails) > EMAIL_CHECK_MAX_EMAILS:
        truncated = len(emails) - EMAIL_CHECK_MAX_EMAILS
        emails = emails[:EMAIL_CHECK_MAX_EMAILS]

    progress = await message.reply_text(f"⏳ جارٍ فحص {len(emails)} إيميل…")
    try:
        found = await asyncio.to_thread(search_many, emails)
    except Exception:
        logger.exception("email check failed")
        await progress.edit_text("⚠️ حدث خطأ أثناء الفحص. راجع سجل البوت.")
        return
    context.user_data.pop("step", None)
    try:
        await progress.delete()
    except Exception:
        pass

    # إيميل واحد بدون ملف: التقرير المفصّل المعتاد لكل سجل
    if len(emails) == EMAIL_CHECK_SINGLE_DETAIL_LIMIT and not message.document:
        await _send_single_detail(update, emails[0], found.get(normalize_email(emails[0]), []), again)
        return

    lines, stats = build_summary(emails, found)
    header = (f"🔍 <b>نتيجة فحص {stats['total']} إيميل</b>\n"
              f"✅ مقبول: {stats['approved']} · ⏳ منتظر: {stats['pending']} · ❌ مرفوض: {stats['rejected']}\n"
              f"🗑 محذوف: {stats['deleted']} · 📭 غير موجود: {stats['missing']}")
    if truncated:
        header += f"\n⚠️ تم فحص أول {EMAIL_CHECK_MAX_EMAILS} فقط وتجاهل {truncated}."
    chunks = _chunk_lines(header, lines)
    for i, chunk in enumerate(chunks):
        last = i == len(chunks) - 1
        try:
            await message.reply_text(chunk, parse_mode=ParseMode.HTML,
                                     reply_markup=again if (last and len(emails) < 15) else None)
        except Exception:
            logger.exception("email check: could not send summary chunk")
    if len(emails) >= 15:
        try:
            await context.bot.send_document(update.effective_chat.id, document=build_csv(emails, found),
                                            filename="email_check.csv", caption="📄 النتيجة الكاملة",
                                            reply_markup=again)
        except Exception:
            logger.exception("email check: could not send csv")


async def _send_single_detail(update: Update, email: str, matches: List[dict], again):
    from telegram_bot.owner import _build_email_record_report, member_balance_stats
    message = update.message
    real = [m for m in matches if m["record_type"] != "deleted"]
    deleted = [m for m in matches if m["record_type"] == "deleted"]
    if not matches:
        await message.reply_text(
            f"📭 <b>لا توجد نتائج</b>\n\n📧 <code>{tg_html_escape(email)}</code>\n\n"
            "لم يتم العثور على هذا الإيميل في أي سجل (منتظر/مقبول/مرفوض/محذوف).",
            parse_mode=ParseMode.HTML, reply_markup=again)
        return
    await message.reply_text(
        f"🔍 <b>تقرير فحص الإيميل</b>\n\n📧 <code>{tg_html_escape(email)}</code>\n"
        f"📊 عدد السجلات المطابقة: <b>{len(matches)}</b>\n\nسيتم إرسال كل سجل بتفاصيله الكاملة…",
        parse_mode=ParseMode.HTML)
    for i, match in enumerate(real, 1):
        report = _build_email_record_report(match, i, len(real))
        if len(report) > 4000:
            report = report[:3900] + "\n\n<i>… (تم اقتصاص التقرير)</i>"
        try:
            await message.reply_text(report, parse_mode=ParseMode.HTML)
        except Exception:
            logger.exception("Failed to send email record report")
            await message.reply_text(re.sub(r"<[^>]+>", "", report)[:4000])
    for m in deleted:
        d = m["data"]
        await message.reply_text(
            "🗑 <b>سجل حذف</b>\n"
            f"👤 {_seller_label(d.get('uid'), d.get('name', ''), d.get('username', ''))}\n"
            f"🕒 وقت الحذف: <code>{_fmt_time(d.get('deleted_at'))}</code>\n"
            f"💵 المبلغ: <code>${float(d.get('amount', 0) or 0):.2f}</code>",
            parse_mode=ParseMode.HTML)
    unique_users = sorted({m["user_id"] for m in real})
    counts = {t_: sum(1 for m in matches if m["record_type"] == t_)
              for t_ in ("approved", "pending", "rejected", "deleted")}
    footer = ["<b>📌 ملخص سريع</b>", f"• عدد السجلات: <b>{len(matches)}</b>",
              f"• عدد البائعين المختلفين: <b>{len(unique_users)}</b>",
              f"• ✅ مقبولة: {counts['approved']}", f"• ⏳ منتظرة: {counts['pending']}",
              f"• ❌ مرفوضة: {counts['rejected']}", f"• 🗑 محذوفة: {counts['deleted']}"]
    if len(unique_users) == 1:
        uid = unique_users[0]
        stats = member_balance_stats(get_user(uid))
        footer += ["", f"<b>💰 رصيد البائع (<code>{uid}</code>):</b>",
                   f"  • الحالي: <code>${stats['current']:.2f}</code>",
                   f"  • قيد الانتظار: <code>${stats['pending']:.2f}</code>",
                   f"  • معلّق: <code>${stats['hold']:.2f}</code>",
                   f"  • المستهلك: <code>${stats['spent']:.2f}</code>",
                   f"  • الكلي: <code>${stats['total']:.2f}</code>"]
    await message.reply_text("\n".join(footer), parse_mode=ParseMode.HTML, reply_markup=again)


async def handle_check_email_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """يرجع True إذا عالج الملف (المالك في خطوة فحص الإيميل)."""
    if not update.message or not update.message.document:
        return False
    if update.effective_user.id != OWNER_ID or context.user_data.get("step") != "check_email_input":
        return False
    await process_email_check(update, context)
    return True


__all__ = ["log_deleted_email", "deleted_emails_menu", "deleted_emails_csv", "process_email_check",
           "handle_check_email_document", "extract_emails", "search_many"]
