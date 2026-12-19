"""إرسال رسالة من رقم (أو عدة أرقام) إلى محادثاته الخاصة الموجودة فعلاً.

الترتيب الجديد للتدفق:
1) يحدّد المالك أولاً *عدد المحادثات* التي يريد الإرسال لها من كل رقم
   (أول واحدة، 10، 100، 1000، كل المحادثات، أو عدد مخصص). هذا العدد
   يُطبَّق على كل رقم بنفس القيمة.
2) بعدها يحدّد *الأرقام* (الحسابات): إمّا حساباً واحداً معروفاً مسبقاً
   (عند الدخول من شاشة رقم محدد)، أو عدة حسابات — بالاختيار اليدوي من
   قائمة، أو بعدد جاهز (10 حسابات / 100 حساب / كل الحسابات)، أو بكتابة
   الأرقام يدوياً.
3) وأخيراً يكتب *نص الرسالة* الواحدة التي ستُرسَل من كل الحسابات.

بعد ذلك يُرسل البوت تلقائياً: لكل رقم يجلب أحدث محادثاته بالعدد المطلوب
من الخطوة الأولى ويرسل لها الرسالة، ثم ينتقل للرقم التالي، بفاصل زمني
بين كل رسالة والأخرى لتقليل احتمال تقييد الحساب. لا تأشير يدوي على
أشخاص بعد الآن — فقط عدد المحادثات.
"""

import asyncio
import re
import random

from telegram_bot.core import *
from telegram_bot.numbers_import import _load as _numbers_load
from telegram_bot.numbers_import import _save as _numbers_save

_SEND_DELAY_RANGE = (3.0, 6.0)   # ثواني بين كل رسالة والأخرى
_MAX_DIALOGS = None      # بلا حد: يجلب كل محادثات الرقم
_PROGRESS_EVERY = 10
_MAX_ACCOUNTS = 10
_PICK_PAGE_SIZE = 15

NB_MSG_STEP = "numbc_msg_input"
NB_LIST_STEP = "numbcm_list_input"
NB_COUNT_STEP = "numbcn_input"     # إدخال عدد محادثات مخصص (الخطوة الأولى)

# حالة كل مالك أثناء هذا التدفق: عدد المحادثات المختار + الحسابات
# المختارة + نص الرسالة + النتائج أثناء الإرسال التلقائي. لا تُحفظ على
# القرص عمداً: جلسة مؤقتة لمدة التحضير والإرسال فقط.
_FLOWS: Dict[int, dict] = {}

# حالة شاشة «اختيار من قائمة» (اختيار الأرقام بالصح/الخطأ) لكل مالك:
# كل الأرقام المؤهلة + المُحدَّد منها + الصفحة الحالية. مؤقتة أيضاً.
_PICKERS: Dict[int, dict] = {}

_CONV_LABELS = {1: "أول محادثة واحدة", 10: "أول 10 محادثات", 100: "أول 100 محادثة", 1000: "أول 1000 محادثة"}


def _kb(rows: List[list]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows])


async def _cleanup_flow(owner_id: int) -> None:
    flow = _FLOWS.pop(owner_id, None)
    if flow and flow.get("client"):
        try:
            await flow["client"].disconnect()
        except Exception:
            pass


def _dialog_label(d: dict) -> str:
    uname = f"@{d['username']}" if d.get("username") else ""
    return f"{d['name']}" + (f" ({uname})" if uname else "")


