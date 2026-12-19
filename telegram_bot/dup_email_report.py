"""تقرير خسائر الإيميلات المكررة بالنقاط (للمالك).

قبل إصلاح normalize_email كان البوت يعتبر abc.def@gmail.com و abcdef@gmail.com
إيميلين مختلفين، بينما جوجل يعتبرهما حساباً واحداً. فكان العضو يبيع نفس الحساب
عدة مرات بكتابات مختلفة ويقبضها كلها.

هذا التقرير للقراءة فقط: لا يخصم ولا يعدّل شيئاً. يجمع الحسابات المقبولة حالياً
بحسب مفتاح جوجل الموحّد، ويعتبر الأقدم قبولاً هو الأصل (دفعة مشروعة)،
وكل ما بعده في نفس المجموعة تكرار = خسارة.
"""

import csv

from telegram_bot.core import *

DUP_REPORT_TOP = 15
_BONUS_COUNTED = {"pending", "released"}  # مكافآت أدمن دُفعت أو معلّقة (غير المرفوضة)

_MIN_TS = datetime.min.replace(tzinfo=timezone.utc)
_MAX_TS = datetime.max.replace(tzinfo=timezone.utc)


def _parse_ts(rec: dict) -> Optional[datetime]:
    for key in ("completed_at", "approval_time", "timestamp"):
        value = rec.get(key)
        if not value:
            continue
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    return None


def _member_identity(user_data: dict) -> Tuple[str, str]:
    name = username = ""
    for field in ("user_name", "full_name", "first_name", "name"):
        name = name or str(user_data.get(field) or "")
    username = str(user_data.get("user_username") or user_data.get("username") or "")
    for key in ("approved_accounts", "pending_requests", "rejected_requests"):
        for rec in user_data.get(key, []) or []:
            if isinstance(rec, dict):
                name = name or str(rec.get("user_name") or "")
                username = username or str(rec.get("user_username") or "")
    if name in ("Unknown", "None"):
        name = ""
    username = username.lstrip("@")
    if username in ("لا يوجد", "None", "none"):
        username = ""
    return name, username


