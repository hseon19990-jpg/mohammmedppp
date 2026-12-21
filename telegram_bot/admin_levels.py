"""مستويات الأدمن (برونزي / فضي / ذهبي): يراها الأدمن، ويتحكم بها المالك."""

import math
from collections import Counter

from telegram_bot.core import *

LEVELS = {
    1: {"emblem": "🥉", "name": "المستوى الأول — البرونزي"},
    2: {"emblem": "🥈", "name": "المستوى الثاني — الفضي"},
    3: {"emblem": "🥇", "name": "المستوى الثالث — الذهبي"},
}
# قيم ابتدائية يعدلها المالك من لوحة التحكم (الراتب 0 = لم يحدد بعد)
LEVEL_DEFAULTS = {
    1: {"members": 15, "salary": 3.0},
    2: {"members": 12, "salary": 4.0},
    3: {"members": 10, "salary": 5.0},
}
FIELD_LABELS = {"members": "👥 عدد الأعضاء المنضمين", "salary": "💰 الراتب ($)"}
_CANCEL = {"إلغاء", "الغاء", "cancel"}
SALARY_DB = DATA_DIR / "admin_salary.json"
JOB_SECONDS = 120


# ==================== العدّ اليومي والصرف التلقائي ====================
def _iraq_date(moment: datetime):
    return (moment + timedelta(hours=IRAQ_TZ_OFFSET_HOURS)).date()


def _week_start(day):
    """الأسبوع يبدأ يوم الجمعة (weekday = 4) وينتهي آخر الخميس."""
    return day - timedelta(days=(day.weekday() - 4) % 7)


def _joined_by_day() -> Counter:
    """(معرف الأدمن، اليوم بتوقيت العراق) -> عدد من فعّلوا إحالته في ذلك اليوم."""
    counts = Counter()
    for data in load_json_readonly(USERS_DB).values():
        ref2 = data.get("ref2") if isinstance(data, dict) else None
        if not isinstance(ref2, dict) or ref2.get("status") != "paid":
            continue
        moment = parse_iso_datetime(ref2.get("paid_at"))
        if moment:
            counts[(str(ref2.get("referrer")), _iraq_date(moment).isoformat())] += 1
    return counts


def _joined_today(admin_id: int) -> int:
    today = _iraq_date(datetime.now(timezone.utc)).isoformat()
    return _joined_by_day()[(str(admin_id), today)]


def _week_earnings(admin_id: int):
    start = _week_start(_iraq_date(datetime.now(timezone.utc))).isoformat()
    paid = load_json(SALARY_DB).get("paid") or {}
    amounts = [v for day, v in (paid.get(str(admin_id)) or {}).items() if day >= start]
    return len(amounts), round(sum(amounts), 2)


async def admin_salary_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """يصرف راتب المستوى مرة واحدة لكل يوم اكتمل فيه العدد المطلوب."""
    today = _iraq_date(datetime.now(timezone.utc))
    db = load_json(SALARY_DB)
    if not db.get("since"):
        db["since"] = today.isoformat()      # لا صرف بأثر رجعي لما قبل التشغيل
        save_json(SALARY_DB, db)
    paid = db.setdefault("paid", {})
    counts = _joined_by_day()
    frozen = {str(x) for x in (load_config().get("frozen_admins") or [])}
    messages = []
    # يوم أمس أيضاً: حتى لا يضيع من اكتمل عدده قبيل منتصف الليل
    for day in ((today - timedelta(days=1)).isoformat(), today.isoformat()):
        if day < db["since"]:
            continue
        for admin_id in load_admins():
            key = str(admin_id)
            level = get_admin_level(admin_id)
            cfg = get_level_settings(level)
            joined = counts[(key, day)]
            if (key in frozen or cfg["salary"] <= 0 or day in paid.get(key, {})
                    or joined < max(1, cfg["members"])):
                continue
            amount = cfg["salary"]
            # نسجل الصرف قبل إضافة الرصيد (ودون أي await بينهما) حتى لا يتكرر أبداً
            paid.setdefault(key, {})[day] = amount
            save_json(SALARY_DB, db)
            user = get_user(admin_id)
            user["balance"] = signed_money(float(user.get("balance", 0.0)) + amount)
            user["total_credited_balance"] = clamp_money(
                float(user.get("total_credited_balance", 0.0)) + amount)
            add_transaction(user, "credit", amount, f"راتب {LEVELS[level]['name']} ({day})")
            save_user(admin_id, user)
            messages.append((admin_id, (
                f"🎉 <b>وصلك راتب مستواك</b>\n\n{_title(level)}\n📅 {day}: انضم عن طريقك "
                f"<code>{joined}</code>\n💰 أُضيف إلى رصيدك: <b>${amount:.2f}</b>")))
            messages.append((OWNER_ID, (
                f"💼 <b>راتب أدمن صُرف</b>\n\n👤 <code>{admin_id}</code> {LEVELS[level]['emblem']}\n"
                f"📅 {day} — 👥 {joined}\n💰 ${amount:.2f}")))
    for chat_id, text in messages:
        try:
            await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML)
        except Exception:
            logger.warning("admin_levels: could not message %s", chat_id)


