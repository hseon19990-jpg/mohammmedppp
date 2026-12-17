"""فحص آدمية الأعضاء (للمالك).

المالك يرسل يوزر أو آيدي عضو، فيفحص البوت كل الإيميلات التي باعها هذا العضو
(المقبولة وقيد المراجعة والمرفوضة) بتسجيل دخول IMAP حقيقي، ثم يعرض نتيجة نهائية:
«X من N ناجح» مع عدد الفاشل وأسباب الفشل. الفحص للقراءة فقط: لا يخصم ولا يعدّل شيئاً.
"""

from telegram_bot.core import *
from telegram_bot.imap_audit import classify_audit_result, ST_OK, ST_FAILED, ST_UNKNOWN
from telegram_bot.owner import resolve_member_id

MEMBER_AUDIT_STEP = "member_audit_input"
MEMBER_AUDIT_MAX_EMAILS = 300
MEMBER_AUDIT_CONCURRENCY = 4
_KIND_PRIORITY = {"approved": 0, "pending": 1, "rejected": 2}
_KIND_LABEL = {"approved": "مقبول", "pending": "قيد المراجعة", "rejected": "مرفوض"}


def collect_member_emails(user_data: dict) -> List[dict]:
    """كل إيميلات العضو بلا تكرار. عند تكرار الإيميل تُفضَّل المقبولة ثم قيد المراجعة ثم المرفوضة."""
    found: Dict[str, dict] = {}
    sources = (("approved", user_data.get("approved_accounts")),
               ("pending", user_data.get("pending_requests")),
               ("rejected", user_data.get("rejected_requests")))
    for kind, records in sources:
        for rec in records or []:
            if not isinstance(rec, dict) or (kind == "rejected" and rec.get("superseded")):
                continue
            key = normalize_email(rec.get("email"))
            if not key:
                continue
            old = found.get(key)
            if old and _KIND_PRIORITY[old["kind"]] <= _KIND_PRIORITY[kind]:
                continue
            found[key] = {"email": str(rec.get("email")).strip(), "kind": kind,
                          "app_pass": str(rec.get("app_pass") or ""), "password": str(rec.get("password") or "")}
    return list(found.values())


def _display(user_data: dict, uid: int) -> str:
    name = username = ""
    for key in ("approved_accounts", "pending_requests", "rejected_requests"):
        for rec in user_data.get(key, []) or []:
            name = name or str(rec.get("user_name") or "")
            username = username or str(rec.get("user_username") or "")
    username = username if username and username not in ("لا يوجد", "None", "none") else ""
    parts = [tg_html_escape(name or "غير معروف")]
    if username:
        parts.append("@" + tg_html_escape(username.lstrip("@")))
    parts.append(f"<code>{uid}</code>")
    return " — ".join(parts)


async def member_audit_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data["step"] = MEMBER_AUDIT_STEP
    await query.edit_message_text(
        "🧪 <b>فحص آدمية الأعضاء</b>\n\nأرسل يوزر العضو (مثل <code>@name</code>) أو آيدي الرقمي، "
        "وسأفحص كل الإيميلات التي باعها وأعطيك عدد الناجح والفاشل.\n\n<i>أو أرسل «إلغاء»</i>",
        parse_mode=ParseMode.HTML, reply_markup=kb_single("🔙 إلغاء", "owner_panel"))


async def handle_member_audit_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    text = (update.message.text or "").strip()
    if text.casefold() in {"إلغاء", "الغاء", "cancel"}:
        context.user_data.pop("step", None)
        await update.message.reply_text("❌ تم الإلغاء.", reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))
        return
    member_id = resolve_member_id(text)
    if member_id is None:
        await update.message.reply_text("⚠️ لم أجد هذا العضو. أرسل يوزراً أو آيدي صحيحاً، أو «إلغاء».")
        return
    context.user_data.pop("step", None)
    context.application.create_task(_run_member_audit(context, update.effective_chat.id, member_id))