async def _connect_and_fetch(rid: str, db: dict):
    """يرجع (client, phone, dialogs, error) — error نص إن فشل، وإلا None."""
    rec = db["records"].get(rid)
    if not rec or not rec.get("session"):
        return None, rid, [], "لا توجد جلسة محفوظة لهذا الرقم."
    api_id, api_hash = db.get("api_id"), db.get("api_hash")
    if not api_id or not api_hash:
        return None, rid, [], "⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب."
    phone = rec.get("phone") or rid
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from telethon.tl.types import User
    except ImportError:
        return None, phone, [], "⚠️ مكتبة telethon غير مثبتة."
    client = TelegramClient(StringSession(rec["session"]), int(api_id), api_hash)
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        if not await asyncio.wait_for(client.is_user_authorized(), timeout=8):
            await client.disconnect()
            return None, phone, [], "🔒 الجلسة منتهية أو أُلغيت، لا يمكن جلب محادثاته."
        dialogs = []
        async for d in client.iter_dialogs(limit=_MAX_DIALOGS):
            ent = d.entity
            if not isinstance(ent, User) or ent.bot or ent.is_self or ent.deleted:
                continue
            dt = getattr(d, "date", None)
            dialogs.append({"id": d.id, "name": d.name or str(d.id), "username": ent.username or "",
                            "ts": dt.timestamp() if dt else 0})
        dialogs.sort(key=lambda x: -x["ts"])      # الأحدث مراسلة أولاً (بغض النظر عن التثبيت)
    except Exception as exc:
        try:
            await client.disconnect()
        except Exception:
            pass
        logger.warning("numbc dialogs fetch failed (%s)", type(exc).__name__)
        return None, phone, [], "❌ تعذر جلب محادثاته. حاول مجدداً لاحقاً."
    if not dialogs:
        await client.disconnect()
        return None, phone, [], "📭 لا توجد محادثات خاصة لهذا الرقم."
    return client, phone, dialogs, None


def _eligible_broadcast_rids(records: dict) -> list:
    """كل الأرقام التي تملك جلسة فعالة (قابلة للإرسال منها)، مرتبة برقم الهاتف."""
    items = [(rid, r) for rid, r in records.items() if str(r.get("session") or "").strip()]
    items.sort(key=lambda kv: str(kv[1].get("phone") or ""))
    return [rid for rid, _ in items]


def _pick_label(rid: str, rec: dict) -> str:
    phone = rec.get("phone") or rid
    name = rec.get("name") or "…"
    country = rec.get("country") or "🌍"
    return f"{phone} — {name} — {country}"[:60]


async def _ensure_names(rids: list, db: dict) -> None:
    """يجلب اسم الحساب (get_me) لكل رقم من القائمة ليس له اسم مخزَّن بعد،
    ويحفظه في ملف الأرقام ليُستخدم من الذاكرة في المرات القادمة."""
    pending = [rid for rid in rids
               if (rec := db["records"].get(rid)) and rec.get("session")
               and not str(rec.get("name") or "").strip()]
    if not pending:
        return
    api_id, api_hash = db.get("api_id"), db.get("api_hash")
    if not api_id or not api_hash:
        return
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except ImportError:
        return
    changed = False
    for rid in pending:
        rec = db["records"][rid]
        client = TelegramClient(StringSession(rec["session"]), int(api_id), api_hash)
        try:
            await asyncio.wait_for(client.connect(), timeout=15)
            if not await asyncio.wait_for(client.is_user_authorized(), timeout=8):
                continue
            me = await asyncio.wait_for(client.get_me(), timeout=10)
            full = " ".join(p for p in (getattr(me, "first_name", None),
                                        getattr(me, "last_name", None)) if p).strip()
            rec["name"] = full or "بدون اسم"
            changed = True
        except Exception:
            pass
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass
    if changed:
        _numbers_save(db)


def _digits(text: str) -> str:
    return "".join(ch for ch in text if ch.isdigit())


def _resolve_rids(text: str, records: dict):
    """يقبل أرقام هواتف مفصولة بسطر/فاصلة. يطابق آخر أرقام الهاتف المخزّن."""
    raw_items = [p.strip() for p in text.replace(",", "\n").split("\n") if p.strip()]
    found, not_found, seen = [], [], set()
    for item in raw_items:
        want = _digits(item)
        if not want:
            not_found.append(item)
            continue
        match = None
        for rid, rec in records.items():
            have = _digits(str(rec.get("phone") or ""))
            if have and (have == want or have.endswith(want) or want.endswith(have)):
                match = rid
                break
        if match and match not in seen:
            found.append(match)
            seen.add(match)
        elif not match:
            not_found.append(item)
    return found, not_found


def _conv_count_label(conv_count) -> str:
    if conv_count is None:
        return "كل المحادثات"
    return _CONV_LABELS.get(conv_count, f"أول {conv_count} محادثة")