def _section() -> dict:
    raw = load_config().get("admin_levels")
    return raw if isinstance(raw, dict) else {}


def _save_value(group: str, key: str, value) -> None:
    config = load_config()
    section = dict(_section())
    values = dict(section.get(group) or {})
    if value is None:
        values.pop(key, None)
    else:
        values[key] = value
    section[group] = values
    config["admin_levels"] = section
    save_config(config)


def get_level_settings(level: int) -> dict:
    saved = (_section().get("settings") or {}).get(str(level)) or {}
    return {**LEVEL_DEFAULTS[level], **saved}


def get_admin_level(admin_id: int) -> int:
    """كل أدمن يبدأ بالمستوى الأول حتى يرفعه المالك."""
    level = (_section().get("admins") or {}).get(str(admin_id), 1)
    return level if level in LEVELS else 1


def set_admin_level(admin_id: int, level: int) -> None:
    _save_value("admins", str(admin_id), level)


def clear_admin_level(admin_id: int) -> None:
    if str(admin_id) in (_section().get("admins") or {}):
        _save_value("admins", str(admin_id), None)


def _salary_text(salary: float) -> str:
    return f"${salary:.2f}" if salary > 0 else "لم يُحدد بعد"


def _title(level: int) -> str:
    return f"{LEVELS[level]['emblem']} {LEVELS[level]['name']}"


def _level_block(level: int) -> str:
    cfg = get_level_settings(level)
    return (f"<b>{_title(level)}</b>\n"
            f"👥 الأعضاء المطلوبون يومياً: <code>{cfg['members']}</code>\n"
            f"💰 الراتب اليومي: <code>{_salary_text(cfg['salary'])}</code>")


async def _show(update: Update, text: str, buttons: list) -> None:
    await update.callback_query.edit_message_text(
        text, parse_mode=ParseMode.HTML, reply_markup=kb_vertical(buttons))


