"""Owner and administrator panels, reporting, and settings."""

from telegram_bot.core import *


# ==================== OWNER STATS CHART ====================
def create_owner_stats_chart(path: Path, password_only: int, extra_sections: int) -> bool:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        logger.exception("Pillow is required.")
        return False
    width, height = 1000, 620
    image = Image.new("RGB", (width, height), "#101827")
    draw = ImageDraw.Draw(image)
    font_paths = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                  "/usr/share/fonts/dejavu/DejaVuSans.ttf")
    font_path = next((c for c in font_paths if Path(c).exists()), None)
    if font_path:
        title_font = ImageFont.truetype(font_path, 34)
        label_font = ImageFont.truetype(font_path, 24)
        value_font = ImageFont.truetype(font_path, 30)
    else:
        title_font = label_font = value_font = ImageFont.load_default()
    draw.text((60, 42), "Accepted email breakdown", fill="#F8FAFC", font=title_font)
    draw.text((60, 92), "Password only vs. extra sections", fill="#94A3B8", font=label_font)
    values = [max(0, password_only), max(0, extra_sections)]
    labels = ["Email + password only", "Extra sections"]
    colors = ["#38BDF8", "#A78BFA"]
    max_value = max(max(values), 1)
    baseline = 500
    chart_top = 160
    chart_height = baseline - chart_top
    bar_width = 270
    bar_gap = 170
    start_x = 150
    draw.line((90, baseline, 910, baseline), fill="#475569", width=3)
    for index, (value, label, color) in enumerate(zip(values, labels, colors)):
        x = start_x + index * (bar_width + bar_gap)
        bar_height = int(chart_height * value / max_value)
        y = baseline - bar_height
        draw.rounded_rectangle((x, y, x + bar_width, baseline), radius=18, fill=color)
        value_box = draw.textbbox((0, 0), str(value), font=value_font)
        value_width = value_box[2] - value_box[0]
        draw.text((x + (bar_width - value_width) / 2, max(y - 46, chart_top - 10)),
                  str(value), fill="#F8FAFC", font=value_font)
        label_box = draw.textbbox((0, 0), label, font=label_font)
        label_width = label_box[2] - label_box[0]
        draw.text((x + (bar_width - label_width) / 2, baseline + 24),
                  label, fill="#CBD5E1", font=label_font)
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PNG")
    return True


async def owner_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.answer()
    users = load_json(USERS_DB)
    rows = []
    total_accepted = 0
    password_only = 0
    extra_sections = 0
    for user_id, encrypted_data in users.items():
        user_data = decrypt_user_data(encrypted_data)
        approved_accounts = user_data.get("approved_accounts", [])
        user_password_only = 0
        user_extra_sections = 0
        for account in approved_accounts:
            if account.get("has_totp", False) or account.get("has_app_pass", False):
                user_extra_sections += 1
            else:
                user_password_only += 1
        total_accepted += len(approved_accounts)
        password_only += user_password_only
        extra_sections += user_extra_sections
        rows.append({"user_id": str(user_id),
                     "points": round(float(user_data.get("balance", 0.0) or 0.0), 2),
                     "accepted": len(approved_accounts)})
    top_users = sorted(rows, key=lambda r: (r["points"], r["accepted"]), reverse=True)[:10]
    message = ("📊 <b>إحصائيات المستخدمين</b>\n\n"
               f"👥 عدد المستخدمين: <b>{len(rows)}</b>\n"
               f"📧 الإيميلات المقبولة: <b>{total_accepted}</b>\n"
               f"🔵 إيميل + باسورد فقط: <b>{password_only}</b>\n"
               f"🟣 أقسام إضافية: <b>{extra_sections}</b>\n\n"
               "🏆 <b>أكثر المستخدمين نقاطاً:</b>\n")
    if top_users:
        for index, row in enumerate(top_users, 1):
            message += (f"{index}. المستخدم <code>{row['user_id']}</code> — "
                        f"💰 {row['points']:.2f} نقطة — 📧 {row['accepted']} إيميل\n")
    else:
        message += "لا توجد بيانات.\n"
    chart_path = DATA_DIR / "owner_stats_chart.png"
    if create_owner_stats_chart(chart_path, password_only, extra_sections):
        with chart_path.open("rb") as chart_file:
            await context.bot.send_photo(chat_id=update.effective_chat.id, photo=chart_file,
                                         caption=message, parse_mode=ParseMode.HTML,
                                         reply_markup=kb_single("🔙 إعدادات المالك", "owner_panel"))
    else:
        await context.bot.send_message(chat_id=update.effective_chat.id, text=message,
                                       parse_mode=ParseMode.HTML,
                                       reply_markup=kb_single("🔙 إعدادات المالك", "owner_panel"))


# ==================== MEMBER CHECK ====================
def resolve_member_id(user_input: str) -> Optional[int]:
    users = load_json(USERS_DB)
    cleaned = user_input.strip()
    if cleaned.lstrip("-").isdigit():
        candidate = cleaned.lstrip("-")
        return int(cleaned) if candidate in users else None
    username = cleaned.removeprefix("@").casefold()
    if not username:
        return None
    for uid, encrypted_data in users.items():
        user_data = decrypt_user_data(encrypted_data)
        candidates = [user_data.get("user_username"), user_data.get("username")]
        for collection_name in ("approved_accounts", "pending_requests", "rejected_requests"):
            for record in user_data.get(collection_name, []):
                candidates.append(record.get("user_username"))
        if any(str(c or "").removeprefix("@").casefold() == username for c in candidates):
            try:
                return int(uid)
            except (TypeError, ValueError):
                return None
    return None


def member_balance_stats(user_data: dict) -> dict:
    current = signed_money(user_data.get("balance", 0.0))
    hold = clamp_money(user_data.get("hold_balance", 0.0))
    approved_total = sum(float(a.get("amount", 0.0) or 0.0) for a in user_data.get("approved_accounts", []))
    referral_earnings = float(user_data.get("referral_earnings", 0.0) or 0.0)
    recorded_total = float(user_data.get("total_credited_balance", 0.0) or 0.0)
    total_credited = max(approved_total + referral_earnings, recorded_total, current + hold)
    recorded_spent = user_data.get("spent_balance")
    if recorded_spent is None:
        spent = max(0.0, total_credited - current - hold)
    else:
        spent = max(0.0, float(recorded_spent or 0.0))
    total_balance = max(total_credited, current + spent + hold)
    return {"current": current, "spent": round(spent, 2), "hold": hold,
            "pending": clamp_money(user_data.get("pending_balance", 0.0)),
            "total": round(total_balance, 2)}


def calculate_member_hold_balance(user_data: dict) -> float:
    return clamp_money(sum(
        float(account.get("amount", 0.0) or 0.0)
        for account in user_data.get("approved_accounts", [])
        if account.get("approved_with_leave")
        and not account.get("leave_confirmed")
    ))


def calculate_admin_ledger(admin_id: int) -> dict:
    pending_cents = 0
    released_cents = 0
    legacy_released_cents = 0
    completed_count = 0
    pending_count = 0
    released_count = 0
    for encrypted_data in load_json(USERS_DB).values():
        owner_data = decrypt_user_data(encrypted_data)
        for account in owner_data.get("approved_accounts", []):
            if str(account.get("completed_by_admin")) != str(admin_id):
                continue
            status = account.get("admin_bonus_status")
            if status in {"rejected", "not_applicable"}:
                continue
            if account.get("rejected_at_24h"):
                continue
            completed_count += 1
            bonus_cents = money_to_cents(account.get("admin_bonus", 0.0))
            if status == "pending":
                pending_cents += bonus_cents
                pending_count += 1
            elif status == "released":
                released_cents += bonus_cents
                released_count += 1
            elif account.get("approved_with_leave") and not account.get("leave_confirmed"):
                pending_cents += bonus_cents
                pending_count += 1
            else:
                legacy_released_cents += bonus_cents
                released_count += 1

    released_total_cents = released_cents + legacy_released_cents
    if released_total_cents <= 0:
        released_total_cents = sum(
            money_to_cents(tx.get("amount", 0.0))
            for raw_uid, encrypted_data in load_json(USERS_DB).items()
            if str(raw_uid) == str(admin_id)
            for tx in decrypt_user_data(encrypted_data).get("transactions", [])
            if tx.get("kind") in {"admin_bonus", "admin_bonus_release"}
        )

    return {
        "pending": cents_to_money(pending_cents),
        "released": cents_to_money(released_total_cents),
        "completed_count": completed_count,
        "pending_count": pending_count,
        "released_count": released_count,
    }


def admin_balance_stats(user_data: dict, admin_id: Optional[int] = None) -> dict:
    pending = clamp_money(user_data.get("pending_balance", 0.0))
    hold = calculate_member_hold_balance(user_data)
    admin_ledger = (
        calculate_admin_ledger(admin_id)
        if admin_id is not None
        else {
            "pending": 0.0, "released": 0.0,
            "completed_count": 0, "pending_count": 0, "released_count": 0,
        }
    )
    # عرض رصيد الأدمن الفعلي (يمكن أن يكون سالباً)
    try:
        admin_pending = round(float(user_data.get("admin_pending_balance", 0.0) or 0), 2)
    except (TypeError, ValueError):
        admin_pending = 0.0
    try:
        received = round(float(user_data.get("admin_received_balance", 0.0) or 0), 2)
    except (TypeError, ValueError):
        received = 0.0

    debt = abs(received) if received < 0 else 0.0
    available_admin = max(0.0, received)

    ordinary = signed_money(user_data.get("balance", 0.0))
    total_owned = signed_money(ordinary + available_admin)
    return {
        "pending": pending,
        "hold": hold,
        "admin_pending": admin_pending,
        "received": received,
        "received_ledger": admin_ledger["released"],
        "available_admin": available_admin,
        "debt": debt,
        "completed_count": admin_ledger["completed_count"],
        "pending_count": admin_ledger["pending_count"],
        "released_count": admin_ledger["released_count"],
        "ordinary": ordinary,
        "total_owned": total_owned,
    }


# ==================== BALANCE TRACE (تتبع رصيد العضو) ====================
def _acc_tier(rec: dict) -> str:
    has_totp = bool(rec.get("has_totp") or str(rec.get("totp") or "").strip())
    has_app = bool(rec.get("has_app_pass") or str(rec.get("app_pass") or "").strip())
    if has_totp and has_app:
        return "full"
    if has_totp:
        return "totp"
    return "pass"


_TIER_LABELS = {
    "pass": "🔵 إيميل + باسورد فقط",
    "totp": "🟣 إيميل + باسورد + رمز مصادقة",
    "full": "🟢 إيميل + باسورد + رمز مصادقة + كلمة مرور التطبيق",
}


def _to_iraq_dt(iso_value):
    try:
        dt = datetime.fromisoformat(str(iso_value))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt + timedelta(hours=IRAQ_TZ_OFFSET_HOURS)


def _ago_text(day_str: str, today_str: str) -> str:
    try:
        d = (datetime.strptime(today_str, "%Y-%m-%d") - datetime.strptime(day_str, "%Y-%m-%d")).days
    except (TypeError, ValueError):
        return "تاريخ غير معروف"
    if d <= 0:
        return "اليوم"
    if d == 1:
        return "قبل يوم"
    if d == 2:
        return "قبل يومين"
    if d <= 10:
        return f"قبل {d} أيام"
    return f"قبل {d} يوماً"


def _classify_ledger(entry: dict):
    kind = str(entry.get("kind", ""))
    note = str(entry.get("note", "") or "")
    if kind == "credit":
        if note.startswith("هدية يومية"):
            return "gift"
        if note.startswith("Granted by owner"):
            return "grant"
        if note.startswith("Compensation"):
            return "comp"
        if note.startswith("جائزة المسابقة") or note.startswith("جائزة مسابقة"):
            return "contest"
        if "API" in note:
            return "api"
        return "other_credit"
    if kind in ("referral", "referral_reversal"):
        return "referral"
    if kind == "purchase":
        return "purchase"
    if kind == "crypto_withdraw":
        return "withdraw"
    if kind == "debit":
        return "owner_deduct" if note.startswith("Deducted by owner") else "reject_debit"
    return "other"