async def _new_flow(owner_id: int, accounts: list | None = None, origin_rid: str | None = None) -> None:
    await _cleanup_flow(owner_id)
    _FLOWS[owner_id] = {"accounts": accounts, "conv_count": None, "message": "",
                        "results": [], "client": None, "origin_rid": origin_rid}


# ==================== الخطوة 1: عدد المحادثات ====================
async def _show_conv_screen(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    rows = [
        [("1️⃣ أول محادثة واحدة", "numbconv:1")],
        [("🔟 أول 10", "numbconv:10"), ("💯 أول 100", "numbconv:100")],
        [("🔢 أول 1000", "numbconv:1000")],
        [("🚀 كل المحادثات", "numbconv:all")],
        [("✏️ عدد مخصص", "numbconv:custom")],
        [("❌ إلغاء", "numbcancel")],
    ]
    text = ("📨 <b>رسالة لمحادثات الأرقام</b>\n\n"
            "كم عدد المحادثات التي تريد الإرسال لها من كل رقم؟\n"
            "(تُحسب الأحدث مراسلةً أولاً)")
    query = update.callback_query
    if query:
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=_kb(rows))
            return
        except Exception:
            pass
    await context.bot.send_message(update.effective_chat.id, text, parse_mode=ParseMode.HTML, reply_markup=_kb(rows))


async def numbc_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """من شاشة رقم محدد: زر «📨 رسالة لمحادثاته» — الحساب معروف مسبقاً."""
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    rid = query.data.split(":", 1)[1]
    await query.answer()
    await _new_flow(owner_id, accounts=[rid], origin_rid=rid)
    await _show_conv_screen(update, context, owner_id)


async def numbcm_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """من شاشة الأرقام: زر «📨 رسالة من عدة أرقام» — الحسابات تُحدَّد لاحقاً."""
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.answer()
    await _new_flow(owner_id, accounts=None, origin_rid=None)
    await _show_conv_screen(update, context, owner_id)


async def _after_conv_count_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    """بعد تحديد عدد المحادثات: إن كان الحساب معروفاً مسبقاً (دخول من رقم
    محدد) ننتقل مباشرة لطلب نص الرسالة، وإلا نعرض شاشة تحديد الأرقام."""
    flow = _FLOWS.get(owner_id)
    if not flow:
        return
    if flow.get("accounts"):
        await _ask_message(update, context, owner_id)
    else:
        await _show_account_menu(update, context, owner_id)


async def handle_numbc_count_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """إدخال عدد محادثات مخصص (بعد الضغط على «عدد مخصص» في الخطوة الأولى)."""
    owner_id = update.effective_user.id
    flow = _FLOWS.get(owner_id)
    if not flow:
        context.user_data.pop("step", None)
        await update.message.reply_text("⚠️ انتهت صلاحية هذا التدفق، ابدأ من جديد.")
        return
    t = (update.message.text or "").strip().translate(
        str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))
    if t.casefold() in {"الكل", "كل", "all"}:
        conv_count = None
    elif re.fullmatch(r"\d+", t) and int(t) > 0:
        conv_count = int(t)
    else:
        await update.message.reply_text("⚠️ أرسل عدداً صحيحاً أكبر من صفر، أو أرسل «الكل».")
        return                                   # يبقى الـ step لإعادة المحاولة
    context.user_data.pop("step", None)
    flow["conv_count"] = conv_count
    await update.message.reply_text(f"✅ العدد المختار: {_conv_count_label(conv_count)}")
    await _after_conv_count_chosen(update, context, owner_id)


# ==================== الخطوة 2: تحديد الأرقام (الحسابات) ====================
async def _show_account_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    flow = _FLOWS[owner_id]
    rows = [
        [("📋 تحديد حساب / عدة حسابات من قائمة", "numpick:start")],
        [("✏️ كتابة الأرقام يدوياً", "numbcm_manual")],
        [("❌ إلغاء", "numbcancel")],
    ]
    text = ("👥 <b>تحديد الأرقام (الحسابات)</b>\n\n"
            f"عدد المحادثات المختار لكل حساب: <b>{_conv_count_label(flow['conv_count'])}</b>\n\n"
            "عيّن الحساب أو الحسابات التي تريد الإرسال منها:")
    query = update.callback_query
    if query:
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=_kb(rows))
            return
        except Exception:
            pass
    await context.bot.send_message(update.effective_chat.id, text, parse_mode=ParseMode.HTML, reply_markup=_kb(rows))