# ==================== شاشة الأدمن ====================
async def my_level(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_admin(uid):
        await update.callback_query.answer("🚫 أدمن فقط.", show_alert=True)
        return
    level = get_admin_level(uid)
    need = get_level_settings(level)["members"]
    joined = _joined_today(uid)
    days, earned = _week_earnings(uid)
    text = (f"🏅 <b>مستواك الآن</b>\n\n{_level_block(level)}\n\n"
            f"📊 انضم عن طريقك اليوم: <code>{joined}</code> من <code>{need}</code> "
            f"{'✅' if joined >= need else '⏳'}\n"
            f"📆 هذا الأسبوع (من الجمعة): <code>${earned:.2f}</code> عن <code>{days}</code> أيام\n"
            "🕛 العدّاد يتجدد منتصف الليل بتوقيت العراق")
    others = "\n\n".join(_level_block(n) for n in LEVELS if n != level)
    await _show(update, f"{text}\n\n───── بقية المستويات ─────\n\n{others}",
                [("🔙 الإدارية", "admin_panel")])


# ==================== شاشات المالك ====================
async def _owner_menu(update: Update):
    text = "🏅 <b>مستويات الأدمن</b>\n\n" + "\n\n".join(_level_block(n) for n in LEVELS)
    buttons = [(f"⚙️ تعديل {LEVELS[n]['emblem']}", f"alvl_cfg:{n}") for n in LEVELS]
    buttons += [("👥 رفع / إنزال أدمن", "alvl_list:0"), ("🔙 الإدارية", "admin_management")]
    await _show(update, text, buttons)


async def _level_config(update: Update, level: int):
    buttons = [(label, f"alvl_edit:{level}:{field}") for field, label in FIELD_LABELS.items()]
    buttons.append(("🔙 المستويات", "alvl_menu"))
    await _show(update, f"{_level_block(level)}\n\nاختر ما تريد تغييره:", buttons)


async def _admin_list(update: Update, page: int):
    admins = sorted(load_admins())
    size = 20
    page = max(0, min(page, (len(admins) - 1) // size if admins else 0))
    buttons = [(f"{LEVELS[get_admin_level(a)]['emblem']} {a}", f"alvl_admin:{a}")
               for a in admins[page * size:(page + 1) * size]]
    if page > 0:
        buttons.append(("⬅️ السابق", f"alvl_list:{page - 1}"))
    if (page + 1) * size < len(admins):
        buttons.append(("التالي ➡️", f"alvl_list:{page + 1}"))
    buttons.append(("🔙 المستويات", "alvl_menu"))
    await _show(update, "👥 <b>اختر الأدمن:</b>" if admins else "📭 لا يوجد أدمن حالياً.", buttons)


async def _admin_card(update: Update, admin_id: int):
    if not is_admin(admin_id):
        await _admin_list(update, 0)
        return
    level = get_admin_level(admin_id)
    joined = _joined_today(admin_id)
    text = (f"👤 الأدمن: <code>{admin_id}</code>\n\n{_level_block(level)}\n\n"
            f"📊 انضم عن طريقه اليوم: <code>{joined}</code>")
    buttons = []
    if level < max(LEVELS):
        buttons.append((f"⬆️ رفع إلى {LEVELS[level + 1]['emblem']}",
                        f"alvl_set:{admin_id}:{level + 1}"))
    if level > min(LEVELS):
        buttons.append((f"⬇️ إنزال إلى {LEVELS[level - 1]['emblem']}",
                        f"alvl_set:{admin_id}:{level - 1}"))
    buttons.append(("🔙 قائمة الأدمن", "alvl_list:0"))
    await _show(update, text, buttons)


async def admin_levels_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    action, *args = update.callback_query.data.split(":")
    if action == "alvl_my":
        await my_level(update, context)
        return
    if update.effective_user.id != OWNER_ID:
        await update.callback_query.answer("🚫 مالك فقط.", show_alert=True)
        return
    # أي ضغطة زر تلغي انتظار رقم سابق
    if context.user_data.get("mode") == "alvl_input":
        context.user_data.pop("mode", None)

    if action == "alvl_menu":
        await _owner_menu(update)
    elif action == "alvl_cfg":
        await _level_config(update, int(args[0]))
    elif action == "alvl_edit":
        level, field = int(args[0]), args[1]
        context.user_data["mode"] = "alvl_input"
        context.user_data["alvl_target"] = (level, field)
        await _show(update,
                    f"{_title(level)}\n{FIELD_LABELS[field]}\n\n"
                    f"📌 الحالي: <code>{get_level_settings(level)[field]}</code>\n\n"
                    "أرسل الرقم الجديد، أو 'إلغاء'.",
                    [("🔙 إلغاء", f"alvl_cfg:{level}")])
    elif action == "alvl_list":
        await _admin_list(update, int(args[0]))
    elif action == "alvl_admin":
        await _admin_card(update, int(args[0]))
    elif action == "alvl_set":
        admin_id, level = int(args[0]), int(args[1])
        if is_admin(admin_id) and level in LEVELS and level != get_admin_level(admin_id):
            raised = level > get_admin_level(admin_id)
            set_admin_level(admin_id, level)
            try:
                await context.bot.send_message(
                    chat_id=admin_id, parse_mode=ParseMode.HTML,
                    text=(f"{'🎉 تم رفع' if raised else 'ℹ️ تم تغيير'} مستواك إلى:\n\n"
                          f"{_level_block(level)}"))
            except Exception:
                logger.warning("admin_levels: could not message %s", admin_id)
        await _admin_card(update, admin_id)


async def handle_admin_level_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = context.user_data.get("alvl_target")
    if update.effective_user.id != OWNER_ID or not target:
        context.user_data.pop("mode", None)
        return
    level, field = target
    text = update.message.text.strip()
    back = kb_single("🔙 المستويات", "alvl_menu")
    if text.casefold() in _CANCEL:
        context.user_data.pop("mode", None)
        await update.message.reply_text("❌ تم الإلغاء.", reply_markup=back)
        return
    try:
        value = int(text) if field == "members" else float(text.replace("٫", "."))
        if not math.isfinite(value) or not 0 <= value <= 1_000_000:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ أرسل رقماً صحيحاً (0 أو أكبر).")
        return
    if field == "salary":
        value = round(value, 2)
    _save_value("settings", str(level), {**get_level_settings(level), field: value})
    context.user_data.pop("mode", None)
    await update.message.reply_text(
        f"✅ تم الحفظ.\n\n{_level_block(level)}", parse_mode=ParseMode.HTML, reply_markup=back)


__all__ = ["admin_salary_job", "JOB_SECONDS", "admin_levels_router", "handle_admin_level_input", "clear_admin_level",
           "get_admin_level", "set_admin_level", "get_level_settings"]