async def member_audit_rerun(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.answer("⏳ بدأ الفحص من جديد…")
    member_id = int(query.data.split(":", 1)[1])
    context.application.create_task(_run_member_audit(context, query.message.chat_id, member_id))


async def _check_one(item: dict) -> dict:
    try:
        res = await asyncio.wait_for(verify_account_credentials(
            email=item["email"], password=item["password"], app_pass=item["app_pass"]), timeout=75)
    except asyncio.TimeoutError:
        res = {"imap_ok": False, "category": "network", "message": "انتهت مهلة الفحص"}
    except Exception:
        logger.exception("member audit check crashed for %s", item["email"])
        res = {"imap_ok": False, "category": "unknown", "message": "خطأ غير متوقع"}
    imap_rate_mark(item["email"])
    if res.get("category") == "no_credentials":
        status, reason = ST_UNKNOWN, "لا توجد بيانات دخول محفوظة لهذا الإيميل"
    else:
        status, reason = classify_audit_result(res)
    return {**item, "status": status, "reason": reason}


async def _run_member_audit(context: ContextTypes.DEFAULT_TYPE, chat_id: int, member_id: int):
    try:
        user_data = get_user(member_id)
        items = collect_member_emails(user_data)
        who = _display(user_data, member_id)
        if not items:
            await context.bot.send_message(
                chat_id, f"ℹ️ العضو {who} لم يبع أي إيميل.", parse_mode=ParseMode.HTML,
                reply_markup=kb_vertical([("🧪 فحص عضو آخر", "member_audit_start"), ("🔙 لوحة المالك", "owner_panel")]))
            return
        truncated = max(0, len(items) - MEMBER_AUDIT_MAX_EMAILS)
        items = items[:MEMBER_AUDIT_MAX_EMAILS]
        total = len(items)
        progress = await context.bot.send_message(chat_id, f"⏳ جارٍ فحص إيميلات العضو… 0/{total}")
        sem = asyncio.Semaphore(MEMBER_AUDIT_CONCURRENCY)
        results: List[Optional[dict]] = [None] * total
        state = {"done": 0, "last": 0.0}

        async def work(i: int, item: dict):
            async with sem:
                results[i] = await _check_one(item)
                state["done"] += 1
                now = time.monotonic()
                if now - state["last"] > 4 or state["done"] == total:
                    state["last"] = now
                    try:
                        await progress.edit_text(f"⏳ جارٍ فحص إيميلات العضو… {state['done']}/{total}")
                    except Exception:
                        pass

        await asyncio.gather(*(work(i, it) for i, it in enumerate(items)))
        try:
            await progress.delete()
        except Exception:
            pass

        ok = [r for r in results if r["status"] == ST_OK]
        failed = [r for r in results if r["status"] == ST_FAILED]
        unknown = [r for r in results if r["status"] == ST_UNKNOWN]
        lines = [
            "🧪 <b>نتيجة فحص آدمية العضو</b>", f"👤 {who}", "",
            f"🎯 <b>النتيجة النهائية: {len(ok)} من {total} ناجح</b>",
            f"✅ الناجح: <b>{len(ok)}</b>",
            f"❌ الفاشل: <b>{len(failed)}</b>",
        ]
        if unknown:
            lines.append(f"⚠️ غير محسوم (شبكة/مهلة/بدون بيانات): <b>{len(unknown)}</b> — أعد الفحص لحسمها")
        if truncated:
            lines.append(f"✂️ تجاوز العضو الحد، لم يُفحص آخر {truncated} إيميل.")
        if failed:
            lines += ["", "<b>الفاشلة:</b>"]
            for r in failed[:30]:
                lines.append(f"• <code>{tg_html_escape(r['email'])}</code> ({_KIND_LABEL[r['kind']]}) — "
                             f"{tg_html_escape(r['reason'])}")
            if len(failed) > 30:
                lines.append(f"… و{len(failed) - 30} أخرى")
        if unknown:
            lines += ["", "<b>غير المحسومة:</b>"]
            for r in unknown[:10]:
                lines.append(f"• <code>{tg_html_escape(r['email'])}</code> — {tg_html_escape(r['reason'])}")
            if len(unknown) > 10:
                lines.append(f"… و{len(unknown) - 10} أخرى")
        text = "\n".join(lines)
        if len(text) > 3900:
            text = text[:3850] + "\n…"
        await context.bot.send_message(
            chat_id, text, parse_mode=ParseMode.HTML,
            reply_markup=kb_vertical([("🔄 إعادة الفحص", f"member_audit_run:{member_id}"),
                                      ("🧪 فحص عضو آخر", "member_audit_start"),
                                      ("🔙 لوحة المالك", "owner_panel")]))
    except Exception:
        logger.exception("member audit failed for %s", member_id)
        await context.bot.send_message(chat_id, "⚠️ حدث خطأ أثناء الفحص، حاول مرة أخرى.")


__all__ = [name for name in globals() if not name.startswith("__")]