async def numbcm_manual_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    if owner_id not in _FLOWS:
        await query.answer("⚠️ انتهت صلاحية هذا التدفق، ابدأ من جديد.", show_alert=True)
        return
    await query.answer()
    context.user_data["step"] = NB_LIST_STEP
    await query.edit_message_text(
        f"✏️ <b>كتابة الأرقام يدوياً</b>\n\n"
        f"أرسل أرقام الهواتف اللي تريدها (رقم بكل سطر أو مفصولة بفاصلة)، بحد أقصى {_MAX_ACCOUNTS} أرقام.\n"
        "يكفي آخر أرقام الهاتف المسجّل، ما تحتاج كتابته كامل.\n\n"
        "مثال:\n<code>+964790...\n+964770...</code>",
        parse_mode=ParseMode.HTML, reply_markup=_kb([[("❌ إلغاء", "numbcancel")]]))


async def handle_numbcm_list_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    owner_id = update.effective_user.id
    context.user_data.pop("step", None)
    flow = _FLOWS.get(owner_id)
    if not flow:
        await update.message.reply_text("⚠️ انتهت صلاحية هذا التدفق، ابدأ من جديد.")
        return
    db = _numbers_load()
    found, not_found = _resolve_rids(update.message.text or "", db["records"])
    if not found:
        context.user_data["step"] = NB_LIST_STEP
        await update.message.reply_text(
            "⚠️ ما قدرت أطابق أي رقم. تأكد إنه محفوظ هنا وأعد الإرسال.",
            reply_markup=_kb([[("🔙 رجوع", "numbers_browse")]]))
        return
    found = found[:_MAX_ACCOUNTS]
    flow["accounts"] = found
    if not_found:
        await update.message.reply_text(
            f"✅ تم تحديد {len(found)} رقم.\n⚠️ لم يتطابق: " + ", ".join(not_found[:10]))
    await _ask_message(update, context, owner_id)


# -------------------- شاشة اختيار من قائمة (صح/خطأ) --------------------
async def numpick_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    if owner_id not in _FLOWS:
        await query.answer("⚠️ انتهت صلاحية هذا التدفق، ابدأ من جديد.", show_alert=True)
        return
    await query.answer()
    db = _numbers_load()
    rids = _eligible_broadcast_rids(db["records"])
    if not rids:
        await query.edit_message_text("📭 لا توجد أرقام بجلسة فعالة الآن.",
                                      reply_markup=_kb([[("❌ إلغاء", "numbcancel")]]))
        return
    _PICKERS[owner_id] = {"rids": rids, "selected": set(), "page": 0}
    await query.edit_message_text("⏳ يتم تجهيز القائمة...")
    await _show_picker(update, context, owner_id)