def analyze_duplicates(users: Dict[Any, dict]) -> dict:
    """users: {uid: بيانات العضو بعد فك التشفير}. دالة نقية بلا أي قراءة أو كتابة."""
    members: Dict[int, dict] = {}
    entries: Dict[str, List[dict]] = {}
    total_paid = total_accounts = 0

    for raw_uid, data in users.items():
        if not isinstance(data, dict):
            continue
        try:
            uid = int(raw_uid)
        except (TypeError, ValueError):
            continue
        name, username = _member_identity(data)
        members[uid] = {"uid": uid, "name": name, "username": username}
        for rec in data.get("approved_accounts", []) or []:
            if not isinstance(rec, dict) or rec.get("rejected_at_24h"):
                continue
            key = normalize_email(rec.get("email"))
            if not key:
                continue
            cents = money_to_cents(rec.get("amount", 0.0))
            ts = _parse_ts(rec)
            status = str(rec.get("admin_bonus_status") or "")
            bonus_cents = money_to_cents(rec.get("admin_bonus", 0.0)) if status in _BONUS_COUNTED else 0
            total_paid += cents
            total_accounts += 1
            entries.setdefault(key, []).append({
                "uid": uid, "email": clean_email(rec.get("email")), "cents": cents,
                "bonus_cents": bonus_cents, "ts": ts,
            })

    per_member: Dict[int, dict] = {}
    details: List[dict] = []
    groups = cross_member = 0
    loss_cents = bonus_loss_cents = 0

    for key, items in entries.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda e: (e["ts"] is None, e["ts"] or _MAX_TS, e["uid"]))
        original, dups = items[0], items[1:]
        groups += 1
        for dup in dups:
            same_member = dup["uid"] == original["uid"]
            if not same_member:
                cross_member += 1
            loss_cents += dup["cents"]
            bonus_loss_cents += dup["bonus_cents"]
            row = per_member.setdefault(dup["uid"], {"count": 0, "cents": 0, "bonus_cents": 0})
            row["count"] += 1
            row["cents"] += dup["cents"]
            row["bonus_cents"] += dup["bonus_cents"]
            details.append({
                "uid": dup["uid"], "dup_email": dup["email"], "original_email": original["email"],
                "original_uid": original["uid"], "cents": dup["cents"], "ts": dup["ts"],
                "same_member": same_member,
                "exact_same_spelling": dup["email"] == original["email"],
            })

    # طلبات قيد المراجعة تطابق إيميلاً مقبولاً (خسارة محتملة إذا قُبلت)
    pending_count = pending_cents = 0
    for raw_uid, data in users.items():
        if not isinstance(data, dict):
            continue
        for rec in data.get("pending_requests", []) or []:
            if isinstance(rec, dict) and normalize_email(rec.get("email")) in entries:
                pending_count += 1
                pending_cents += money_to_cents(rec.get("amount", 0.0))

    ranking = []
    for uid, row in per_member.items():
        ranking.append({**members.get(uid, {"uid": uid, "name": "", "username": ""}), **row})
    ranking.sort(key=lambda r: (-r["cents"], -r["count"], r["uid"]))
    details.sort(key=lambda d: (d["ts"] is None, d["ts"] or _MAX_TS), reverse=True)

    return {
        "total_paid_cents": total_paid, "total_accounts": total_accounts,
        "groups": groups, "dup_count": len(details), "cross_member": cross_member,
        "loss_cents": loss_cents, "bonus_loss_cents": bonus_loss_cents,
        "loss_pct": (loss_cents / total_paid * 100) if total_paid else 0.0,
        "count_pct": (len(details) / total_accounts * 100) if total_accounts else 0.0,
        "beneficiaries": ranking, "details": details, "members": members,
        "pending_count": pending_count, "pending_cents": pending_cents,
    }


def _label(row: dict) -> str:
    parts = [tg_html_escape(row.get("name") or "غير معروف")]
    if row.get("username"):
        parts.append("@" + tg_html_escape(row["username"]))
    parts.append(f"<code>{row['uid']}</code>")
    return " — ".join(parts)


def format_report(report: dict) -> str:
    if not report["dup_count"]:
        return ("✅ <b>تقرير الإيميلات المكررة بالنقاط</b>\n\n"
                "لم أجد أي إيميل مقبول مكرر بحسب قاعدة جوجل. لا توجد خسائر من هذه الحركة.")
    lines = [
        "🕵️ <b>خسائر الإيميلات المكررة (بالنقاط)</b>",
        "",
        f"📧 إيميلات مكررة مقبولة ودُفعت: <b>{report['dup_count']}</b> "
        f"(من <b>{report['groups']}</b> حساب جوجل حقيقي)",
        f"💸 خسارتك للأعضاء: <b>${cents_to_money(report['loss_cents']):.2f}</b>",
        f"📉 نسبة الخسارة: <b>{report['loss_pct']:.2f}%</b> من كل ما دُفع للإيميلات المقبولة "
        f"(${cents_to_money(report['total_paid_cents']):.2f})",
        f"🔢 المكرر من عدد الإيميلات المقبولة: <b>{report['count_pct']:.2f}%</b> "
        f"({report['dup_count']} من {report['total_accounts']})",
    ]
    if report["bonus_loss_cents"]:
        lines.append(f"🧾 مكافآت أدمن على المكرر: <b>${cents_to_money(report['bonus_loss_cents']):.2f}</b> "
                     f"(الإجمالي مع المكافآت: ${cents_to_money(report['loss_cents'] + report['bonus_loss_cents']):.2f})")
    if report["cross_member"]:
        lines.append(f"🔀 منها <b>{report['cross_member']}</b> باعها عضو آخر غير صاحب الأصل")
    lines += ["", f"👥 الأعضاء المستفيدون: <b>{len(report['beneficiaries'])}</b>", ""]
    for i, row in enumerate(report["beneficiaries"][:DUP_REPORT_TOP], 1):
        lines.append(f"{i}. {_label(row)}\n    ↳ {row['count']} إيميل مكرر — ${cents_to_money(row['cents']):.2f}")
    rest = len(report["beneficiaries"]) - DUP_REPORT_TOP
    if rest > 0:
        lines.append(f"… و{rest} عضو آخر (القائمة الكاملة في الملف المرفق)")
    if report["pending_count"]:
        lines += ["", f"⏳ قيد المراجعة الآن إيميلات تطابق مقبولاً سابقاً: <b>{report['pending_count']}</b> "
                      f"(${cents_to_money(report['pending_cents']):.2f}) — ارفضها قبل القبول."]
    lines += ["", "<i>الحساب يشمل الإيميلات المقبولة حالياً فقط؛ ما رُفض واسترجع رصيده لا يُحتسب. "
                  "الأصل = الأقدم قبولاً.</i>"]
    return "\n".join(lines)