def build_balance_trace(member_id: int) -> str:
    ud = get_user(member_id)
    today = get_iraq_date_str()
    balance = signed_money(ud.get("balance", 0.0))
    hold = clamp_money(ud.get("hold_balance", 0.0))

    # 1) الحسابات: مستلمة (في الرصيد) / معلّقة 24 ساعة / قيد الانتظار — حسب المستوى والنوع
    released = {k: [0, 0.0, 0, 0] for k in _TIER_LABELS}   # عدد، مبلغ، قديم، جديد
    holding = {k: [0, 0.0] for k in _TIER_LABELS}
    for acc in ud.get("approved_accounts", []) or []:
        if acc.get("rejected_at_24h"):
            continue
        amt = float(acc.get("released_amount") or acc.get("amount") or 0.0)
        tier = _acc_tier(acc)
        if acc.get("approved_with_leave") and not acc.get("leave_confirmed"):
            holding[tier][0] += 1
            holding[tier][1] += amt
        else:
            r = released[tier]
            r[0] += 1
            r[1] += amt
            r[3 if acc.get("account_type") == "new" else 2] += 1
    pending_by = {k: [0, 0.0] for k in _TIER_LABELS}
    for req in ud.get("pending_requests", []) or []:
        pending_by[_acc_tier(req)][0] += 1
        pending_by[_acc_tier(req)][1] += float(req.get("amount", 0.0) or 0.0)

    # 2) سجل الحركات (الدائم + آخر المعاملات) بدون تكرار
    seen, ledger = set(), []
    for src in (ud.get("balance_log") or [], ud.get("transactions") or []):
        for e in src:
            if not isinstance(e, dict):
                continue
            key = (e.get("at"), e.get("kind"), e.get("amount"), e.get("note"))
            if key in seen:
                continue
            seen.add(key)
            ledger.append(e)
    buckets = {}
    for e in ledger:
        b = _classify_ledger(e)
        try:
            amt = float(e.get("amount", 0) or 0)
        except (TypeError, ValueError):
            continue
        buckets.setdefault(b, []).append((e, amt))

    def total(name, positive_only=False):
        vals = [a for _, a in buckets.get(name, [])]
        if positive_only:
            vals = [a for a in vals if a > 0]
        return round(sum(vals), 2)

    def dated(name, limit=10):
        rows = []
        for e, amt in buckets.get(name, []):
            dt = _to_iraq_dt(e.get("at"))
            day = dt.strftime("%Y-%m-%d") if dt else ""
            rows.append((day, amt))
        rows.sort(reverse=True)
        out = [f"      • {_ago_text(d, today)} ({d}) — ${a:.2f}" for d, a in rows[:limit]]
        if len(rows) > limit:
            out.append(f"      … و{len(rows) - limit} أقدم")
        return out

    # 3) الهدية اليومية: دمج السجل الجديد مع المعاملات القديمة بدون تكرار اليوم
    gift_days = {}
    for e, amt in buckets.get("gift", []):
        dt = _to_iraq_dt(e.get("at"))
        if dt:
            gift_days[dt.strftime("%Y-%m-%d")] = amt
    for h in ud.get("daily_gift_history") or []:
        day = str(h.get("date") or "")
        if day and day not in gift_days:
            try:
                gift_days[day] = float(h.get("amount", 0) or 0)
            except (TypeError, ValueError):
                pass
    gift_sorted = sorted(gift_days.items(), reverse=True)
    gift_total = round(sum(a for _, a in gift_sorted), 2)

    sources_accounts = round(sum(v[1] for v in released.values()), 2)
    ref_net = total("referral")
    other_credit = total("other_credit")
    sources_total = round(sources_accounts + gift_total + total("grant") + total("comp") + total("contest")
                          + total("api") + ref_net + other_credit, 2)
    spent_known = round(abs(total("purchase")) + abs(total("withdraw")) + abs(total("owner_deduct")), 2)
    diff = round(balance - (sources_total - spent_known), 2)

    name = next((r.get("user_name") for c in ("approved_accounts", "pending_requests", "rejected_requests")
                 for r in ud.get(c, []) or [] if r.get("user_name")), "") or "غير معروف"
    L = ["🧾 <b>تتبع رصيد العضو</b>",
         f"👤 {tg_html_escape(name)} — <code>{member_id}</code>", "",
         f"💵 <b>الرصيد الحالي:</b> <code>${balance:.2f}</code>"]
    if hold > 0:
        L.append(f"🔒 معلّق ({get_leave_hold_hours()} ساعة): <code>${hold:.2f}</code>")
    L += ["", "📥 <b>من أين جاء الرصيد:</b>"]
    for key, label in _TIER_LABELS.items():
        n, amt, n_old, n_new = released[key]
        if n:
            extra = f" (قديم {n_old} / جديد {n_new})" if n_new else ""
            L.append(f"{label}\n      ✅ <b>{n}</b> إيميل{extra} = <code>${amt:.2f}</code>")
    if gift_sorted:
        L.append(f"🎁 <b>هدية يومية:</b> {len(gift_sorted)} مرة = <code>${gift_total:.2f}</code>")
        for day, amt in gift_sorted[:15]:
            L.append(f"      • {_ago_text(day, today)} ({day}) — ${amt:.2f}")
        if len(gift_sorted) > 15:
            L.append(f"      … و{len(gift_sorted) - 15} أقدم")
    simple = [("grant", "🎀 إهداء من المالك"), ("comp", "🩹 تعويض عن طلب مرفوض"),
              ("contest", "🏆 جوائز المسابقات"), ("api", "🔌 مكافأة إضافة API"),
              ("other_credit", "➕ إضافات أخرى")]
    for name_key, label in simple:
        items = buckets.get(name_key, [])
        if items:
            L.append(f"{label}: <b>{len(items)}</b> = <code>${total(name_key):.2f}</code>")
            if name_key in ("grant", "comp"):
                L += dated(name_key, 8)
    ref_items = [x for x in buckets.get("referral", []) if x[1] > 0]
    if ref_items:
        L.append(f"👥 إحالات: <b>{len(ref_items)}</b> = <code>${ref_net:.2f}</code>")
    if sources_total <= 0:
        L.append("— لا توجد مصادر مسجّلة —")
    L.append(f"\n📊 <b>مجموع المصادر:</b> <code>${sources_total:.2f}</code>")

    spend_lines = []
    for key, label in (("purchase", "🛒 مشتريات"), ("withdraw", "💸 سحب كريبتو"),
                       ("owner_deduct", "➖ خصم من المالك")):
        if buckets.get(key):
            spend_lines.append(f"{label}: <b>{len(buckets[key])}</b> = <code>-${abs(total(key)):.2f}</code>")
    if spend_lines:
        L += ["", "📤 <b>ما صُرف/خُصم:</b>"] + spend_lines
    if abs(diff) >= 0.01:
        L += ["", f"⚖️ فرق غير مفسَّر: <code>{'+' if diff > 0 else '-'}${abs(diff):.2f}</code>\n"
                  "<i>غالباً من معاملات قديمة لم تكن تُحفظ (السجل الكامل يبدأ من هذا التحديث).</i>"]
    else:
        L += ["", "✅ المصادر − المصروف = الرصيد الحالي"]

    if any(h[0] for h in holding.values()) or any(p[0] for p in pending_by.values()):
        L += ["", "⏳ <b>لم يدخل الرصيد بعد:</b>"]
        for key, label in _TIER_LABELS.items():
            if holding[key][0]:
                L.append(f"🔒 {label}: <b>{holding[key][0]}</b> = ${holding[key][1]:.2f} (فترة {get_leave_hold_hours()} ساعة)")
            if pending_by[key][0]:
                L.append(f"🕓 {label}: <b>{pending_by[key][0]}</b> = ${pending_by[key][1]:.2f} (قيد المراجعة)")
    try:
        if is_admin(member_id):
            rec = round(float(ud.get("admin_received_balance", 0.0) or 0), 2)
            L += ["", f"🛠 رصيد مكافآت الإشراف (منفصل عن الرصيد أعلاه): <code>${rec:.2f}</code>"]
    except Exception:
        pass
    return "\n".join(L)


def _split_message(text: str, limit: int = 3900) -> list:
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit and cur:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    return chunks


async def balance_trace_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data["step"] = "balance_trace_input"
    await query.edit_message_text(
        "🧾 <b>تتبع رصيد عضو</b>\n\nأرسل معرف العضو الرقمي (ID) أو اليوزر مع @،\n"
        "وسأعرض لك من أين جاء رصيده (كل مستوى بعدده، الهدايا اليومية بتواريخها، الإهداء، الإحالات...).\n\n"
        "أو أرسل «إلغاء» للعودة.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))


async def _send_balance_trace(message, member_id: int):
    kb = kb_vertical([("🧾 تتبع رصيد عضو آخر", "balance_trace"),
                      ("🔎 فحص العضو", "check_member"),
                      ("🔙 لوحة المالك", "owner_panel")])
    chunks = _split_message(build_balance_trace(member_id))
    for i, chunk in enumerate(chunks):
        await message.reply_text(chunk, parse_mode=ParseMode.HTML,
                                 reply_markup=kb if i == len(chunks) - 1 else None)


async def handle_balance_trace_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    text = (update.message.text or "").strip()
    if text.casefold() in {"إلغاء", "الغاء", "cancel"}:
        context.user_data.pop("step", None)
        await update.message.reply_text("❌ تم الإلغاء.", reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))
        return
    member_id = resolve_member_id(text)
    if member_id is None:
        await update.message.reply_text("⚠️ لم يتم العثور على هذا العضو. أعد الإرسال أو اكتب «إلغاء».")
        return
    context.user_data.pop("step", None)
    try:
        await _send_balance_trace(update.message, member_id)
    except Exception as exc:
        logger.exception("balance trace failed")
        await update.message.reply_text(f"⚠️ تعذر إنشاء التقرير: {exc}")


async def balance_trace_for(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    try:
        member_id = int(query.data.split(":")[1])
    except (IndexError, ValueError):
        return
    try:
        await _send_balance_trace(query.message, member_id)
    except Exception as exc:
        logger.exception("balance trace failed")
        await query.message.reply_text(f"⚠️ تعذر إنشاء التقرير: {exc}")


async def check_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data["step"] = "check_member_input"
    await query.edit_message_text(
        "🔎 <b>فحص عضو</b>\n\n"
        "أرسل معرف العضو الرقمي أو اليوزر مع @:\n"
        "مثال: <code>123456789</code>\n"
        "مثال: <code>@username</code>\n\n"
        "أو أرسل «إلغاء» للعودة.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))


async def handle_member_check_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    text = update.message.text.strip()
    if text.casefold() in {"إلغاء", "الغاء", "cancel"}:
        context.user_data.pop("step", None)
        await update.message.reply_text("❌ تم إلغاء فحص العضو.",
                                        reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))
        return
    member_id = resolve_member_id(text)
    if member_id is None:
        await update.message.reply_text("⚠️ لم يتم العثور على هذا العضو.",
                                        reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))
        return
    user_data = get_user(member_id)
    approved = user_data.get("approved_accounts", [])
    pending = user_data.get("pending_requests", [])
    rejected = user_data.get("rejected_requests", [])
    submitted_accounts = approved + pending + rejected
    submitted_count = len(submitted_accounts)
    password_only = sum(1 for a in submitted_accounts if not a.get("has_totp") and not a.get("has_app_pass"))
    totp_only = sum(1 for a in submitted_accounts if a.get("has_totp") and not a.get("has_app_pass"))
    app_password = sum(1 for a in submitted_accounts if a.get("has_totp") and a.get("has_app_pass"))
    balances = member_balance_stats(user_data)
    admin_balances = (
        admin_balance_stats(user_data, member_id)
        if is_admin(member_id)
        else None
    )
    display_username = next(
        (r.get("user_username") for records in (approved, pending, rejected)
         for r in records if r.get("user_username")),
        user_data.get("user_username") or "لا يوجد")
    display_name = next(
        (r.get("user_name") for records in (approved, pending, rejected)
         for r in records if r.get("user_name")),
        user_data.get("user_name") or "غير معروف")
    message = (
        "🔎 <b>تقرير فحص العضو</b>\n\n"
        f"👤 <b>الاسم:</b> {tg_html_escape(display_name)}\n"
        f"🆔 <b>المعرف:</b> <code>{member_id}</code>\n"
        f"🔗 <b>اليوزر:</b> @{tg_html_escape(display_username)}\n\n"
        f"📧 <b>عدد الإيميلات المقدمة:</b> <code>{submitted_count}</code>\n"
        f"✅ <b>الإيميلات المقبولة:</b> <code>{len(approved)}</code>\n"
        f"⏳ <b>الإيميلات قيد الانتظار:</b> <code>{len(pending)}</code>\n"
        f"❌ <b>الإيميلات المرفوضة:</b> <code>{len(rejected)}</code>\n\n"
        "📦 <b>تفصيل الإيميلات المقدمة</b>\n"
        f"🔵 إيميل + باسورد فقط: <code>{password_only}</code>\n"
        f"🟣 إيميل + باسورد + رمز مصادقة فقط: <code>{totp_only}</code>\n"
        f"🟢 إيميل + باسورد + رمز مصادقة + كلمة مرور التطبيق: <code>{app_password}</code>\n\n"
        "💰 <b>تفصيل الرصيد</b>\n"
        f"💵 الرصيد الحالي: <code>${balances['current']:.2f}</code>\n"
        f"📉 الرصيد المستهلك: <code>${balances['spent']:.2f}</code>\n"
        f"📊 الرصيد الكلي: <code>${balances['total']:.2f}</code>\n"
        f"⏳ رصيد قيد الانتظار: <code>${balances['pending']:.2f}</code>\n"
        f"🔒 رصيد معلّق للتحويل: <code>${balances['hold']:.2f}</code>"
    )
    if admin_balances is not None:
        if admin_balances['received'] < 0:
            received_line = f"🚨 إجمالي مكافآت الأدمن: دين <code>${admin_balances['debt']:.2f}</code>\n"
        else:
            received_line = f"✅ إجمالي مكافآت الأدمن الواصلة: <code>${admin_balances['received']:.2f}</code>\n"

        message += (
            "\n\n🛠 <b>تفصيل رصيد الأدمن</b>\n"
            f"⏳ طلبات بانتظار الموافقة: <code>${admin_balances['pending']:.2f}</code>\n"
            f"🔒 النقاط المقيدة (24/48 ساعة): <code>${admin_balances['hold']:.2f}</code>\n"
            f"🛠 الإيميلات التي أكملها الأدمن: <code>{admin_balances['completed_count']}</code>\n"
            f"⏳ منها مكافآت مقيدة: <code>{admin_balances['pending_count']}</code>\n"
            f"✅ منها مكافآت واصلة: <code>{admin_balances['released_count']}</code>\n"
            f"🛠 مكافآت الأدمن المقيدة (24/48 ساعة): <code>${admin_balances['admin_pending']:.2f}</code>\n"
            + received_line +
            f"💳 المتبقي منها للاستخدام: <code>${admin_balances['available_admin']:.2f}</code>\n"
            f"📊 الرصيد المتاح للاستخدام: <code>${admin_balances['total_owned']:.2f}</code>"
        )
        if admin_balances['debt'] > 0:
            message += f"\n🚨 <b>دين مستحق على الأدمن:</b> <code>${admin_balances['debt']:.2f}</code>"
    context.user_data.pop("step", None)
    await update.message.reply_text(message, parse_mode=ParseMode.HTML,
                                    reply_markup=kb_vertical([(f"🧾 تتبع رصيد هذا العضو", f"balance_trace_for:{member_id}"),
                                                              ("🔎 فحص عضو آخر", "check_member"),
                                                              ("🔙 لوحة المالك", "owner_panel")]))


# ==================== CHECK EMAIL BY ADDRESS ====================
def _search_email_in_all_records(email: str) -> List[dict]:
    normalized = normalize_email(email)
    if not normalized:
        return []
    results: List[dict] = []
    users = load_json(USERS_DB)
    for raw_uid, encrypted_data in users.items():
        try:
            uid = int(raw_uid)
        except (TypeError, ValueError):
            continue
        user_data = decrypt_user_data(encrypted_data)
        for idx, acc in enumerate(user_data.get("approved_accounts", []) or []):
            if normalize_email(acc.get("email", "")) == normalized:
                results.append({"record_type": "approved", "user_id": uid,
                                "index": idx, "data": acc, "user_data": user_data})
        for idx, req in enumerate(user_data.get("pending_requests", []) or []):
            if normalize_email(req.get("email", "")) == normalized:
                results.append({"record_type": "pending", "user_id": uid,
                                "index": idx, "data": req, "user_data": user_data})
        for idx, rej in enumerate(user_data.get("rejected_requests", []) or []):
            if normalize_email(rej.get("email", "")) == normalized:
                results.append({"record_type": "rejected", "user_id": uid,
                                "index": idx, "data": rej, "user_data": user_data})
    approved = [i for i in results if i["record_type"] == "approved"]
    pending = [i for i in results if i["record_type"] == "pending"]
    rejected = [i for i in results if i["record_type"] == "rejected"]
    approved.sort(key=lambda i: _record_sort_key(i["data"]), reverse=True)
    rejected.sort(key=lambda i: _record_sort_key(i["data"]), reverse=True)
    pending.sort(key=lambda i: _record_sort_key(i["data"]))
    return approved + pending + rejected