async def _show_picker(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    state = _PICKERS.get(owner_id)
    if not state:
        return
    rids, selected, page = state["rids"], state["selected"], state["page"]
    pages = max(1, -(-len(rids) // _PICK_PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    state["page"] = page
    chunk = rids[page * _PICK_PAGE_SIZE:(page + 1) * _PICK_PAGE_SIZE]
    db = _numbers_load()
    await _ensure_names(chunk, db)
    records = db["records"]
    rows = []
    for rid in chunk:
        rec = records.get(rid) or {}
        mark = "☑️" if rid in selected else "⬜️"
        rows.append([(f"{mark} {_pick_label(rid, rec)}", f"numpick:t:{rid}")])
    nav = []
    if page > 0:
        nav.append(("◀️ السابق", "numpick:p:prev"))
    if page + 1 < pages:
        nav.append(("التالي ▶️", "numpick:p:next"))
    if nav:
        rows.append(nav)
    rows.append([("🔟 أول 10 حسابات", "numpick:q:10")])
    rows.append([("💯 أول 100 حساب", "numpick:q:100"), ("🚀 كل الحسابات", "numpick:q:all")])
    rows.append([("✅ تحديد الكل", "numpick:all"), ("◻️ إلغاء الكل", "numpick:none")])
    rows.append([(f"➡️ متابعة ({len(selected)} مُحدَّد)", "numpick:go")])
    rows.append([("❌ إلغاء", "numbcancel")])
    text = (f"📋 <b>اختيار أرقام للإرسال منها</b>\n\n"
            f"الإجمالي: <b>{len(rids)}</b> رقم قابل للإرسال — صفحة {page + 1}/{pages}\n"
            f"مُحدَّد حالياً: <b>{len(selected)}</b>\n\n"
            "أشّر ✅ على الأرقام التي تريدها، أو اضغط زر عدد جاهز (10 / 100 / الكل)، ثم «متابعة».")
    query = update.callback_query
    if query:
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=_kb(rows))
            return
        except Exception:
            pass
    await context.bot.send_message(update.effective_chat.id, text, parse_mode=ParseMode.HTML, reply_markup=_kb(rows))


async def numpick_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    state = _PICKERS.get(owner_id)
    if not state:
        await query.answer("⚠️ انتهت صلاحية القائمة، ابدأ من جديد.", show_alert=True)
        return
    data = query.data

    if data.startswith("numpick:t:"):
        rid = data.split(":", 2)[2]
        if rid in state["selected"]:
            state["selected"].discard(rid)
        else:
            state["selected"].add(rid)
        await query.answer()
        await _show_picker(update, context, owner_id)
        return

    if data.startswith("numpick:p:"):
        state["page"] += 1 if data.endswith("next") else -1
        await query.answer()
        await _show_picker(update, context, owner_id)
        return

    if data.startswith("numpick:q:"):
        # ضغطة واحدة: تحديد أول N حساب (أو الكل) والانتقال مباشرة بلا حاجة لضغط «متابعة»
        part = data.rsplit(":", 1)[1]
        n = len(state["rids"]) if part == "all" else min(int(part), len(state["rids"]))
        found = state["rids"][:n]
        _PICKERS.pop(owner_id, None)
        await query.answer(f"✅ حُدِّد {n} حساب")
        await _set_accounts(update, context, owner_id, found)
        return

    if data == "numpick:all":
        state["selected"] = set(state["rids"])
        await query.answer(f"✅ حُدِّد كل الأرقام ({len(state['rids'])}).")
        await _show_picker(update, context, owner_id)
        return

    if data == "numpick:none":
        state["selected"] = set()
        await query.answer()
        await _show_picker(update, context, owner_id)
        return

    if data == "numpick:go":
        if not state["selected"]:
            await query.answer("⚠️ أشّر على رقم واحد على الأقل.", show_alert=True)
            return
        await query.answer()
        found = [rid for rid in state["rids"] if rid in state["selected"]]
        _PICKERS.pop(owner_id, None)
        await _set_accounts(update, context, owner_id, found)
        return


async def _set_accounts(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int, found: list) -> None:
    """يحدّد حسابات هذا التدفق من شاشة الاختيار (أزرار عدد جاهز أو تأشير
    يدوي). بلا حد أقصى هنا — الحد الأقصى (10) خاص فقط بكتابة الأرقام
    يدوياً بخانة نصية، وليس باختيار 100 أو الكل من القائمة."""
    flow = _FLOWS.get(owner_id)
    if not flow:
        return
    flow["accounts"] = list(found)
    await _ask_message(update, context, owner_id)


# ==================== الخطوة 3: نص الرسالة ====================
async def _ask_message(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    flow = _FLOWS.get(owner_id)
    if not flow:
        return
    context.user_data["step"] = NB_MSG_STEP
    text = (f"✅ عدد الحسابات: <b>{len(flow['accounts'])}</b>\n"
            f"عدد المحادثات المختار لكل حساب: <b>{_conv_count_label(flow['conv_count'])}</b>\n\n"
            "✏️ أرسل الآن نص الرسالة الواحدة التي ستُرسَل من كل هذه الأرقام:")
    query = update.callback_query
    if query:
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML,
                                          reply_markup=_kb([[("❌ إلغاء", "numbcancel")]]))
            return
        except Exception:
            pass
    await context.bot.send_message(update.effective_chat.id, text, parse_mode=ParseMode.HTML,
                                   reply_markup=_kb([[("❌ إلغاء", "numbcancel")]]))


async def handle_numbc_msg_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    owner_id = update.effective_user.id
    context.user_data.pop("step", None)
    flow = _FLOWS.get(owner_id)
    if not flow:
        await update.message.reply_text("⚠️ انتهت صلاحية هذا التدفق، ابدأ من جديد.")
        return
    text = (update.message.text or "").strip()
    if not text:
        await update.message.reply_text("⚠️ أرسل نصاً غير فارغ.")
        context.user_data["step"] = NB_MSG_STEP
        return
    flow["message"] = text
    await _show_batch_confirm(update, context, owner_id)


# ==================== التأكيد، ثم الإرسال التلقائي ====================
async def _show_batch_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    flow = _FLOWS[owner_id]
    text = (
        "📨 <b>تأكيد الإرسال</b>\n\n"
        f"عدد الحسابات: <b>{len(flow['accounts'])}</b>\n"
        f"عدد المحادثات لكل حساب: <b>{_conv_count_label(flow['conv_count'])}</b>\n\n"
        f"━━━━━━━━━━\n<b>نص الرسالة:</b>\n{tg_html_escape(flow['message'])}\n━━━━━━━━━━\n\n"
        "سيُرسل تلقائياً من كل حساب لأحدث محادثاته بالعدد أعلاه، حساباً بعد الآخر، "
        "بفاصل بضع ثوانٍ بين كل رسالة لتقليل خطر تقييد الحساب."
    )
    rows = [[("🚀 بدء الإرسال", "numbsend")], [("✏️ تعديل الرسالة", "numbedit")],
            [("❌ إلغاء", "numbcancel")]]
    query = update.callback_query
    if query:
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=_kb(rows))
            return
        except Exception:
            pass
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=_kb(rows))