def _csv_bytes(header: List[str], rows: List[list]) -> io.BytesIO:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    writer.writerows(rows)
    out = io.BytesIO(buf.getvalue().encode("utf-8-sig"))  # utf-8-sig ليفتح بالعربي في إكسل
    return out


def build_files(report: dict) -> List[Tuple[str, io.BytesIO]]:
    members = report["members"]
    summary_rows = []
    for i, row in enumerate(report["beneficiaries"], 1):
        summary_rows.append([i, row.get("name", ""), row.get("username", ""), row["uid"], row["count"],
                             f"{cents_to_money(row['cents']):.2f}", f"{cents_to_money(row['bonus_cents']):.2f}"])
    detail_rows = []
    for d in report["details"]:
        who = members.get(d["uid"], {})
        owner = members.get(d["original_uid"], {})
        detail_rows.append([
            who.get("name", ""), who.get("username", ""), d["uid"], d["dup_email"], d["original_email"],
            d["original_uid"], owner.get("username", ""), f"{cents_to_money(d['cents']):.2f}",
            d["ts"].strftime("%Y-%m-%d %H:%M") if d["ts"] else "",
            "نعم" if d["same_member"] else "لا", "نعم" if d["exact_same_spelling"] else "لا (اختلاف نقاط)",
        ])
    return [
        ("dup_members_summary.csv", _csv_bytes(
            ["#", "الاسم", "اليوزر", "الآيدي", "عدد الإيميلات المكررة", "المبلغ المقبوض $", "مكافآت أدمن $"],
            summary_rows)),
        ("dup_details.csv", _csv_bytes(
            ["الاسم", "اليوزر", "الآيدي", "الإيميل المكرر", "الإيميل الأصلي", "آيدي صاحب الأصل",
             "يوزر صاحب الأصل", "المبلغ $", "وقت القبول", "نفس العضو؟", "نفس الكتابة؟"], detail_rows)),
    ]


def _compute() -> dict:
    raw = load_json(USERS_DB)
    return analyze_duplicates({uid: decrypt_user_data(enc) for uid, enc in raw.items()})


async def dup_loss_report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.answer("⏳ جاري الحساب…")
    try:
        report = await asyncio.to_thread(_compute)
    except Exception:
        logger.exception("duplicate loss report failed")
        await query.edit_message_text("⚠️ تعذّر إنشاء التقرير. راجع سجل البوت.",
                                      reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))
        return
    keyboard = kb_vertical([("🔄 تحديث", "dup_loss_report"), ("🔙 لوحة المالك", "owner_panel")])
    await _safe_edit(query, format_report(report), parse_mode=ParseMode.HTML, reply_markup=keyboard)
    if report["dup_count"]:
        for filename, payload in build_files(report):
            try:
                await context.bot.send_document(query.message.chat_id, document=payload, filename=filename)
            except Exception:
                logger.exception("could not send %s", filename)