def _format_record_status(record_type: str, rec: dict) -> str:
    if record_type == "pending":
        rj_count = request_rejection_count(rec)
        if rj_count > 0:
            return f"⏳ قيد الانتظار (⚠️ رفض من {rj_count}/3 مشرف)"
        return "⏳ قيد الانتظار (مراجعة)"
    if record_type == "approved":
        if rec.get("rejected_at_24h"):
            return "🔴 مرفوض بعد فحص 24 ساعة"
        if rec.get("approved_with_leave") and not rec.get("leave_confirmed"):
            return f"🟡 مقبول — رصيد معلّق ({get_leave_hold_hours()} ساعة)"
        if rec.get("approved_with_leave") and rec.get("leave_confirmed"):
            return "🟢 مقبول — تم تحويل الرصيد"
        return "🟢 مقبول"
    if rec.get("imap_auto_rejected"):
        return "🔴 مرفوض تلقائياً بسبب IMAP"
    reason = rec.get("reject_reason", "unknown")
    return f"❌ مرفوض — {REJECT_REASON_LABELS.get(reason, reason)}"


def _build_email_record_report(match: dict, position: int, total: int) -> str:
    record_type = match["record_type"]
    uid = match["user_id"]
    rec = match["data"]
    user_data = match["user_data"]

    lines: List[str] = []
    lines.append(f"<b>━━━ سجل {position}/{total} ━━━</b>")
    lines.append(f"<b>الحالة:</b> {_format_record_status(record_type, rec)}")
    lines.append(f"<b>نوع السجل:</b> <code>{record_type}</code>")

    acc_type = rec.get("account_type", "old")
    type_text = "🆕 جديد" if acc_type == "new" else "📝 قديم"
    lines.append(f"<b>نوع الإيميل:</b> {type_text}")

    display_name = rec.get("user_name") or user_data.get("user_name") or "غير معروف"
    display_username = rec.get("user_username") or user_data.get("user_username") or "لا يوجد"
    lines.append("")
    lines.append("<b>👤 بيانات البائع (من أرسله):</b>")
    lines.append(f"  • الاسم: {tg_html_escape(display_name)}")
    lines.append(f"  • اليوزر: @{tg_html_escape(display_username)}")
    lines.append(f"  • معرف: <code>{uid}</code>")

    lines.append("")
    lines.append("<b>📧 بيانات الحساب:</b>")
    lines.append(f"  • الإيميل: <code>{tg_html_escape(rec.get('email', ''))}</code>")
    password = rec.get("password", "")
    if password:
        lines.append(f"  • الباسورد: <code>{tg_html_escape(password)}</code>")
    else:
        lines.append("  • الباسورد: ❌ غير موجود")
    totp = rec.get("totp", "")
    if totp:
        lines.append(f"  • TOTP: <code>{tg_html_escape(totp)}</code>")
    else:
        lines.append("  • TOTP: ❌ غير موجود")
    app_pass = rec.get("app_pass", "")
    if app_pass:
        lines.append(f"  • App Password: <code>{tg_html_escape(format_app_password(app_pass))}</code>")
    else:
        lines.append("  • App Password: ❌ غير موجود")

    if rec.get("has_app_pass") and rec.get("has_totp"):
        tier = "🟢 كامل (إيميل+باسورد+TOTP+App Pass)"
    elif rec.get("has_totp"):
        tier = "🟡 (إيميل+باسورد+TOTP)"
    else:
        tier = "🔵 (إيميل+باسورد فقط)"
    lines.append(f"  • المستوى: {tier}")

    amount = rec.get("amount")
    requested = rec.get("requested_amount")
    if amount is not None or requested is not None:
        lines.append("")
        lines.append("<b>💰 المبالغ:</b>")
        if amount is not None:
            try:
                lines.append(f"  • المبلغ: <code>${float(amount):.2f}</code>")
            except (TypeError, ValueError):
                lines.append(f"  • المبلغ: <code>{tg_html_escape(str(amount))}</code>")
        if requested is not None:
            try:
                lines.append(f"  • المبلغ المطلوب: <code>${float(requested):.2f}</code>")
            except (TypeError, ValueError):
                pass

    ts_entries = [
        ("وقت الإرسال", rec.get("timestamp")),
        ("وقت القبول", rec.get("approval_time")),
        ("موعد التحرير", rec.get("release_at")),
        ("وقت الرفض", rec.get("rejected_at")),
    ]
    rendered = [(label, _format_iso_time(v)) for label, v in ts_entries if v]
    if rendered:
        lines.append("")
        lines.append("<b>🕐 الأوقات:</b>")
        for label, v in rendered:
            lines.append(f"  • {label}: <code>{tg_html_escape(v)}</code>")

    if record_type == "approved":
        lines.append("")
        lines.append("<b>📌 حالة المغادرة/التحويل:</b>")
        if rec.get("leave_confirmed"):
            lines.append("  • ✅ تم التأكيد والتحويل")
        elif rec.get("approved_with_leave"):
            lines.append("  • ⏳ معلّق — لم يؤكد بعد")
        else:
            lines.append("  • ➖ لا ينطبق (قبول فوري)")
        if rec.get("auto_confirmed"):
            lines.append("  • 🤖 تأكيد تلقائي: نعم")
        if rec.get("rejected_at_24h"):
            lines.append("  • ❌ مرفوض بعد إعادة الفحص")
        if rec.get("rejection_reason"):
            lines.append(f"  • سبب الرفض (24h): {tg_html_escape(rec.get('rejection_reason'))}")

    if rec.get("completed_by_admin"):
        lines.append("")
        lines.append("<b>🛠 من قبله/أكمله:</b>")
        lines.append(f"  • معرف الأدمن: <code>{rec.get('completed_by_admin')}</code>")
        if rec.get("completed_by_admin_name"):
            lines.append(f"  • الاسم: {tg_html_escape(rec.get('completed_by_admin_name'))}")
        if rec.get("completed_by_admin_username"):
            lines.append(f"  • اليوزر: @{tg_html_escape(rec.get('completed_by_admin_username'))}")
        if rec.get("completed_at"):
            lines.append(f"  • وقت الإكمال: <code>{tg_html_escape(_format_iso_time(rec.get('completed_at')))}</code>")
        if rec.get("acceptance_mode"):
            mode_map = {"leave_video": "📹 مع فيديو المغادرة", "automatic": "✅ تلقائي"}
            lines.append(f"  • طريقة القبول: {mode_map.get(rec.get('acceptance_mode'), rec.get('acceptance_mode'))}")
        if rec.get("admin_bonus") is not None:
            try:
                lines.append(f"  • مكافأة الأدمن: <code>${float(rec.get('admin_bonus', 0)):.2f}</code>")
            except (TypeError, ValueError):
                pass
        if rec.get("admin_bonus_status"):
            status_map = {"pending": "⏳ معلّقة", "released": "✅ واصلة",
                          "rejected": "❌ ملغاة", "not_applicable": "➖ لا ينطبق"}
            lines.append(f"  • حالة المكافأة: {status_map.get(rec.get('admin_bonus_status'), rec.get('admin_bonus_status'))}")

    if rec.get("rejected_by"):
        lines.append("")
        lines.append("<b>❌ من رفضه:</b>")
        lines.append(f"  • معرف: <code>{rec.get('rejected_by')}</code>")
        if rec.get("rejected_by_name"):
            lines.append(f"  • الاسم: {tg_html_escape(rec.get('rejected_by_name'))}")
        if rec.get("rejected_by_username"):
            lines.append(f"  • اليوزر: @{tg_html_escape(rec.get('rejected_by_username'))}")
        if rec.get("rejected_at"):
            lines.append(f"  • وقت الرفض: <code>{tg_html_escape(_format_iso_time(rec.get('rejected_at')))}</code>")

    rejected_by_admins = rec.get("rejected_by_admins", []) or []
    if rejected_by_admins:
        lines.append("")
        lines.append(f"<b>⚠️ المشرفون الذين رفضوا ({len(rejected_by_admins)}/3):</b>")
        for rj in rejected_by_admins:
            lines.append(f"  • <code>{rj.get('admin_id')}</code> — {tg_html_escape(rj.get('admin_name', 'Unknown'))}")
            if rj.get("reason_text"):
                lines.append(f"    └ {tg_html_escape(rj.get('reason_text'))}")

    if record_type == "rejected" or rec.get("reject_reason"):
        reason = rec.get("reject_reason")
        if reason:
            lines.append("")
            lines.append("<b>📝 تفاصيل الرفض:</b>")
            lines.append(f"  • السبب: {REJECT_REASON_LABELS.get(reason, reason)}")
            if rec.get("reject_reason_text"):
                lines.append(f"  • نص السبب: {tg_html_escape(rec.get('reject_reason_text'))}")
            if rec.get("rejected_from_approved"):
                lines.append("  • 📌 مرفوض من سجل المقبولة")
            if rec.get("rejected_at"):
                lines.append(f"  • وقت: <code>{tg_html_escape(_format_iso_time(rec.get('rejected_at')))}</code>")

    verification = rec.get("verification") or {}
    if verification:
        lines.append("")
        lines.append("<b>🔍 التحقق الأولي:</b>")
        level = verification.get("level", "unknown")
        level_text = {"verified": "🟢 كامل", "partial": "🟡 جزئي",
                      "failed": "🔴 فشل", "unknown": "⚪ غير معروف"}.get(level, level)
        lines.append(f"  • المستوى: {level_text}")
        if verification.get("imap_ok") is not None:
            lines.append(f"  • IMAP: {'✅' if verification.get('imap_ok') else '❌'}")
        if verification.get("totp_ok") is not None:
            lines.append(f"  • TOTP: {'✅' if verification.get('totp_ok') else '❌'}")
        if verification.get("verified_by"):
            lines.append(f"  • بواسطة: <code>{tg_html_escape(verification.get('verified_by'))}</code>")
        if verification.get("verified_at"):
            lines.append(f"  • وقت: <code>{tg_html_escape(_format_iso_time(verification.get('verified_at')))}</code>")
        if verification.get("message"):
            lines.append(f"  • الرسالة: {tg_html_escape(verification.get('message'))}")

    verification_24h = rec.get("verification_24h") or {}
    if verification_24h:
        lines.append("")
        lines.append("<b>🔍 إعادة فحص 24 ساعة:</b>")
        level = verification_24h.get("level", "unknown")
        level_text = {"verified": "🟢 كامل", "partial": "🟡 جزئي",
                      "failed": "🔴 فشل", "unknown": "⚪ غير معروف"}.get(level, level)
        lines.append(f"  • المستوى: {level_text}")
        if verification_24h.get("verified_at"):
            lines.append(f"  • وقت: <code>{tg_html_escape(_format_iso_time(verification_24h.get('verified_at')))}</code>")
        if verification_24h.get("message"):
            lines.append(f"  • الرسالة: {tg_html_escape(verification_24h.get('message'))}")

    if rec.get("extracted"):
        lines.append("")
        lines.append("📤 <b>مستخرج:</b> ✅ نعم")

    return "\n".join(lines)