async def numbc_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    data = query.data

    if data == "numbcancel":
        flow0 = _FLOWS.get(owner_id)
        origin_rid = (flow0 or {}).get("origin_rid")
        await query.answer("❌ أُلغي.")
        await _cleanup_flow(owner_id)
        _PICKERS.pop(owner_id, None)
        context.user_data.pop("step", None)
        if origin_rid:
            from telegram_bot.numbers_import import numbers_router as _nr
            query.data = f"numn:{origin_rid}"
            await _nr(update, context)
            return
        try:
            await query.edit_message_text("❌ تم إلغاء العملية.",
                                          reply_markup=_kb([[("🔙 الأرقام", "numbers_browse")]]))
        except Exception:
            pass
        return

    flow = _FLOWS.get(owner_id)

    if data.startswith("numbconv:"):
        if not flow:
            await query.answer("⚠️ انتهت صلاحية هذا التدفق، ابدأ من جديد.", show_alert=True)
            return
        part = data.split(":", 1)[1]
        if part == "custom":
            await query.answer()
            context.user_data["step"] = NB_COUNT_STEP
            await query.edit_message_text(
                "✏️ أرسل عدد المحادثات الذي تريده (مثلاً <code>50</code>)، أو أرسل <code>الكل</code>.",
                parse_mode=ParseMode.HTML, reply_markup=_kb([[("❌ إلغاء", "numbcancel")]]))
            return
        await query.answer()
        flow["conv_count"] = None if part == "all" else int(part)
        await _after_conv_count_chosen(update, context, owner_id)
        return

    if not flow:
        await query.answer("⚠️ انتهت صلاحية هذا التدفق، ابدأ من جديد.", show_alert=True)
        return

    if data == "numbsend":
        await query.answer("🚀 جاري الإرسال...")
        # في الخلفية: الإرسال الطويل (آلاف الرسائل) لا يجمّد البوت عن بقية الأعضاء
        context.application.create_task(_run_batch(update, context, owner_id))
        return

    if data == "numbedit":
        await query.answer()
        context.user_data["step"] = NB_MSG_STEP
        await query.edit_message_text("✏️ أرسل نص الرسالة الجديد:",
                                      reply_markup=_kb([[("❌ إلغاء", "numbcancel")]]))
        return