async def check_email_by_address(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data["step"] = "check_email_input"
    await query.edit_message_text(
        "🔍 <b>فحص إيميل</b>\n\n"
        "أرسل <b>إيميلاً أو عدة إيميلات</b> كنص، أو <b>ملف</b> <code>.txt</code>/<code>.csv</code>، "
        "أو الاثنين معاً (ملف مع نص في الوصف).\n"
        "مثال: <code>user@example.com</code>\n\n"
        "هذا فحص <b>سجلات البوت</b> وليس فحص تشغيل الحساب: يعرض لكل إيميل هل هو "
        "مقبول / منتظر / مرفوض / محذوف، ومن باعه.\n"
        "• إيميل واحد: تقرير مفصّل لكل سجل.\n"
        "• أكثر من إيميل أو ملف: ملخص لكل إيميل + ملف CSV للقوائم الطويلة.\n\n"
        "أو أرسل «إلغاء» للعودة.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))


async def handle_check_email_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """نص (إيميل أو عدة إيميلات). الملفات تُعالج من handle_check_email_document."""
    from telegram_bot.email_lookup import process_email_check
    await process_email_check(update, context)


# ==================== SEARCH ORDERS ====================
async def search_orders_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data["step"] = "search_orders_input"
    await query.edit_message_text(
        "🔍 <b>البحث عن طلب</b>\n\n"
        "أرسل أحد ما يلي:\n"
        "• <b>كود الطلب</b> (مثال: <code>ORD-A1B2C3</code>)\n"
        "• <b>معرف العضو</b> الرقمي\n"
        "• <b>يوزر العضو</b> مع @\n"
        "• <b>نوع الطلب</b> (tg_lion / master_balance / crypto_withdraw / store_purchase)\n"
        "• <b>اسم الدولة</b> أو <b>اسم الخدمة</b>\n\n"
        "أو أرسل «إلغاء» للعودة.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))


async def handle_search_orders_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    text = (update.message.text or "").strip()
    if text.casefold() in {"إلغاء", "الغاء", "cancel"}:
        context.user_data.pop("step", None)
        await update.message.reply_text(
            "❌ تم الإلغاء.",
            reply_markup=kb_single("🔙 لوحة المالك", "owner_panel"))
        return

    results = search_order_records(text, limit=30)
    context.user_data.pop("step", None)

    if not results:
        await update.message.reply_text(
            f"📭 <b>لا توجد نتائج</b>\n\n"
            f"🔎 البحث: <code>{tg_html_escape(text)}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_vertical([
                ("🔍 بحث جديد", "search_orders_menu"),
                ("🔙 لوحة المالك", "owner_panel"),
            ]))
        return

    await update.message.reply_text(
        f"🔍 <b>نتائج البحث</b>\n\n"
        f"🔎 البحث: <code>{tg_html_escape(text)}</code>\n"
        f"📊 عدد النتائج: <b>{len(results)}</b>\n\n"
        f"سيتم إرسال كل طلب بتفاصيله الكاملة…",
        parse_mode=ParseMode.HTML)

    for i, order in enumerate(results, 1):
        report = f"<b>━━━ نتيجة {i}/{len(results)} ━━━</b>\n\n"
        report += format_order_details_html(order)
        if len(report) > 4000:
            report = report[:3900] + "\n\n<i>… (تم اقتصاص التقرير)</i>"
        try:
            await update.message.reply_text(report, parse_mode=ParseMode.HTML)
        except Exception:
            logger.exception("Failed to send order report")
            plain = re.sub(r"<[^>]+>", "", report)
            await update.message.reply_text(plain[:4000])

    await update.message.reply_text(
        "✅ تم عرض جميع النتائج.",
        reply_markup=kb_vertical([
            ("🔍 بحث جديد", "search_orders_menu"),
            ("🔙 لوحة المالك", "owner_panel"),
        ]))


# ==================== OWNER PANEL ====================
async def owner_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data.pop("step", None)
    context.user_data.pop("store_action", None)
    context.user_data.pop("contest_build", None)
    context.user_data.pop("contest_build_step", None)
    context.user_data.pop("api_add_step", None)
    context.user_data.pop("api_add_actor", None)
    context.user_data.pop("ai_key_step", None)
    context.user_data.pop("ai_notes_step", None)
    context.user_data.pop("ai_budget_step", None)
    context.user_data.pop("mode", None)
    buttons = [
        maintenance_toggle_button(),
        ("🔗 رابط الدعم", "support_link_settings"),
        ("⭐ إعدادات شراء النجوم", "sbuyo"),
        ("👥 الإدارية", "admin_management"),
        ("🙋 التطوع للأدمن", "volunteer_settings"),
        ("📝 نص الترقي لمشرف دعوات", "invsup_ptext"),
        ("🔑 إدارة APIs", "apis_menu"),
        ("🤖 الذكاء الاصطناعي", "ai_settings"),
        ("🚫 إدارة الحظر", "bans_menu"),
        ("🚷 الأعضاء المحظورين", "pban_menu"),
        ("💰 أسعار المستويات", "set_tier_prices"),
        ("💱 أسعار ماستر/آسيا/أثير", "master_rate_settings"),
        ("🛒 حدود السحب", "withdraw_settings"),
        ("🔌 تشغيل/إيقاف طرق السحب", "wd_methods"),
        ("💎 أسعار العملات الرقمية", "cprice:list"),
        ("⏳ مدة حجز الحسابات", "hold_hours_settings"),
        ("🎁 إعدادات الهدية اليومية", "daily_gift_settings"),
        ("📋 الطلبات", "approval_requests"),
        ("🔍 البحث عن طلب", "search_orders_menu"),
        ("🎯 إدارة المسابقة", "contest_menu"),
        ("🏆 الأكثر بيعاً", "top_sellers_owner"),
        ("📹 قسم الفيديوهات", "videos_section"),
        ("🛒 المبيعات", "store_section"),
        ("📢 القنوات الإجبارية", "forced_channel"),
        ("📨 كروبات إشعارات الشراء", "purchase_channels"),
        ("📊 جميع الحسابات المقبولة", "all_accounts_section"),
        ("📈 إحصائيات المستخدمين", "owner_stats"),
        ("🔎 فحص عضو", "check_member"),
        ("🧪 فحص آدمية الأعضاء", "member_audit_start"),
        ("🕵️ خسائر الإيميلات المكررة", "dup_loss_report"),
        ("🧾 تتبع رصيد عضو", "balance_trace"),
        ("🔍 فحص إيميل", "check_email_by_address"),
               ("🔓 تحرير الإيميلات", "orel_menu"),
        ("🗑 الإيميلات المحذوفة", "deleted_emails"),
        ("🔐 فحص IMAP", "imap_check_menu"),
        ("🔗 نظام الإحالة", "referral_settings"),
        ("📣 رابط التشهير", "promo_menu"),
        ("🚀 خدمات الرشق", "smm_adm"),
        ("🌐 API مواقع الرشق", "smm_adm_pn"),
        ("🛡 حماية الإحالات والنجوم", "rg_panel"),
        ("📱 الأرقام", "numbers_browse"),
        ("🎁 إرسال هدية بالنجوم", "gft:menu"),
        ("🔑 رمز ربط بوت خارجي (Nshr)", "nshr_key_settings"),
        ("💰 خصم/منح نقاط", "points_management"),
        ("🔙 القائمة الرئيسية", "main_menu")
    ]
    maintenance_status = "مفعّل" if maintenance_is_enabled() else "متوقف"
    await query.edit_message_text(
        f"⚙️ *لوحة تحكم المالك*\n\nوضع الصيانة: *{maintenance_status}*\nاختر الإعداد الذي تريد تعديله:",
        parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))


async def toggle_maintenance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.edit_message_text("🚫 هذا الخيار للمالك فقط.")
        return
    config = load_config()
    config["maintenance_mode"] = not bool(config.get("maintenance_mode", False))
    save_config(config)
    await owner_panel(update, context)


# ==================== ACCOUNT HOLD DURATION ====================
async def hold_hours_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data.pop("mode", None)
    hours = get_leave_hold_hours()
    await query.edit_message_text(
        "⏳ <b>مدة حجز الحسابات</b>\n\n"
        f"المدة الحالية: <code>{hours}</code> ساعة\n\n"
        "هي المدة التي يُحجز فيها الحساب بعد قبوله، ثم يُفحص ويُقبل نهائياً.\n"
        "التغيير يسري على الحسابات التي تُقبل بعد الآن فقط، أما الحسابات المحجوزة حالياً فتبقى بمدتها.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical([
            ("✏️ تغيير المدة", "hold_hours_edit"),
            ("⏩ تطبيقها على الحسابات المحجوزة حالياً", "hold_hours_apply"),
            ("🔙 إعدادات المالك", "owner_panel"),
        ]))


async def hold_hours_edit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data["mode"] = "hold_hours_input"
    await query.edit_message_text(
        f"⏳ <b>تغيير مدة الحجز</b>\n\nالمدة الحالية: <code>{get_leave_hold_hours()}</code> ساعة\n\n"
        "أرسل عدد الساعات الجديد (من 1 إلى 720)، مثلاً: <code>48</code>\n\n<i>أو 'إلغاء'</i>",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 إلغاء", "hold_hours_settings"))


async def handle_hold_hours_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        context.user_data.pop("mode", None)
        return
    text = (update.message.text or "").strip()
    if text.casefold() in {"إلغاء", "الغاء", "cancel", "отмена"}:
        context.user_data.pop("mode", None)
        await update.message.reply_text("❌ تم الإلغاء.",
                                        reply_markup=kb_single("🔙 مدة الحجز", "hold_hours_settings"))
        return
    try:
        hours = int(float(text))
        if not 1 <= hours <= 720:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ أرسل رقماً صحيحاً من 1 إلى 720.")
        return
    config = load_config()
    config["leave_hold_hours"] = hours
    save_config(config)
    context.user_data.pop("mode", None)
    await update.message.reply_text(
        f"✅ تم تغيير مدة حجز الحسابات إلى <code>{hours}</code> ساعة.\n"
        "تسري على الحسابات التي تُقبل من الآن.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 مدة الحجز", "hold_hours_settings"))


# ==================== WITHDRAW METHODS ON/OFF ====================
async def withdraw_methods_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """شاشة المالك: إيقاف/إرجاع Binance Pay وماستر/آسيا/أثير."""
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    buttons = []
    lines = ["🔌 <b>تشغيل/إيقاف طرق السحب</b>", "",
             "اضغط على الطريقة لإيقافها أو إرجاعها:", ""]
    binance = CRYPTO_WITHDRAWALS.get("binance")
    if binance:
        off = is_withdraw_method_disabled("crypto", "binance")
        state = "⛔ متوقف" if off else "✅ يعمل"
        lines.append(f"{binance['emoji']} {binance['name']}: {state}")
        buttons.append((f"{binance['emoji']} {binance['name']} — {'إرجاع' if off else 'إيقاف'}",
                        "wd_toggle:crypto:binance"))
    off = is_withdraw_method_disabled("master", "all")
    state = "⛔ متوقف" if off else "✅ يعمل"
    lines.append(f"🎖️ ماستر وأرصدة: {state}")
    buttons.append((f"🎖️ ماستر — {'إرجاع' if off else 'إيقاف'}", "wd_toggle:master:all"))
    buttons.append(("🔙 إعدادات المالك", "owner_panel"))
    await query.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML,
                                  reply_markup=kb_vertical(buttons))