async def _run_batch(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    """يمرّ تلقائياً على كل حساب في الطابور: يجلب محادثاته، يرسل الرسالة
    لأحدثها بالعدد المختار بالخطوة الأولى، ثم ينتقل للحساب التالي."""
    flow = _FLOWS.get(owner_id)
    if not flow:
        return
    chat_id = update.effective_chat.id
    db = _numbers_load()
    conv_count = flow["conv_count"]
    message = flow["message"]
    accounts = list(flow["accounts"])
    try:
        from telethon.errors import FloodWaitError
    except Exception:
        FloodWaitError = Exception

    results = []
    for rid in accounts:
        if _FLOWS.get(owner_id) is not flow:          # ألغاه المالك أثناء الإرسال
            break
        client, phone, dialogs, error = await _connect_and_fetch(rid, db)
        if error:
            results.append({"phone": phone, "sent": 0, "failed": 0, "note": error})
            await context.bot.send_message(chat_id, f"⏭ تخطّي رقم {tg_html_escape(phone)}: {tg_html_escape(error)}",
                                           parse_mode=ParseMode.HTML)
            continue
        targets = dialogs if conv_count is None else dialogs[:conv_count]
        status_msg = await context.bot.send_message(
            chat_id, f"🚀 <b>{tg_html_escape(phone)}</b>: جاري الإرسال... 0/{len(targets)}",
            parse_mode=ParseMode.HTML)
        sent, failed = [], []
        for i, d in enumerate(targets, 1):
            if _FLOWS.get(owner_id) is not flow:
                failed.append(f"أُوقف الإرسال يدوياً عند {i - 1}/{len(targets)}")
                break
            try:
                await client.send_message(d["id"], message)
                sent.append(d["name"])
            except FloodWaitError as exc:
                wait_s = int(getattr(exc, "seconds", 30))
                if wait_s > 120:
                    failed.append(f"{d['name']} (توقّف الحساب مؤقتاً، أُلغي الباقي لهذا الرقم)")
                    break
                await asyncio.sleep(wait_s + 1)
                try:
                    await client.send_message(d["id"], message)
                    sent.append(d["name"])
                except Exception:
                    failed.append(d["name"])
            except Exception as exc:
                logger.warning("numbc send failed to %s (%s)", d.get("id"), type(exc).__name__)
                failed.append(d["name"])
            if i % _PROGRESS_EVERY == 0 or i == len(targets):
                try:
                    await status_msg.edit_text(
                        f"🚀 {tg_html_escape(phone)}: جاري الإرسال... {i}/{len(targets)}",
                        parse_mode=ParseMode.HTML)
                except Exception:
                    pass
            if i < len(targets):
                await asyncio.sleep(random.uniform(*_SEND_DELAY_RANGE))
        try:
            await client.disconnect()
        except Exception:
            pass
        lines = [f"✅ <b>{tg_html_escape(phone)}</b>: نجح {len(sent)} / فشل {len(failed)}"]
        if failed:
            lines.append("❌ فشل لـ: " + ", ".join(tg_html_escape(n) for n in failed[:10]))
            if len(failed) > 10:
                lines.append(f"… و{len(failed) - 10} آخرين")
        try:
            await status_msg.edit_text("\n".join(lines), parse_mode=ParseMode.HTML)
        except Exception:
            pass
        results.append({"phone": phone, "sent": len(sent), "failed": len(failed), "note": ""})

    await _cleanup_flow(owner_id)
    if not results:
        await context.bot.send_message(chat_id, "ℹ️ لم يُرسل شيء.")
        return
    lines = ["✅ <b>انتهى الإرسال من كل الحسابات</b>", ""]
    total_sent = total_failed = 0
    for r in results:
        total_sent += r["sent"]; total_failed += r["failed"]
        tail = f" — {tg_html_escape(r['note'])}" if r.get("note") else ""
        lines.append(f"📱 {tg_html_escape(r['phone'])}: نجح {r['sent']} / فشل {r['failed']}{tail}")
    lines.append(f"\nالإجمالي: نجح <b>{total_sent}</b> — فشل <b>{total_failed}</b>")
    await context.bot.send_message(chat_id, "\n".join(lines), parse_mode=ParseMode.HTML,
                                   reply_markup=_kb([[("🔙 الأرقام", "numbers_browse")]]))


__all__ = [name for name in globals() if not name.startswith("__")]