async def toggle_withdraw_method(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    try:
        _, kind, key = (query.data or "").split(":", 2)
    except ValueError:
        await query.answer("⚠️", show_alert=True)
        return
    valid = (kind == "crypto" and key in CRYPTO_WITHDRAWALS) or \
            (kind == "master" and key == "all")
    if not valid:
        await query.answer("⚠️", show_alert=True)
        return
    set_withdraw_method_disabled(kind, key, not is_withdraw_method_disabled(kind, key))
    await withdraw_methods_settings(update, context)


# ==================== CRYPTO PRICE SETTINGS ====================
_CRYPTO_FIELDS = {"fee": "العمولة", "min": "الحد الأدنى"}


def _crypto_price_screen():
    lines = ["💎 <b>أسعار العملات الرقمية</b>", "", "اختر ما تريد تعديله:", ""]
    buttons = []
    for key in CRYPTO_WITHDRAWALS:
        info = get_crypto_info(key)
        lines.append(f"{info['emoji']} <b>{info['name']}</b>: العمولة ${info['fee']:.2f} | "
                     f"الحد الأدنى ${info['min']:.2f}")
        buttons.append([(f"{info['emoji']} عمولة {info['name']}", f"cprice:fee:{key}"),
                        (f"حد {info['name']}", f"cprice:min:{key}")])
    buttons.append(("🔙 إعدادات المالك", "owner_panel"))
    return "\n".join(lines), kb_vertical(buttons)


async def crypto_price_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        return
    parts = (query.data or "").split(":")
    context.user_data.pop("mode", None)
    if len(parts) == 3 and parts[1] in _CRYPTO_FIELDS and parts[2] in CRYPTO_WITHDRAWALS:
        field, key = parts[1], parts[2]
        info = get_crypto_info(key)
        context.user_data["mode"] = "crypto_price_input"
        context.user_data["crypto_price_target"] = (field, key)
        await query.edit_message_text(
            f"✏️ أرسل {_CRYPTO_FIELDS[field]} الجديد لـ <b>{info['name']}</b> بالدولار.\n"
            f"القيمة الحالية: <code>{info[field]:.2f}</code>",
            parse_mode=ParseMode.HTML, reply_markup=kb_single("❌ إلغاء", "cprice:list"))
        return
    text, markup = _crypto_price_screen()
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def crypto_price_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    target = context.user_data.get("crypto_price_target")
    if not target:
        context.user_data.pop("mode", None)
        return
    field, key = target
    raw = (update.message.text or "").strip().replace("$", "").replace("٫", ".").replace(",", ".")
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    # العمولة تقبل صفراً، أما الحد الأدنى فيجب أن يكون سنتاً على الأقل
    lowest = 0 if field == "fee" else 0.01
    if not lowest <= value <= 10000:
        await update.message.reply_text(
            f"⚠️ أرسل رقماً بين {lowest} و 10000.",
            reply_markup=kb_single("❌ إلغاء", "cprice:list"))
        return
    set_crypto_price(key, field, round(value, 2))
    context.user_data.pop("mode", None)
    context.user_data.pop("crypto_price_target", None)
    text, markup = _crypto_price_screen()
    await update.message.reply_text("✅ تم الحفظ.\n\n" + text, parse_mode=ParseMode.HTML, reply_markup=markup)


# ==================== MASTER RATE SETTINGS ====================
async def master_rate_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    cfg = get_master_balance_config()
    lines = ["💱 <b>إعدادات أسعار ماستر/آسيا/أثير</b>", ""]
    for key, info in cfg.items():
        per_unit = info['price']
        min_units = MASTER_BALANCE_MIN_UNITS
        min_cost = round(min_units / info['rate'], 2)  # ✅ السعر الديناميكي
        fee_text = f"+ ${info['fee']:.2f} عمولة" if info['fee'] > 0 else "بدون عمولة"
        lines.append(f"{info['emoji']} <b>{info['name']}</b>")
        lines.append(f"   • السعر: <code>{int(info['rate'])} وحدة = $1</code>")
        lines.append(f"   • سعر الوحدة: <code>${per_unit:.8f}</code>")
        lines.append(f"   • الحد الأدنى: <code>{min_units} وحدة</code> (= ${min_cost:.2f} {fee_text})")
        lines.append(f"   • العمولة: <code>${info['fee']:.2f}</code>")
        lines.append("")
    buttons = [(f"{cfg[k]['emoji']} تعديل سعر {cfg[k]['name']}", f"master_edit_rate:{k}") for k in cfg]
    buttons.append(("🔙 إعدادات المالك", "owner_panel"))
    await query.edit_message_text("\n".join(lines), parse_mode=ParseMode.HTML,
                                  reply_markup=kb_vertical(buttons))


async def master_edit_rate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫", show_alert=True)
        return
    key = query.data.split(":", 1)[1]
    cfg = get_master_balance_config()
    info = cfg.get(key)
    if not info:
        await query.answer("⚠️", show_alert=True)
        return
    context.user_data["mode"] = f"master_rate_{key}"
    await query.edit_message_text(
        f"{info['emoji']} <b>تعديل سعر {info['name']}</b>\n\n"
        f"📌 السعر الحالي: <code>{int(info['rate'])}</code> وحدة = $1\n"
        f"📌 سعر الوحدة: <code>${info['price']:.8f}</code>\n"
        f"📌 الحد الأدنى: <code>{MASTER_BALANCE_MIN_UNITS}</code> وحدة\n\n"
        f"أرسل عدد الوحدات لكل 1 دولار (مثلاً: <code>1500</code>):\n\n"
        f"<i>أو 'إلغاء'</i>",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 إلغاء", "master_rate_settings"))


async def handle_master_rate_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """يُستدعى من text_input عند mode = master_rate_*"""
    if update.effective_user.id != OWNER_ID:
        context.user_data.pop("mode", None)
        return
    mode = context.user_data.get("mode", "")
    if not mode.startswith("master_rate_"):
        return
    key = mode.replace("master_rate_", "")
    text = update.message.text.strip()
    if text.casefold() in {"إلغاء", "الغاء", "cancel", "отмена"}:
        context.user_data.pop("mode", None)
        await update.message.reply_text("❌ تم الإلغاء.",
                                        reply_markup=kb_single("🔙 إعدادات الأسعار", "master_rate_settings"))
        return
    try:
        rate = int(float(text))
        if rate <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ أرسل رقماً صحيحاً أكبر من صفر.")
        return
    config = load_config()
    rates = config.get("master_balance_rates", {})
    if not isinstance(rates, dict):
        rates = {}
    rates[key] = rate
    config["master_balance_rates"] = rates
    save_config(config)
    context.user_data.pop("mode", None)
    per_unit = round(1.0 / rate, 8)
    # ✅ عرض الاسم الحقيقي للخدمة بدلاً من الـ key
    display_name = MASTER_BALANCE_DEFAULTS.get(key, {}).get("name", key)
    await update.message.reply_text(
        f"✅ تم تحديث سعر <b>{display_name}</b>:\n\n"
        f"💰 <code>{rate}</code> وحدة = $1\n"
        f"💵 سعر الوحدة: <code>${per_unit:.8f}</code>\n"
        f"📦 الحد الأدنى: <code>{MASTER_BALANCE_MIN_UNITS}</code> وحدة",
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 إعدادات الأسعار", "master_rate_settings"))


# ==================== WITHDRAW LIMITS ====================
def _withdraw_settings_text() -> str:
    limits = get_withdraw_limits()
    min_str = f"${limits['min']:.2f}" if limits["min"] is not None else "غير محدد"
    max_str = f"${limits['max']:.2f}" if limits["max"] is not None else "غير محدد"
    lines = ["🛒 *حدود السحب*", ""]
    lines.append(f"⬇️ *الحد الأدنى:* {min_str}")
    lines.append(f"⬆️ *الحد الأعلى:* {max_str}")
    lines.append("")
    lines.append("_إذا لم تُحدَّد حدود، سيُسمح بأي كمية._")
    lines.append("_إذا حُدِّد أحدهما فقط، سيُطبق هو فقط._")
    return "\n".join(lines)


async def withdraw_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    limits = get_withdraw_limits()
    buttons = [
        ("⬇️ تعديل الحد الأدنى", "withdraw_set_min"),
        ("⬆️ تعديل الحد الأعلى", "withdraw_set_max"),
        ("🗑️ إلغاء كلا الحدين", "withdraw_clear_limits"),
        ("🔙 إعدادات المالك", "owner_panel"),
    ]
    await query.edit_message_text(_withdraw_settings_text(), parse_mode=ParseMode.MARKDOWN,
                                  reply_markup=kb_vertical(buttons))


async def withdraw_set_min(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫", show_alert=True)
        return
    context.user_data["mode"] = "withdraw_set_min"
    limits = get_withdraw_limits()
    current = f"${limits['min']:.2f}" if limits["min"] is not None else "غير محدد"
    await query.edit_message_text(
        f"⬇️ *تعديل الحد الأدنى*\n\n"
        f"📌 الحالي: {current}\n\n"
        f"أرسل الحد الأدنى بالدولار (مثال: `1` أو `0.5`):\n\n"
        f"<i>أو 'حذف' لإزالة الحد، أو 'إلغاء' للعودة.</i>",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_single("🔙 إلغاء", "withdraw_settings"))


async def withdraw_set_max(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫", show_alert=True)
        return
    context.user_data["mode"] = "withdraw_set_max"
    limits = get_withdraw_limits()
    current = f"${limits['max']:.2f}" if limits["max"] is not None else "غير محدد"
    await query.edit_message_text(
        f"⬆️ *تعديل الحد الأعلى*\n\n"
        f"📌 الحالي: {current}\n\n"
        f"أرسل الحد الأعلى بالدولار (مثال: `50` أو `100`):\n\n"
        f"<i>أو 'حذف' لإزالة الحد، أو 'إلغاء' للعودة.</i>",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_single("🔙 إلغاء", "withdraw_settings"))


async def withdraw_clear_limits(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫", show_alert=True)
        return
    config = load_config()
    config.pop("withdraw_min", None)
    config.pop("withdraw_max", None)
    save_config(config)
    await query.answer("✅ تم إلغاء كلا الحدين.", show_alert=True)
    await withdraw_settings(update, context)


async def handle_withdraw_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        context.user_data.pop("mode", None)
        return
    text = update.message.text.strip()
    mode = context.user_data.get("mode")

    if text.casefold() in {"إلغاء", "الغاء", "cancel", "отмена"}:
        context.user_data.pop("mode", None)
        await update.message.reply_text("❌ تم الإلغاء.",
                                        reply_markup=kb_single("🔙 حدود السحب", "withdraw_settings"))
        return

    if text.casefold() in {"حذف", "مسح", "delete", "remove"}:
        config = load_config()
        if mode == "withdraw_set_min":
            config.pop("withdraw_min", None)
        elif mode == "withdraw_set_max":
            config.pop("withdraw_max", None)
        save_config(config)
        context.user_data.pop("mode", None)
        await update.message.reply_text(
            "✅ تم إزالة الحد.",
            reply_markup=kb_single("🔙 حدود السحب", "withdraw_settings"))
        return

    try:
        value = float(text)
        if value < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ أرسل رقماً صحيحاً (مثال: `5` أو `2.5`).")
        return

    limits = get_withdraw_limits()
    if mode == "withdraw_set_min":
        if limits["max"] is not None and value > limits["max"]:
            await update.message.reply_text(
                f"⚠️ الحد الأدنى يجب أن يكون أقل من أو يساوي الحد الأعلى الحالي (${limits['max']:.2f}).")
            return
    elif mode == "withdraw_set_max":
        if limits["min"] is not None and value < limits["min"]:
            await update.message.reply_text(
                f"⚠️ الحد الأعلى يجب أن يكون أكبر من أو يساوي الحد الأدنى الحالي (${limits['min']:.2f}).")
            return

    config = load_config()
    if mode == "withdraw_set_min":
        config["withdraw_min"] = round(value, 2)
        label = "الحد الأدنى"
    else:
        config["withdraw_max"] = round(value, 2)
        label = "الحد الأعلى"
    save_config(config)
    context.user_data.pop("mode", None)
    await update.message.reply_text(
        f"✅ تم تعيين {label}: ${value:.2f}",
        reply_markup=kb_single("🔙 حدود السحب", "withdraw_settings"))


# ==================== DAILY GIFT SETTINGS ====================
def _daily_gift_settings_text() -> str:
    gift = get_daily_gift_config()
    status = "🟢 مفعلة" if gift["enabled"] else "🔴 معطلة"
    lines = ["🎁 *إعدادات الهدية اليومية*", ""]
    lines.append(f"📌 *الحالة:* {status}")
    lines.append(f"📧 *عدد الإيميلات المطلوبة:* `{gift['emails_required']}`")
    lines.append(f"💰 *المكافأة:* `${gift['reward']:.2f}`")
    lines.append("")
    lines.append("_يُحتسب التقدم عند تحرير نقاط الإيميل للعضو_")
    lines.append("_ويتجدد العداد تلقائياً عند منتصف ليل العراق (UTC+3)._")
    if gift["enabled"]:
        progress_ok = gift["emails_required"] > 0 and gift["reward"] > 0
        if not progress_ok:
            lines.append("")
            lines.append("⚠️ *تنبيه: الهدية مفعلة لكن الإعدادات غير مكتملة. لن تعمل حتى تضبط العدد والمكافأة.*")
    return "\n".join(lines)


async def daily_gift_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    gift = get_daily_gift_config()
    toggle_label = "🛑 تعطيل الهدية" if gift["enabled"] else "✅ تفعيل الهدية"
    buttons = [
        (toggle_label, "daily_gift_toggle"),
        ("📧 تعديل عدد الإيميلات المطلوبة", "daily_gift_set_emails"),
        ("💰 تعديل المكافأة", "daily_gift_set_reward"),
        ("📊 إحصائية الهدية اليومية", "daily_gift_stats"),
        ("🔙 إعدادات المالك", "owner_panel"),
    ]
    await query.edit_message_text(_daily_gift_settings_text(), parse_mode=ParseMode.MARKDOWN,
                                  reply_markup=kb_vertical(buttons))


# ==================== DAILY GIFT STATS ====================
def _gift_user_label(uid, ud: dict) -> str:
    name = username = ""
    for coll in ("approved_accounts", "pending_requests", "rejected_requests"):
        for rec in ud.get(coll, []) or []:
            name = name or str(rec.get("user_name") or "")
            username = username or str(rec.get("user_username") or "")
        if name and username:
            break
    label = f"<code>{uid}</code>"
    if name:
        label += f" {tg_html_escape(name[:24])}"
    if username and username.lower() not in ("none", "unknown"):
        label += f" @{tg_html_escape(username.lstrip('@'))}"
    return label


def collect_daily_gift_stats() -> dict:
    """يجمع من كل المستخدمين: من استلم هدية اليوم، ومن هو في طريقه إليها، وإجمالي كل الأيام."""
    gift = get_daily_gift_config()
    today = get_iraq_date_str()
    stats = {"gift": gift, "today": today, "claimed": [], "progress": [],
             "all_time_count": 0, "all_time_amount": 0.0, "days": {}}
    for uid, ud in load_json_readonly(USERS_DB).items():
        if not isinstance(ud, dict):
            continue
        for h in ud.get("daily_gift_history") or []:
            try:
                amt = float(h.get("amount", 0) or 0)
            except (TypeError, ValueError):
                continue
            stats["all_time_count"] += 1
            stats["all_time_amount"] += amt
            day = stats["days"].setdefault(str(h.get("date")), [0, 0.0])
            day[0] += 1
            day[1] += amt
        pr = ud.get("daily_gift_progress") or {}
        if not isinstance(pr, dict) or pr.get("date") != today:
            continue
        count = int(pr.get("count", 0) or 0)
        if pr.get("claimed"):
            try:
                amt = float(pr.get("claimed_amount") or gift["reward"])
            except (TypeError, ValueError):
                amt = gift["reward"]
            stats["claimed"].append((str(pr.get("claimed_at") or ""), uid, ud, amt))
        elif count > 0:
            stats["progress"].append((count, uid, ud))
    stats["claimed"].sort(key=lambda x: x[0], reverse=True)
    stats["progress"].sort(key=lambda x: x[0], reverse=True)
    return stats


async def daily_gift_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    try:
        st = collect_daily_gift_stats()
        gift = st["gift"]
        required = gift["emails_required"]
        paid_today = sum(c[3] for c in st["claimed"])
        lines = ["📊 <b>إحصائية الهدية اليومية</b>",
                 f"📅 اليوم (توقيت العراق): <code>{st['today']}</code>",
                 f"📌 الحالة: {'🟢 مفعلة' if gift['enabled'] else '🔴 معطلة'}"
                 f" — المطلوب <b>{required}</b> إيميل، المكافأة <b>${gift['reward']:.2f}</b>",
                 "",
                 f"🎁 <b>استلموا هدية اليوم:</b> {len(st['claimed'])} عضو (إجمالي ${paid_today:.2f})"]
        limit = 25
        for _, uid, ud, amt in st["claimed"][:limit]:
            lines.append(f"  ✅ {_gift_user_label(uid, ud)} — ${amt:.2f}")
        if len(st["claimed"]) > limit:
            lines.append(f"  … و{len(st['claimed']) - limit} آخرين")
        lines += ["", f"⏳ <b>في الطريق للهدية (لم يكملوا بعد):</b> {len(st['progress'])} عضو"]
        for count, uid, ud in st["progress"][:limit]:
            left = max(0, required - count)
            lines.append(f"  🔸 {_gift_user_label(uid, ud)} — {count}/{required} (باقي {left})")
        if len(st["progress"]) > limit:
            lines.append(f"  … و{len(st['progress']) - limit} آخرين")
        lines += ["", f"📈 <b>الإجمالي منذ تفعيل السجل:</b> {st['all_time_count']} هدية — ${st['all_time_amount']:.2f}"]
        recent = sorted(st["days"].items(), reverse=True)[:7]
        for day, (n, amt) in recent:
            lines.append(f"  • {day}: {n} هدية (${amt:.2f})")
        text = "\n".join(lines)
        if len(text) > 4000:
            text = text[:3990] + "\n…"
        buttons = [("🔄 تحديث", "daily_gift_stats"), ("🔙 إعدادات الهدية", "daily_gift_settings")]
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))
    except Exception as exc:
        if "not modified" in str(exc).lower():
            return
        logger.exception("daily_gift_stats failed")
        await query.message.reply_text(f"⚠️ تعذر عرض الإحصائية: {exc}")


async def daily_gift_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫", show_alert=True)
        return
    config = load_config()
    gift = config.get("daily_gift", {})
    if not isinstance(gift, dict):
        gift = {}
    gift["enabled"] = not bool(gift.get("enabled", False))
    gift.setdefault("emails_required", 0)
    gift.setdefault("reward", 0.0)
    config["daily_gift"] = gift
    save_config(config)
    await query.answer(
        "✅ تم تفعيل الهدية." if gift["enabled"] else "🛑 تم تعطيل الهدية.",
        show_alert=True)
    await daily_gift_settings(update, context)


async def daily_gift_set_emails(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫", show_alert=True)
        return
    context.user_data["mode"] = "daily_gift_set_emails"
    gift = get_daily_gift_config()
    await query.edit_message_text(
        f"📧 *عدد الإيميلات المطلوبة*\n\n"
        f"📌 الحالي: `{gift['emails_required']}`\n\n"
        f"أرسل العدد (مثال: `3`):\n\n"
        f"<i>أو 'إلغاء' للعودة.</i>",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_single("🔙 إلغاء", "daily_gift_settings"))


async def daily_gift_set_reward(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫", show_alert=True)
        return
    context.user_data["mode"] = "daily_gift_set_reward"
    gift = get_daily_gift_config()
    await query.edit_message_text(
        f"💰 *مكافأة الهدية*\n\n"
        f"📌 الحالية: `${gift['reward']:.2f}`\n\n"
        f"أرسل المكافأة بالدولار (مثال: `4` أو `2.5`):\n\n"
        f"<i>أو 'إلغاء' للعودة.</i>",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_single("🔙 إلغاء", "daily_gift_settings"))


async def handle_daily_gift_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        context.user_data.pop("mode", None)
        return
    text = update.message.text.strip()
    mode = context.user_data.get("mode")

    if text.casefold() in {"إلغاء", "الغاء", "cancel", "отмена"}:
        context.user_data.pop("mode", None)
        await update.message.reply_text("❌ تم الإلغاء.",
                                        reply_markup=kb_single("🔙 إعدادات الهدية", "daily_gift_settings"))
        return

    try:
        value = int(text) if mode == "daily_gift_set_emails" else float(text)
        if value <= 0:
            raise ValueError
    except ValueError:
        label = "عدداً صحيحاً" if mode == "daily_gift_set_emails" else "رقماً"
        await update.message.reply_text(f"⚠️ أرسل {label} أكبر من صفر.")
        return

    config = load_config()
    gift = config.get("daily_gift", {})
    if not isinstance(gift, dict):
        gift = {}
    if mode == "daily_gift_set_emails":
        gift["emails_required"] = int(value)
        gift.setdefault("reward", 0.0)
        gift.setdefault("enabled", False)
        label = "عدد الإيميلات المطلوبة"
        display = f"{int(value)}"
    else:
        gift["reward"] = round(value, 2)
        gift.setdefault("emails_required", 0)
        gift.setdefault("enabled", False)
        label = "المكافأة"
        display = f"${value:.2f}"
    config["daily_gift"] = gift
    save_config(config)
    context.user_data.pop("mode", None)
    await update.message.reply_text(
        f"✅ تم تعيين {label}: {display}",
        reply_markup=kb_single("🔙 إعدادات الهدية", "daily_gift_settings"))


# ==================== SUPPORT LINK ====================
async def support_link_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.edit_message_text("🚫 هذا الخيار للمالك فقط.")
        return
    context.user_data["step"] = "support_link_input"
    current_link = normalize_support_link(load_config().get("support_link")) or "غير مضبوط"
    await query.edit_message_text(
        "🔗 إعداد رابط الدعم\n\n"
        f"الرابط الحالي: {current_link}\n\n"
        "أرسل رابطاً يبدأ بـ https://، أو أرسل «حذف» لإزالته.",
        reply_markup=kb_single("❌ إلغاء", "support_link_cancel"))


async def handle_support_link_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        context.user_data.pop("step", None)
        return
    text = update.message.text.strip()
    if text.casefold() in {"حذف", "مسح", "delete", "remove"}:
        config = load_config()
        config.pop("support_link", None)
        save_config(config)
        context.user_data.pop("step", None)
        await update.message.reply_text(
            "✅ تم حذف رابط الدعم.",
            reply_markup=kb_single("⚙️ لوحة المالك", "owner_panel"))
        return
    support_link = normalize_support_link(text)
    if not support_link:
        await update.message.reply_text(
            "⚠️ الرابط غير صالح. أرسل رابط HTTPS صحيحاً، مثل https://t.me/your_support.")
        return
    config = load_config()
    config["support_link"] = support_link
    save_config(config)
    context.user_data.pop("step", None)
    await update.message.reply_text(
        "✅ تم حفظ رابط الدعم وسيظهر للأعضاء في القائمة الرئيسية.",
        reply_markup=kb_single("⚙️ لوحة المالك", "owner_panel"))


async def cancel_support_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        await update.callback_query.edit_message_text("🚫 هذا الخيار للمالك فقط.")
        return
    context.user_data.pop("step", None)
    await owner_panel(update, context)


# ==================== NSHR PARTNER KEY (بلا أي متغير بيئة) ====================
async def nshr_key_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data["step"] = "nshr_key_input"
    current = str(load_config().get("nshr_partner_key") or "").strip()
    shown = f"`{current}`" if current else "غير مضبوط"
    await query.edit_message_text(
        "🔑 *رمز ربط بوت خارجي (Nshr)*\n\n"
        f"الرمز الحالي: {shown}\n\n"
        "هذا الرمز يستخدمه بوت نشر (Nshr) للاتصال بنقطة `/partner/external-sessions` "
        "في هذا البوت وسحب الأرقام الجاهزة منه تلقائيًا.\n\n"
        "أرسل رمزًا جديدًا (6 خانات فأكثر، أي نص تختاره)، أو أرسل «حذف» لإزالته.",
        parse_mode=ParseMode.MARKDOWN, reply_markup=kb_single("❌ إلغاء", "nshr_key_cancel"))


async def handle_nshr_key_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        context.user_data.pop("step", None)
        return
    text = update.message.text.strip()
    if text.casefold() in {"حذف", "مسح", "delete", "remove"}:
        config = load_config()
        config.pop("nshr_partner_key", None)
        save_config(config)
        context.user_data.pop("step", None)
        await update.message.reply_text(
            "✅ تم حذف رمز الربط. لن يستطيع بوت نشر السحب من هذا البوت حتى تضبط رمزًا جديدًا.",
            reply_markup=kb_single("⚙️ لوحة المالك", "owner_panel"))
        return
    key = re.sub(r"\s+", "", text)
    if len(key) < 6:
        await update.message.reply_text(
            "⚠️ الرمز قصير جدًا. أرسل رمزًا من 6 خانات على الأقل.",
            reply_markup=kb_single("❌ إلغاء", "nshr_key_cancel"))
        return
    config = load_config()
    config["nshr_partner_key"] = key
    save_config(config)
    context.user_data.pop("step", None)
    await update.message.reply_text(
        f"✅ تم حفظ رمز الربط: `{key}`\n\n"
        "استخدم نفس هذا الرمز في بوت نشر: «🔑 رمز ربط بوت الإيميلات».",
        parse_mode=ParseMode.MARKDOWN, reply_markup=kb_single("⚙️ لوحة المالك", "owner_panel"))


async def cancel_nshr_key(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        await update.callback_query.edit_message_text("🚫 هذا الخيار للمالك فقط.")
        return
    context.user_data.pop("step", None)
    await owner_panel(update, context)


# ==================== APIS MANAGEMENT ====================
def _api_status_icon(status):
    return {"active": "🟢", "exhausted": "🟡", "invalid": "🔴"}.get(status, "⚪")


def _format_api_key(api_key):
    if not api_key:
        return "---"
    if len(api_key) <= 12:
        return api_key
    return f"{api_key[:6]}...{api_key[-6:]}"


def _count_non_exhausted(apis) -> int:
    """يحسب فقط الـ APIs غير المستنفدة (النشطة)."""
    return sum(1 for a in apis if a.get("status") == "active")


def _apis_menu_text() -> str:
    apis = get_api_list()
    active = [a for a in apis if a.get("status") == "active"]
    exhausted = [a for a in apis if a.get("status") == "exhausted"]
    invalid = [a for a in apis if a.get("status") == "invalid"]
    total_remaining = sum(max(0, int(a.get("limit", 0)) - int(a.get("used", 0))) for a in active)
    lines = ["🔑 *إدارة APIs*", ""]
    lines.append(f"📊 *الإجمالي:* `{len(apis)}`")
    lines.append(f"🎯 *غير المستنفدة:* `{len(active)}` / `{MAX_APIS_TOTAL}`")
    lines.append(f"🟢 *نشطة:* `{len(active)}`")
    lines.append(f"🟡 *مستنفدة:* `{len(exhausted)}`")
    lines.append(f"🔴 *معطلة:* `{len(invalid)}`")
    lines.append(f"🔢 *إجمالي المتبقي في النشطة:* `{total_remaining}` استعمال")
    lines.append("")
    lines.append(f"💰 *مكافأة إضافة API صالح:* `${API_ADD_BONUS:.2f}`")
    lines.append(f"📅 *الحد اليومي لكل أدمن:* `{MAX_APIS_PER_DAY_PER_ADMIN}`")
    lines.append(f"📊 *حد التحذير:* `{API_WARNING_THRESHOLD}` استعمال متبقٍ")
    if active:
        lines.append("")
        lines.append("*APIs النشطة (مختصر):*")
        for idx, api in enumerate(active, 1):
            used = int(api.get("used", 0))
            limit = int(api.get("limit", 0))
            remaining = max(0, limit - used)
            lines.append(f"  {idx}. `{_format_api_key(api.get('api_key',''))}` — متبقي: `{remaining}`/{limit}")
    return "\n".join(lines)


async def apis_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    actor = update.effective_user
    if actor.id != OWNER_ID and not is_admin(actor.id):
        await query.answer("🚫", show_alert=True)
        return
    apis = get_api_list()
    buttons = []
    if _count_non_exhausted(apis) < MAX_APIS_TOTAL:
        buttons.append(("➕ إضافة API جديد", "api_add_start"))
    else:
        buttons.append(("⚠️ العدد وصل للحد الأقصى (3000)", "noop"))
    if apis:
        buttons.append((f"📋 عرض تفاصيل {len(apis)} API", "apis_list_details"))
    if actor.id == OWNER_ID:
        buttons.append(("🔙 إعدادات المالك", "owner_panel"))
    else:
        buttons.append(("🔙 الإدارية", "admin_panel"))
    await query.edit_message_text(_apis_menu_text(), parse_mode=ParseMode.MARKDOWN,
                                  reply_markup=kb_vertical(buttons))


async def show_api_details(update: Update, context: ContextTypes.DEFAULT_TYPE, api_id=None):
    query = update.callback_query
    apis = get_api_list()
    if not apis:
        await query.edit_message_text(
            "📭 لا توجد APIs مضافة بعد.",
            reply_markup=kb_single("🔙 APIs", "apis_menu"))
        return

    if api_id:
        api = next((a for a in apis if a.get("id") == api_id), None)
        if not api:
            await query.answer("⚠️ API غير موجود.", show_alert=True)
            return
        used = int(api.get("used", 0))
        limit = int(api.get("limit", 0))
        remaining = max(0, limit - used)
        status = api.get("status", "unknown")
        status_text = {"active": "🟢 نشط", "exhausted": "🟡 مستنفد", "invalid": "🔴 معطل"}.get(status, status)
        created_at = _format_iso_time(api.get("created_at")) or "—"
        last_used = _format_iso_time(api.get("last_used_at")) or "لم يُستخدم بعد"
        created_by = api.get("created_by", "—")
        created_by_username = api.get("created_by_username", "")
        created_by_name = api.get("created_by_name", "")

        if str(created_by) == str(OWNER_ID):
            creator = "👑 المالك"
        else:
            creator = f"🛠 أدمن <code>{created_by}</code>"
            if created_by_name:
                creator += f"\n     • الاسم: {tg_html_escape(created_by_name)}"
            if created_by_username:
                creator += f"\n     • اليوزر: @{tg_html_escape(created_by_username)}"

        percent = (used / limit * 100) if limit else 0
        text = (
            f"🔑 <b>تفاصيل API</b>\n\n"
            f"🔐 <b>المفتاح:</b> <code>{_format_api_key(api.get('api_key', ''))}</code>\n"
            f"📊 <b>الحالة:</b> {status_text}\n\n"
            f"━━━━━━━━━━━━━━\n"
            f"📈 <b>الاستعمال:</b>\n"
            f"  • مستخدم: <code>{used}</code>\n"
            f"  • الحد: <code>{limit}</code>\n"
            f"  • <b>متبقي: <code>{remaining}</code></b>\n"
            f"  • النسبة: <code>{percent:.1f}%</code>\n\n"
            f"━━━━━━━━━━━━━━\n"
            f"🕐 <b>التواريخ:</b>\n"
            f"  • أُضيف: <code>{created_at}</code>\n"
            f"  • آخر استعمال: <code>{last_used}</code>\n\n"
            f"━━━━━━━━━━━━━━\n"
            f"👤 <b>أضيف بواسطة:</b>\n  {creator}"
        )

        current_page = context.user_data.get("apis_page", 0)
        buttons = []
        if update.effective_user.id == OWNER_ID:
            buttons.append(("🗑️ حذف هذا API", f"api_delete:{api_id}"))
        buttons.append(("🔙 قائمة APIs", f"apis_details_page:{current_page}"))
        buttons.append(("🔙 APIs", "apis_menu"))
        await query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))
        return

    page = context.user_data.get("apis_page", 0)
    page_size = 5
    total = len(apis)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = max(0, min(page, total_pages - 1))
    context.user_data["apis_page"] = page
    start = page * page_size
    page_apis = apis[start:start + page_size]

    lines = [f"📋 <b>تفاصيل جميع APIs</b> — صفحة {page+1}/{total_pages}\n"]
    for idx, api in enumerate(page_apis, start + 1):
        used = int(api.get("used", 0))
        limit = int(api.get("limit", 0))
        remaining = max(0, limit - used)
        status_icon = _api_status_icon(api.get("status", ""))
        created = _format_iso_time(api.get("created_at")) or "—"
        created_by = api.get("created_by", "—")
        if str(created_by) == str(OWNER_ID):
            creator_short = "👑 المالك"
        else:
            uname = api.get("created_by_username", "")
            creator_short = f"🛠 {created_by}" + (f" (@{uname})" if uname else "")
        lines.append(
            f"{start+idx}. {status_icon} <code>{_format_api_key(api.get('api_key', ''))}</code>\n"
            f"    • متبقي: <code>{remaining}</code>/<code>{limit}</code>\n"
            f"    • أُضيف: <code>{created}</code>\n"
            f"    • بواسطة: {creator_short}\n"
        )

    buttons = []
    for api in page_apis:
        short = _format_api_key(api.get("api_key", ""))
        status_icon = _api_status_icon(api.get("status", ""))
        buttons.append((f"{status_icon} {short}", f"api_view:{api.get('id')}"))

    nav = []
    if page > 0:
        nav.append(("⬅️ السابق", f"apis_details_page:{page-1}"))
    if page < total_pages - 1:
        nav.append(("التالي ➡️", f"apis_details_page:{page+1}"))
    if len(nav) > 1:
        buttons.append(nav)
    elif nav:
        buttons.append(nav[0])

    buttons.append(("🔙 APIs", "apis_menu"))
    await query.edit_message_text(
        "\n".join(lines), parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical(buttons))


async def api_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    actor = update.effective_user
    if actor.id != OWNER_ID and not is_admin(actor.id):
        await query.answer("🚫", show_alert=True)
        return
    apis = get_api_list()
    if _count_non_exhausted(apis) >= MAX_APIS_TOTAL:
        await query.answer("⚠️ العدد وصل للحد الأقصى.", show_alert=True)
        return
    if actor.id != OWNER_ID:
        today_count = count_admin_api_additions_today(actor.id)
        if today_count >= MAX_APIS_PER_DAY_PER_ADMIN:
            await query.answer(
                f"⚠️ وصلت للحد اليومي ({MAX_APIS_PER_DAY_PER_ADMIN} APIs/يوم).",
                show_alert=True)
            return
    context.user_data["api_add_step"] = "key"
    context.user_data["api_add_actor"] = actor.id
    await query.edit_message_text(
        "🔑 *إضافة API جديد*\n\n"
        "📌 أرسل مفتاح API الخاص بـ AbstractAPI.\n\n"
        "💡 سيتحقق البوت من صحة المفتاح **ويكتشف الحصة تلقائياً** من المزوّد.\n"
        "لا حاجة لإدخال الحد يدوياً.\n\n"
        "<i>أو 'إلغاء' للعودة</i>",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_single("🔙 إلغاء", "apis_menu"))


async def handle_api_key_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    actor = update.effective_user
    actor_id = context.user_data.get("api_add_actor")
    if actor.id != actor_id:
        return
    if actor.id != OWNER_ID and not is_admin(actor.id):
        return
    text = update.message.text.strip()
    if text.casefold() in {"إلغاء", "الغاء", "cancel", "отмена"}:
        context.user_data.pop("api_add_step", None)
        context.user_data.pop("api_add_actor", None)
        await update.message.reply_text("❌ تم الإلغاء.",
                                        reply_markup=kb_single("🔙 APIs", "apis_menu"))
        return

    existing = {a.get("api_key") for a in get_api_list()}
    if text in existing:
        await update.message.reply_text(
            "⚠️ هذا المفتاح مُضاف مسبقاً. أرسل مفتاحاً جديداً.",
            reply_markup=kb_single("🔙 إلغاء", "apis_menu"))
        return

    status_msg = await update.message.reply_text("🔍 جاري التحقق من المفتاح واكتشاف الحصة...")
    result = await asyncio.to_thread(test_api_key_sync, text)

    if not result["ok"]:
        try:
            await status_msg.edit_text(
                f"❌ *فشل التحقق*\n\n`{result['message']}`\n\n"
                "📌 تأكد من صحة المفتاح ثم أعد الإرسال.",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=kb_single("🔙 إلغاء", "apis_menu"))
        except Exception:
            pass
        return

    apis = get_api_list()
    now_iso = datetime.now(timezone.utc).isoformat()
    new_api = {
        "id": secrets.token_hex(8),
        "api_key": text,
        "limit": int(result["limit"]),
        "used": int(result["used"]),
        "status": result["status"],
        "created_at": now_iso,
        "created_by": actor.id,
        "created_by_username": actor.username or "",
        "created_by_name": actor.full_name or "",
    }
    apis.append(new_api)
    save_api_list(apis)

    bonus_msg = ""
    if actor.id != OWNER_ID:
        record_admin_api_addition(actor.id)
        actor_data = get_user(actor.id)
        actor_data["balance"] = signed_money(float(actor_data.get("balance", 0.0)) + API_ADD_BONUS)
        actor_data["total_credited_balance"] = clamp_money(
            float(actor_data.get("total_credited_balance", 0.0)) + API_ADD_BONUS)
        add_transaction(actor_data, "credit", API_ADD_BONUS, "مكافأة إضافة API صالح")
        save_user(actor.id, actor_data)
        bonus_msg = f"\n\n💰 *تم إضافة `${API_ADD_BONUS:.2f}` إلى رصيدك.*"

    for k in ("api_add_step", "api_add_actor", "api_add_key"):
        context.user_data.pop(k, None)

    used = int(result["used"])
    limit = int(result["limit"])
    remaining = max(0, limit - used)
    status_display = "🟢 نشط" if result["status"] == "active" else "🟡 مستنفد"

    try:
        await status_msg.edit_text(
            f"✅ *تمت إضافة API بنجاح!*\n\n"
            f"🔑 المفتاح: `...{text[-8:]}`\n"
            f"📊 {result['message']}\n"
            f"📈 الحد: `{limit}`\n"
            f"🔢 متبقي: `{remaining}`\n"
            f"📌 الحالة: {status_display}{bonus_msg}",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=kb_single("🔙 APIs", "apis_menu"))
    except Exception:
        pass

    if actor.id != OWNER_ID:
        try:
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=(f"🔑 *API جديد أُضيف من الأدمن*\n\n"
                      f"👤 `{actor.id}` (@{actor.username or 'لا يوجد'})\n"
                      f"📊 الحد المكتشف: `{limit}`\n"
                      f"🔢 متبقي: `{remaining}`\n"
                      f"💰 مكافأة الأدمن: `${API_ADD_BONUS:.2f}`"),
                parse_mode=ParseMode.MARKDOWN)
        except Exception:
            pass


async def api_delete_execute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    try:
        api_id = query.data.split(":", 1)[1]
    except (ValueError, IndexError):
        await query.answer("⚠️", show_alert=True)
        return
    apis = [a for a in get_api_list() if a.get("id") != api_id]
    save_api_list(apis)
    await query.answer("✅ تم حذف API.")
    await apis_menu(update, context)


# ==================== BANS & RESTRICTIONS MANAGEMENT ====================
async def bans_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    try:
        banned = get_banned_users()
    except Exception:
        logger.exception("Failed to load banned users")
        banned = []

    # نستخدم HTML بدل Markdown: الأسماء واسم المستخدم قد تحتوي على _ أو * أو `
    # فيفشل تحليل Markdown ولا تظهر القائمة إطلاقاً.
    if not banned:
        text = "✅ <b>لا يوجد أعضاء محظورون أو مقيدون حالياً.</b>"
        markup = kb_single("🔙 إعدادات المالك", "owner_panel")
    else:
        lines = [f"🚫 <b>الأعضاء المحظورون/المقيدون:</b> {len(banned)}", ""]
        buttons = []
        for idx, b in enumerate(banned[:15], 1):
            kind_icon = "🔴" if b["kind"] == "ban" else "🟠"
            kind_label = "حظر" if b["kind"] == "ban" else "تقييد"
            until_display = _format_iso_time(b["until"]) or "—"
            name = b.get("name") or "غير معروف"
            username = b.get("username") or "لا يوجد"
            lines.append(
                f"{idx}. {kind_icon} <code>{b['user_id']}</code> — {tg_html_escape(name)} "
                f"(@{tg_html_escape(username)})\n"
                f"   ⏳ {kind_label} حتى: {tg_html_escape(until_display)}\n")
            buttons.append((f"✅ إزالة القيد عن {b['user_id']}",
                            f"unban_member:{b['user_id']}"))
        if len(banned) > 15:
            lines.append(f"… و{len(banned) - 15} آخرين (تظهر أول 15 فقط).")
        buttons.append(("🔙 إعدادات المالك", "owner_panel"))
        text = "\n".join(lines)
        markup = kb_vertical(buttons)

    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
    except Exception as exc:
        if "Message is not modified" in str(exc):
            return
        logger.exception("Failed to edit bans menu")
        # احتياطي: أرسل القائمة كرسالة جديدة بدل الصمت.
        try:
            await context.bot.send_message(
                chat_id=update.effective_user.id, text=text,
                parse_mode=ParseMode.HTML, reply_markup=markup)
        except Exception:
            logger.exception("Failed to send bans menu fallback")


async def unban_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    try:
        user_id = int(query.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await query.answer("⚠️", show_alert=True)
        return
    try:
        changed = clear_user_restriction(user_id)
    except Exception:
        logger.exception("Failed to clear restriction for user %s", user_id)
        await query.answer("⚠️ فشل إزالة القيد. حاول مجدداً.", show_alert=True)
        return
    if changed:
        try:
            await query.answer(f"✅ تم إزالة القيد عن {user_id}")
        except Exception:
            # الراوتر أجاب على الضغطة مسبقاً؛ لا نوقف العملية بسبب فشل الإشعار.
            pass
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text="✅ *تم إزالة القيد/الحظر عن حسابك.*\n\nيمكنك الآن إرسال الإيميلات والسحب مجدداً.",
                parse_mode=ParseMode.MARKDOWN)
        except Exception:
            pass
    else:
        await query.answer("ℹ️ لم يكن هناك قيد أصلاً.", show_alert=True)
    try:
        await bans_menu(update, context)
    except Exception:
        logger.exception("Failed to refresh bans menu")


# ==================== OWNER RECOMPLETE REJECTED ====================
async def owner_recomplete_rejected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """إعادة إيميل مرفوض إلى قائمة الانتظار للإكمال من جديد."""
    query = update.callback_query
    actor_id = update.effective_user.id
    if not is_admin_or_owner(actor_id):
        await query.answer("🚫", show_alert=True)
        return
    try:
        parts = query.data.split(":")
        target_uid = int(parts[1])
        index = int(parts[2])
    except (IndexError, ValueError):
        await query.answer("⚠️", show_alert=True)
        return
    user_data = get_user(target_uid)
    rejected_list = user_data.get("rejected_requests", [])
    if index >= len(rejected_list):
        await query.answer("⚠️ السجل غير موجود.", show_alert=True)
        return
    request = rejected_list[index]
    if request.get("imap_auto_rejected"):
        await query.answer("🚫 لا يمكن إعادة إكمال حساب فشل IMAP.", show_alert=True)
        return
    new_request = dict(request)
    for key in ("reject_reason", "reject_reason_text", "rejected_by",
                "rejected_by_name", "rejected_by_username", "rejected_at",
                "rejected_from_approved"):
        new_request.pop(key, None)
    new_request["rejected_by_admins"] = []
    new_request["recompleted_at"] = datetime.now(timezone.utc).isoformat()
    new_request["recompleted_by"] = actor_id
    user_data["pending_requests"].append(new_request)
    amount = float(new_request.get("amount", 0.0))
    user_data["pending_balance"] = clamp_money(
        float(user_data.get("pending_balance", 0.0)) + amount)
    rejected_list.pop(index)
    user_data["rejected_requests"] = rejected_list
    email = normalize_email(new_request.get("email", ""))
    user_data["rejected_emails"] = [
        e for e in user_data.get("rejected_emails", [])
        if normalize_email(e) != email]
    save_user(target_uid, user_data)
    record_admin_activity(actor_id, "recomplete")
    await query.answer("✅ تم إرجاع الإيميل للطلبات المعلقة.", show_alert=True)
    try:
        await context.bot.send_message(
            chat_id=target_uid,
            text=(f"🔄 <b>تمت إعادة طلبك للمراجعة</b>\n\n"
                  f"📧 <code>{tg_html_escape(new_request.get('email', ''))}</code>\n\n"
                  f"<i>سيتم مراجعة حسابك من جديد من قبل الإدارة.</i>"),
            parse_mode=ParseMode.HTML)
    except Exception:
        pass
    token = account_callback_token(new_request.get("email", ""))
    try:
        if actor_id == OWNER_ID:
            set_query_data(query, f"pending_detail:{target_uid}:{token}")
            from telegram_bot.approvals import pending_detail
            await pending_detail(update, context)
        else:
            set_query_data(query, f"admin_request_detail:{target_uid}:{token}")
            from telegram_bot.approvals import admin_request_detail
            await admin_request_detail(update, context)
    except Exception:
        logger.exception("Failed to show recompleted detail")
        await query.edit_message_text(
            "✅ تم إرجاع الطلب.",
            reply_markup=kb_single(t(actor_id, "appr_btn_requests"),
                                   rejection_list_callback(actor_id)))


# ==================== CONTEST MENU ====================
async def contest_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data.pop("contest_build", None)
    context.user_data.pop("contest_build_step", None)
    contest = get_contest()
    header = "🎯 *إدارة المسابقة*\n\n" + "\n".join(contest_summary_lines(contest))
    buttons = []
    if contest and contest.get("active"):
        buttons.append(("🛑 إيقاف المسابقة", "contest_stop"))
        buttons.append(("📊 إحصائيات المسابقة", "contest_stats"))
    else:
        buttons.append(("🆕 إنشاء مسابقة جديدة", "contest_create_start"))
        if contest:
            buttons.append(("📊 إحصائيات المسابقة (القديمة)", "contest_stats"))
    buttons.append(("📈 البيع الكلي", "sales_total"))
    buttons.append(("📈 البيع أثناء المسابقة", "sales_during_contest"))
    buttons.append(("🔙 إعدادات المالك", "owner_panel"))
    await query.edit_message_text(
        header, parse_mode=ParseMode.HTML,
        reply_markup=kb_vertical(buttons))


async def contest_create_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data["contest_build"] = {"tiers": []}
    context.user_data["contest_build_step"] = "max_winners"
    await query.edit_message_text(
        "🆕 *إنشاء مسابقة جديدة*\n\n"
        "📌 *الخطوة 1*: أرسل الحد الأقصى لعدد الفائزين لكل جائزة.\n"
        "مثال: `2000`\n\n_أو 'إلغاء'_",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_single("🔙 إلغاء", "contest_menu"))


async def contest_add_tier(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    build = context.user_data.get("contest_build") or {}
    if not build:
        await query.answer("⚠️ لا توجد مسابقة قيد الإنشاء.", show_alert=True)
        return
    context.user_data["contest_build_step"] = "tier_emails"
    tier_num = len(build.get("tiers", [])) + 1
    await query.edit_message_text(
        f"🎁 *الجائزة رقم {tier_num}*\n\n"
        f"📌 أرسل عدد الإيميلات المطلوبة للفوز بهذه الجائزة.\n"
        f"مثال: `100`\n\n_أو 'إلغاء'_",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_single("🔙 إلغاء", "contest_menu"))


async def contest_finalize(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    build = context.user_data.get("contest_build") or {}
    tiers = build.get("tiers", [])
    max_winners = int(build.get("max_winners", 0) or 0)
    if not tiers or max_winners <= 0:
        await query.answer("⚠️ لم يتم استكمال بيانات المسابقة.", show_alert=True)
        return
    contest = {
        "active": True,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "max_winners": max_winners,
        "tiers": tiers,
        "winners": [],
        "total_emails_delivered": 0,
        "total_points_awarded": 0.0,
    }
    save_contest(contest)
    context.user_data.pop("contest_build", None)
    context.user_data.pop("contest_build_step", None)
    await query.edit_message_text(
        "🎉 <b>تم إنشاء المسابقة وتفعيلها</b>\n\n" + "\n".join(contest_summary_lines(contest)),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 إدارة المسابقة", "contest_menu"))


async def handle_contest_build_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    text = update.message.text.strip()
    if text.casefold() in {"إلغاء", "الغاء", "cancel"}:
        context.user_data.pop("contest_build", None)
        context.user_data.pop("contest_build_step", None)
        await update.message.reply_text(
            "❌ تم الإلغاء.",
            reply_markup=kb_single("🔙 إدارة المسابقة", "contest_menu"))
        return
    step = context.user_data.get("contest_build_step")
    build = context.user_data.get("contest_build") or {}

    if step == "max_winners":
        try:
            v = int(float(text))
            if v <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ أرسل رقماً صحيحاً أكبر من صفر.")
            return
        build["max_winners"] = v
        context.user_data["contest_build"] = build
        context.user_data["contest_build_step"] = "tier_emails"
        await update.message.reply_text(
            f"✅ الحد الأقصى للفائزين لكل جائزة: <code>{v}</code>\n\n"
            f"🎁 *الجائزة 1*: أرسل عدد الإيميلات المطلوبة.\nمثال: `100`\n\n_أو 'إلغاء'_",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_single("🔙 إلغاء", "contest_menu"))
        return

    if step == "tier_emails":
        try:
            v = int(float(text))
            if v <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ أرسل رقماً صحيحاً أكبر من صفر.")
            return
        build["_current_emails"] = v
        context.user_data["contest_build"] = build
        context.user_data["contest_build_step"] = "tier_reward"
        await update.message.reply_text(
            f"✅ عدد الإيميلات: <code>{v}</code>\n\n"
            f"💰 أرسل مكافأة هذه الجائزة (بالدولار).\nمثال: `3`\n\n_أو 'إلغاء'_",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_single("🔙 إلغاء", "contest_menu"))
        return

    if step == "tier_reward":
        try:
            r = float(text)
            if r <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ أرسل رقماً صحيحاً أكبر من صفر.")
            return
        emails = int(build.get("_current_emails", 0) or 0)
        tiers = build.get("tiers", [])
        tiers.append({"emails": emails, "reward": round(r, 2)})
        build["tiers"] = tiers
        build.pop("_current_emails", None)
        context.user_data["contest_build"] = build
        context.user_data.pop("contest_build_step", None)

        lines = ["📋 <b>ملخص المسابقة حتى الآن</b>", ""]
        lines.append(f"🏅 الحد الأقصى للفائزين (لكل جائزة): <code>{build['max_winners']}</code>")
        lines.append("")
        lines.append("🎁 <b>الجوائز:</b>")
        for i, t in enumerate(tiers, 1):
            lines.append(f"  {i}. عند <b>{t['emails']}</b> إيميل → <code>${t['reward']:.2f}</code>")
        await update.message.reply_text(
            "\n".join(lines) + "\n\nهل تريد إضافة جائزة أخرى أم إنهاء المسابقة؟",
            parse_mode=ParseMode.HTML,
            reply_markup=kb_vertical([
                ("➕ إضافة جائزة", "contest_add_tier"),
                ("✅ إنشاء المسابقة", "contest_finalize"),
                ("❌ إلغاء", "contest_menu"),
            ]))
        return


async def contest_stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    contest = get_contest()
    if not contest:
        await query.answer("⚠️ لا توجد مسابقة.", show_alert=True)
        return
    contest["active"] = False
    contest["stopped_at"] = datetime.now(timezone.utc).isoformat()
    save_contest(contest)
    await query.edit_message_text(
        "🛑 <b>تم إيقاف المسابقة</b>\n\n" + "\n".join(contest_summary_lines(contest)),
        parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 إدارة المسابقة", "contest_menu"))


async def contest_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    contest = get_contest()
    if not contest or not contest.get("started_at"):
        await query.edit_message_text(
            "📭 لا توجد مسابقة.",
            reply_markup=kb_single("🔙 إدارة المسابقة", "contest_menu"))
        return
    started_at = contest.get("started_at")
    delivered = int(contest.get("total_emails_delivered", 0) or 0)
    winners = contest.get("winners", []) or []
    tiers = contest.get("tiers", []) or []
    total_pts = float(contest.get("total_points_awarded", 0) or 0)
    lines = ["📊 <b>إحصائيات المسابقة</b>", ""]
    lines.append(f"📌 <b>الحالة:</b> {'🟢 نشطة' if contest.get('active') else '🔴 متوقفة'}")
    if started_at:
        lines.append(f"🕐 <b>البداية:</b> <code>{tg_html_escape(_format_iso_time(started_at))}</code>")
    lines.append("")
    lines.append(f"✅ <b>عدد الفائزين الكلي:</b> <code>{len(winners)}</code>")
    lines.append(f"📨 <b>عدد الإيميلات الواصلة:</b> <code>{delivered}</code>")
    lines.append(f"💵 <b>النقاط الممنوحة:</b> <code>${total_pts:.2f}</code>")
    lines.append("")
    lines.append("🎁 <b>تفصيل كل جائزة:</b>")
    for i, tier in enumerate(tiers):
        emails = int(tier.get("emails", 0) or 0)
        reward = float(tier.get("reward", 0) or 0)
        tier_winners = [w for w in winners if int(w.get("tier_index", -1)) == i]
        lines.append(
            f"  {i+1}. عند <b>{emails}</b> إيميل → <code>${reward:.2f}</code> — فائزون: <code>{len(tier_winners)}</code>"
        )
    await query.edit_message_text(
        "\n".join(lines), parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 إدارة المسابقة", "contest_menu"))


async def sales_total_view(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    stats = compute_sales_stats(since_iso=None)
    lines = ["📈 <b>البيع الكلي (كل الفترات)</b>", ""]
    lines.append(f"📦 <b>إجمالي الحسابات:</b> <code>{stats['total_accounts']}</code>")
    lines.append("")
    lines.append("🏆 <b>أعلى 10 أعضاء بيعاً:</b>")
    if not stats["top"]:
        lines.append("_لا توجد بيانات._")
    for idx, item in enumerate(stats["top"], 1):
        lines.append(f"{idx}- ID <code>{item['user_id']}</code> بيع <b>{item['total']}</b>")
    await query.edit_message_text(
        "\n".join(lines), parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 إدارة المسابقة", "contest_menu"))


async def sales_during_contest_view(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    contest = get_contest()
    started_at = contest.get("started_at") if contest else None
    if not started_at:
        await query.edit_message_text(
            "📭 لا توجد مسابقة نشطة أو سابقة.",
            reply_markup=kb_single("🔙 إدارة المسابقة", "contest_menu"))
        return
    stats = compute_sales_stats(since_iso=started_at)
    lines = ["📈 <b>البيع أثناء المسابقة</b>", ""]
    lines.append(f"🕐 <b>من:</b> <code>{tg_html_escape(_format_iso_time(started_at))}</code>")
    lines.append("")
    lines.append(f"📦 <b>إجمالي الحسابات:</b> <code>{stats['total_accounts']}</code>")
    lines.append("")
    lines.append("🏆 <b>أعلى 10 أعضاء بيعاً خلال المسابقة:</b>")
    if not stats["top"]:
        lines.append("_لا توجد بيانات._")
    for idx, item in enumerate(stats["top"], 1):
        lines.append(f"{idx}- ID <code>{item['user_id']}</code> بيع <b>{item['total']}</b>")
    await query.edit_message_text(
        "\n".join(lines), parse_mode=ParseMode.HTML,
        reply_markup=kb_single("🔙 إدارة المسابقة", "contest_menu"))


# ==================== ADMIN MANAGEMENT (OWNER) ====================
async def admin_management(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    admins = load_admins()
    buttons = [
        ("➕ إضافة أدمن", "add_admin"),
        ("🗑️ مسح أدمن", "remove_admin_menu"),
        ("📮 شرط بريد الاسترداد", "recovery_admins_menu"),
        ("🔐 صلاحية تعديل المصادقة والسعر", "totp_editors_menu"),
        ("🎟 مشرفو الدعوة", "invsup_menu"),
        ("🏅 مستويات الأدمن", "alvl_menu"),
        ("🔙 إعدادات المالك", "owner_panel"),
    ]
    current = "\n".join(f"• `{a}`" for a in sorted(admins)) if admins else "_لا يوجد أدمن حالياً_"
    await query.edit_message_text(
        f"👥 *الإدارية*\n\n"
        f"📊 عدد الأدمن: *{len(admins)}*\n\n"
        f"*القائمة الحالية:*\n{current}",
        parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))


async def add_admin_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    context.user_data["step"] = "add_admin_input"
    await query.edit_message_text(
        "➕ *إضافة أدمن*\n\nأرسل معرف العضو الرقمي:\n"
        "مثال: `123456789`\n\n_أو 'إلغاء'_",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_single("🔙 إلغاء", "admin_management"))


async def handle_add_admin_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    text = update.message.text.strip()
    if text.casefold() in {"إلغاء", "الغاء", "cancel"}:
        context.user_data.pop("step", None)
        await update.message.reply_text("❌ تم الإلغاء.",
                                        reply_markup=kb_single("🔙 الإدارية", "admin_management"))
        return
    if not text.lstrip("-").isdigit():
        await update.message.reply_text("⚠️ أرسل معرفاً رقمياً صحيحاً.")
        return
    new_admin_id = int(text)
    if new_admin_id == OWNER_ID:
        await update.message.reply_text("⚠️ المالك لديه صلاحيات كاملة بالفعل.")
        return
    admins = load_admins()
    if new_admin_id in admins:
        await update.message.reply_text("ℹ️ هذا المستخدم أدمن بالفعل.")
        return
    admins.add(new_admin_id)
    save_admins(admins)
    ensure_admin_activity_tracked(new_admin_id)
    context.user_data.pop("step", None)
    await update.message.reply_text(
        f"✅ تم إضافة الأدمن `{new_admin_id}` بنجاح.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb_single("🔙 الإدارية", "admin_management"))
    try:
        await context.bot.send_message(
            chat_id=new_admin_id,
            text="🎉 *تم تعيينك أدمن!*\n\nاستخدم /start لعرض لوحة الإدارة.",
            parse_mode=ParseMode.MARKDOWN)
    except Exception:
        pass


async def remove_admin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    admins = load_admins()
    if not admins:
        await query.edit_message_text("📭 لا يوجد أدمن حالياً.",
                                      reply_markup=kb_single("🔙 الإدارية", "admin_management"))
        return
    buttons = []
    for admin_id in sorted(admins):
        buttons.append((f"🗑️ {admin_id}", f"remove_admin_execute:{admin_id}"))
    buttons.append(("🔙 الإدارية", "admin_management"))
    await query.edit_message_text("🗑️ *اختر الأدمن لمسحه:*",
                                  parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))


async def remove_admin_execute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    admin_id = int(query.data.split(":")[1])
    admins = load_admins()
    if admin_id in admins:
        admins.discard(admin_id)
        save_admins(admins)
        clear_admin_activity(admin_id)
        from telegram_bot.admin_levels import clear_admin_level
        clear_admin_level(admin_id)
        try:
            await context.bot.send_message(
                chat_id=admin_id,
                text="ℹ️ تم إزالة صلاحياتك كأدمن.",
                parse_mode=ParseMode.MARKDOWN)
        except Exception:
            pass
    await query.edit_message_text(f"✅ تم مسح الأدمن `{admin_id}`.",
                                  parse_mode=ParseMode.MARKDOWN,
                                  reply_markup=kb_single("🔙 الإدارية", "admin_management"))


# ==================== ADMIN PANEL ====================
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer("🚫 أدمن فقط.", show_alert=True)
        return
    context.user_data.pop("step", None)
    from telegram_bot.admin_levels import LEVELS, get_admin_level
    level = LEVELS[get_admin_level(query.from_user.id)]
    buttons = [
        ("🏅 مستواك الآن", "alvl_my"),
        ("⚙️ إعدادات الأدمن", "admin_settings"),
        ("🔑 إدارة APIs", "apis_menu"),
    ]
    from telegram_bot.invite_sup import is_invite_sup
    if is_invite_sup(query.from_user.id):
        buttons.append(("🔗 رابط المشرفين", "invsup_panel"))
    buttons.append(("🔙 القائمة الرئيسية", "main_menu"))
    await query.edit_message_text(
        f"🛠 *الإدارية*\n\n{level['emblem']} {level['name']}\n\nاختر القسم:",
        parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))


async def admin_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer("🚫 أدمن فقط.", show_alert=True)
        return
    buttons = [
        ("📋 طلبات", "admin_requests:0"),
        ("❌ الإيميلات المرفوضة", "admin_rejected:0"),
        ("🔑 إدارة APIs", "apis_menu"),
        ("🔙 الإدارية", "admin_panel"),
    ]
    await query.edit_message_text(
        "⚙️ *إعدادات الأدمن*\n\nاختر الإجراء:",
        parse_mode=ParseMode.MARKDOWN, reply_markup=kb_vertical(buttons))





# ==================== حظر النقاط (الإحالة + الإيميل) ====================
async def pban_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    data = query.data
    if data == "pban_add":
        context.user_data["step"] = "pban_input"
        await query.edit_message_text("أرسل ID العضو الرقمي لحظره (أو «إلغاء»).",
                                      reply_markup=kb_single("🔙 رجوع", "pban_menu"))
        return
    context.user_data.pop("step", None)
    if data.startswith("pban_del:"):
        uid = int(data.split(":", 1)[1])
        user = get_user(uid)
        info = dict(user.get("points_frozen") or {})
        info.pop("full", None)
        # إن كان مقيداً قبل الحظر يبقى مقيداً
        user["points_frozen"] = info if info.get("reasons") else {}
        save_user(uid, user)
    banned = [int(u) for u in load_json(USERS_DB)
              if (get_user(int(u)).get("points_frozen") or {}).get("full")]
    buttons = [("➕ حظر عضو", "pban_add")]
    buttons += [(f"✅ فك الحظر {u}", f"pban_del:{u}") for u in banned[:30]]
    buttons.append(("🔙 إعدادات المالك", "owner_panel"))
    await query.edit_message_text(f"🚷 الأعضاء المحظورين: {len(banned)}",
                                  reply_markup=kb_vertical(buttons))


async def handle_pban_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    text = (update.message.text or "").strip()
    back = kb_single("🚷 الأعضاء المحظورين", "pban_menu")
    if text in ("إلغاء", "الغاء"):
        context.user_data.pop("step", None)
        await update.message.reply_text("❌ تم الإلغاء.", reply_markup=back)
        return
    if not text.isdigit() or text not in load_json(USERS_DB) or int(text) == OWNER_ID:
        await update.message.reply_text("⚠️ ID غير صالح أو غير مسجل.", reply_markup=back)
        return
    context.user_data.pop("step", None)
    user = get_user(int(text))
    info = dict(user.get("points_frozen") or {})
    info["full"] = True
    user["points_frozen"] = info
    save_user(int(text), user)
    await update.message.reply_text(f"✅ تم حظر {text} من نقاط الإحالة والإيميل.", reply_markup=back)


__all__ = [name for name in globals() if not name.startswith("__")]
