"""إرسال رسالة من رقم (أو عدة أرقام) إلى محادثاته الخاصة الموجودة فعلاً.

الفكرة: يختار المالك رقماً واحداً — أو عدة أرقام معاً (2، 3 أو أكثر) —
يجلب له البوت لكل رقم قائمة بأسماء محادثاته الخاصة، المالك يؤشر يدوياً من
يصله الرسالة لكل رقم على حدة (أو يحدد الكل)، ثم تُرسل بفاصل زمني بين كل
رسالة والأخرى لتقليل احتمال تقييد الحساب. عند عدة أرقام يمر البوت عليها
تلقائياً واحداً بعد الآخر بنفس الرسالة، بدل ما يرجع المالك يفتح كل رقم من
القائمة يدوياً. التأشير على المستلمين يبقى يدوياً من المالك بكل الحالات.
"""

import asyncio
import re
import random

from telegram_bot.core import *
from telegram_bot.numbers_import import _load as _numbers_load
from telegram_bot.numbers_import import _save as _numbers_save

_PAGE_SIZE = 10
_SEND_DELAY_RANGE = (3.0, 6.0)   # ثواني بين كل رسالة والأخرى
_MAX_DIALOGS = None      # بلا حد: يجلب كل محادثات الرقم
_PROGRESS_EVERY = 10
_MAX_ACCOUNTS = 10
_PICK_PAGE_SIZE = 15

NB_MSG_STEP = "numbc_msg_input"
NB_LIST_STEP = "numbcm_list_input"
NB_COUNT_STEP = "numbcn_input"

# حالة كل مالك أثناء هذا التدفق (عميل Telethon حي + قائمة المحادثات المؤشَّرة
# للحساب الحالي + طابور بقية الأرقام عند وضع «عدة أرقام»). لا تُحفظ على
# القرص عمداً: جلسة مؤقتة لمدة التحضير والإرسال فقط.
_FLOWS: Dict[int, dict] = {}

# حالة شاشة «اختيار من قائمة» (اختيار الأرقام بالصح/الخطأ قبل بدء وضع عدة
# أرقام) لكل مالك: كل الأرقام المؤهلة + المُحدَّد منها + الصفحة الحالية.
# لا تُحفظ على القرص عمداً أيضاً، مؤقتة لمدة التحضير فقط.
_PICKERS: Dict[int, dict] = {}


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


# ==================== وضع رقم واحد (من شاشة الرقم مباشرة) ====================
async def numbc_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    rid = query.data.split(":", 1)[1]
    await query.answer()
    await query.edit_message_text("⏳ يتم جلب محادثات هذا الرقم...")
    await _cleanup_flow(owner_id)
    db = _numbers_load()
    client, phone, dialogs, error = await _connect_and_fetch(rid, db)
    if error:
        await query.edit_message_text(error, reply_markup=_kb([[("🔙 رجوع", f"numn:{rid}")]]))
        return
    _FLOWS[owner_id] = {"mode": "single", "rid": rid, "phone": phone, "client": client,
                        "dialogs": dialogs, "selected": set(), "page": 0, "message": "",
                        "queue": [], "results": []}
    await _show_pick(update, context, owner_id)


# ==================== وضع عدة أرقام ====================
async def numbcm_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """شاشة اختيار طريقة تحديد الأرقام: من قائمة بالصح/الخطأ، أو كتابة يدوية."""
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.answer()
    await query.edit_message_text(
        "📨 <b>رسالة من عدة أرقام</b>\n\nكيف تريد تحديد الأرقام؟",
        parse_mode=ParseMode.HTML,
        reply_markup=_kb([[("📋 اختيار من قائمة", "numpick:start")],
                          [("✏️ كتابة الأرقام يدوياً", "numbcm_manual")],
                          [("🔙 رجوع", "numbers_browse")]]))


async def numbcm_manual_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.answer()
    context.user_data["step"] = NB_LIST_STEP
    await query.edit_message_text(
        f"✏️ <b>كتابة الأرقام يدوياً</b>\n\n"
        f"أرسل أرقام الهواتف اللي تريدها (رقم بكل سطر أو مفصولة بفاصلة)، بحد أقصى {_MAX_ACCOUNTS} أرقام.\n"
        "يكفي آخر أرقام الهاتف المسجّل، ما تحتاج كتابته كامل.\n\n"
        "مثال:\n<code>+964790...\n+964770...</code>",
        parse_mode=ParseMode.HTML, reply_markup=_kb([[("🔙 رجوع", "numbcm_start")]]))


async def handle_numbcm_list_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    owner_id = update.effective_user.id
    context.user_data.pop("step", None)
    db = _numbers_load()
    found, not_found = _resolve_rids(update.message.text or "", db["records"])
    if not found:
        context.user_data["step"] = NB_LIST_STEP
        await update.message.reply_text(
            "⚠️ ما قدرت أطابق أي رقم. تأكد إنه محفوظ هنا وأعد الإرسال.",
            reply_markup=_kb([[("🔙 رجوع", "numbers_browse")]]))
        return
    found = found[:_MAX_ACCOUNTS]
    await _start_multi_flow(update, context, owner_id, found, not_found)


async def _start_multi_flow(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int,
                             found: list, not_found: list | None = None) -> None:
    """يبدأ تدفق «عدة أرقام» بعد تحديد الأرقام (سواء من الكتابة اليدوية أو
    من شاشة الاختيار)، وينتقل مباشرة لطلب نص الرسالة."""
    await _cleanup_flow(owner_id)
    _FLOWS[owner_id] = {"mode": "multi", "queue": list(found), "message": "", "results": [],
                        "rid": None, "phone": None, "client": None, "dialogs": [], "selected": set(), "page": 0}
    note = ""
    if not_found:
        note = "\n⚠️ لم يتطابق: " + ", ".join(not_found[:10])
    context.user_data["step"] = NB_MSG_STEP
    text = (f"✅ تم تحديد {len(found)} رقم.{note}\n\n"
            "✏️ أرسل الآن نص الرسالة الواحدة التي ستُرسَل من كل هذه الأرقام (كل رقم لمحادثاته التي تختارها منه):")
    query = update.callback_query
    if query:
        try:
            await query.edit_message_text(text, reply_markup=_kb([[("❌ إلغاء", "numbcancel")]]))
            return
        except Exception:
            pass
    await context.bot.send_message(update.effective_chat.id, text, reply_markup=_kb([[("❌ إلغاء", "numbcancel")]]))


# -------------------- شاشة اختيار من قائمة (صح/خطأ) --------------------
async def numpick_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.answer()
    db = _numbers_load()
    rids = _eligible_broadcast_rids(db["records"])
    if not rids:
        await query.edit_message_text("📭 لا توجد أرقام بجلسة فعالة الآن.",
                                      reply_markup=_kb([[("🔙 رجوع", "numbcm_start")]]))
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
    rows.append([("🔟 أول 10", "numpick:q:10"), ("5️⃣0️⃣ أول 50", "numpick:q:50")])
    rows.append([("💯 أول 100", "numpick:q:100"), ("🚀 كل الحسابات", "numpick:q:all")])
    rows.append([("✅ تحديد الكل", "numpick:all"), ("◻️ إلغاء الكل", "numpick:none")])
    rows.append([(f"➡️ متابعة ({len(selected)} مُحدَّد)", "numpick:go")])
    rows.append([("❌ إلغاء", "numbers_browse")])
    text = (f"📋 <b>اختيار أرقام للإرسال منها</b>\n\n"
            f"الإجمالي: <b>{len(rids)}</b> رقم قابل للإرسال — صفحة {page + 1}/{pages}\n"
            f"مُحدَّد حالياً: <b>{len(selected)}</b>\n\n"
            "أشّر ✅ على الأرقام التي تريدها، أو اضغط «تحديد الكل» لتحديدها جميعاً، ثم اضغط «متابعة».")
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
        await _start_multi_flow(update, context, owner_id, found)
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
        await _start_multi_flow(update, context, owner_id, found)
        return


async def _begin_next_account(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    """يأخذ أول رقم من الطابور (وضع عدة أرقام) ويجلب محادثاته ويعرضها."""
    flow = _FLOWS.get(owner_id)
    if not flow:
        return
    if flow.get("client"):
        try:
            await flow["client"].disconnect()
        except Exception:
            pass
        flow["client"] = None
    db = _numbers_load()
    chat_id = update.effective_chat.id
    while flow["queue"]:
        rid = flow["queue"].pop(0)
        client, phone, dialogs, error = await _connect_and_fetch(rid, db)
        if error:
            flow["results"].append({"phone": phone, "sent": 0, "failed": 0, "note": error})
            await context.bot.send_message(chat_id, f"⏭ تخطّي رقم {phone}: {error}")
            continue
        flow.update({"rid": rid, "phone": phone, "client": client, "dialogs": dialogs,
                    "selected": set(), "page": 0})
        await context.bot.send_message(
            chat_id, f"📨 الرقم الحالي: <b>{tg_html_escape(phone)}</b> — اختر مستلميه",
            parse_mode=ParseMode.HTML)
        await _show_pick(update, context, owner_id, fresh=True)
        return
    await _finish_multi(update, context, owner_id)


async def _finish_multi(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    flow = _FLOWS.get(owner_id)
    results = (flow or {}).get("results", [])
    await _cleanup_flow(owner_id)
    chat_id = update.effective_chat.id
    if not results:
        await context.bot.send_message(chat_id, "ℹ️ لم يُرسل شيء.")
        return
    lines = ["✅ <b>انتهى الإرسال من كل الأرقام</b>", ""]
    total_sent = total_failed = 0
    for r in results:
        total_sent += r["sent"]; total_failed += r["failed"]
        tail = f" — {tg_html_escape(r['note'])}" if r.get("note") else ""
        lines.append(f"📱 {tg_html_escape(r['phone'])}: نجح {r['sent']} / فشل {r['failed']}{tail}")
    lines.append(f"\nالإجمالي: نجح <b>{total_sent}</b> — فشل <b>{total_failed}</b>")
    await context.bot.send_message(chat_id, "\n".join(lines), parse_mode=ParseMode.HTML,
                                   reply_markup=_kb([[("🔙 الأرقام", "numbers_browse")]]))


# ==================== شاشة اختيار المستلمين (مشتركة) ====================
async def _show_pick(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int, fresh: bool = False) -> None:
    flow = _FLOWS.get(owner_id)
    if not flow:
        return
    dialogs, selected, page = flow["dialogs"], flow["selected"], flow["page"]
    pages = max(1, (len(dialogs) + _PAGE_SIZE - 1) // _PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    flow["page"] = page
    chunk = list(enumerate(dialogs))[page * _PAGE_SIZE:(page + 1) * _PAGE_SIZE]
    rows = []
    for i, d in chunk:
        mark = "☑️" if i in selected else "⬜️"
        rows.append([(f"{mark} {_dialog_label(d)}"[:60], f"numbt:{i}")])
    nav = []
    if page > 0:
        nav.append(("◀️ السابق", "numbp:prev"))
    if page + 1 < pages:
        nav.append(("التالي ▶️", "numbp:next"))
    if nav:
        rows.append(nav)
    rows.append([("🚀 كل المحادثات (طقة واحدة)", "numbsel:allgo")])
    rows.append([("🕘 آخر 5", "numbsel:last:5"), ("🕘 آخر 10", "numbsel:last:10")])
    rows.append([("🕘 آخر 100", "numbsel:last:100"), ("🕘 آخر 1000", "numbsel:last:1000")])
    rows.append([("🔢 عدد أو نطاق مخصص (50 أو 10-50)", "numbsel:custom")])
    rows.append([("✅ تحديد الكل", "numbsel:all"), ("◻️ إلغاء الكل", "numbsel:none")])
    label = f"➡️ متابعة ({len(selected)} مُحدَّد)" if flow["mode"] == "single" else f"➡️ إرسال لهذا الرقم ({len(selected)} مُحدَّد)"
    rows.append([(label, "numbnext")])
    if flow["mode"] == "multi" and flow["queue"]:
        rows.append([("⏭ تخطي هذا الرقم", "numbskip")])
    rows.append([("❌ إلغاء الكل وإيقاف", "numbcancel")])
    text = (f"📨 <b>رسالة من رقم {tg_html_escape(flow['phone'])}</b>\n\n"
            f"عدد محادثاته: <b>{len(dialogs)}</b> — صفحة {page + 1}/{pages}\n"
            f"مُحدَّد حالياً: <b>{len(selected)}</b>\n\n"
            "أشّر على من تريد إرسال الرسالة له، أو اختر «آخر 5 / 10 / 100 / 1000» أو «عدد مخصص» (مثلاً 50)، ثم اضغط إرسال.")
    query = update.callback_query
    if query and not fresh:
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=_kb(rows))
            return
        except Exception:
            pass
    await context.bot.send_message(update.effective_chat.id, text, parse_mode=ParseMode.HTML,
                                   reply_markup=_kb(rows))


async def numbc_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    owner_id = update.effective_user.id
    if owner_id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    data = query.data
    flow = _FLOWS.get(owner_id)

    if data == "numbcancel":
        await query.answer("❌ أُلغي.")
        rid = flow["rid"] if flow else None
        mode = flow["mode"] if flow else None
        await _cleanup_flow(owner_id)
        if mode == "single" and rid:
            from telegram_bot.numbers_import import numbers_router as _nr
            query.data = f"numn:{rid}"
            await _nr(update, context)
        return

    if not flow:
        await query.answer("⚠️ انتهت صلاحية هذا التدفق، ابدأ من جديد.", show_alert=True)
        return

    if data.startswith("numbt:"):
        idx = int(data.split(":", 1)[1])
        if idx in flow["selected"]:
            flow["selected"].discard(idx)
        else:
            flow["selected"].add(idx)
        await query.answer()
        await _show_pick(update, context, owner_id)
        return

    if data.startswith("numbp:"):
        flow["page"] += 1 if data.endswith("next") else -1
        await query.answer()
        await _show_pick(update, context, owner_id)
        return

    if data == "numbsel:allgo":          # تحديد كل المحادثات + المتابعة مباشرة بضغطة واحدة
        flow["selected"] = set(range(len(flow["dialogs"])))
        data = "numbnext"

    if data == "numbsel:custom":
        await query.answer()
        context.user_data["step"] = NB_COUNT_STEP
        await query.edit_message_text(
            f"🔢 عدد محادثات هذا الرقم: <b>{len(flow['dialogs'])}</b> (الأحدث مراسلةً أولاً)\n\n"
            "أرسل <b>عدداً</b> لأختار آخر محادثاتك بهذا العدد، مثلاً <code>50</code>\n"
            "أو <b>نطاقاً</b> من رقم إلى رقم، مثلاً <code>10-50</code> (من الشخص 10 إلى الشخص 50).\n"
            "أو أرسل <code>الكل</code>.",
            parse_mode=ParseMode.HTML, reply_markup=_kb([[("↩️ رجوع للقائمة", "numbsel:back")]]))
        return

    if data == "numbsel:back":
        context.user_data.pop("step", None)
        await query.answer()
        await _show_pick(update, context, owner_id)
        return

    if data.startswith("numbsel:last:"):
        try:
            n = max(1, int(data.rsplit(":", 1)[1]))
        except ValueError:
            n = 10
        flow["selected"] = set(range(min(n, len(flow["dialogs"]))))     # الأحدث مراسلة هم الأوائل
        await query.answer(f"✅ تم تحديد آخر {min(n, len(flow['dialogs']))} محادثة")
        await _show_pick(update, context, owner_id)
        return

    if data.startswith("numbsel:"):
        flow["selected"] = set(range(len(flow["dialogs"]))) if data.endswith("all") else set()
        await query.answer()
        await _show_pick(update, context, owner_id)
        return

    if data == "numbskip":
        await query.answer("⏭ تخطّيت هذا الرقم.")
        flow["results"].append({"phone": flow["phone"], "sent": 0, "failed": 0, "note": "تم تخطيه"})
        await _begin_next_account(update, context, owner_id)
        return

    if data == "numbnext":
        if not flow["selected"]:
            await query.answer("⚠️ أشّر على شخص واحد على الأقل.", show_alert=True)
            return
        await query.answer()
        if flow["mode"] == "single":
            context.user_data["step"] = NB_MSG_STEP
            await query.edit_message_text(
                f"✏️ أرسل نص الرسالة التي ستُرسَل لـ <b>{len(flow['selected'])}</b> شخص من رقم "
                f"{tg_html_escape(flow['phone'])}:",
                parse_mode=ParseMode.HTML, reply_markup=_kb([[("❌ إلغاء", "numbcancel")]]))
        else:
            await _show_confirm(update, context, owner_id)
        return

    if data == "numbsend":
        await query.answer("🚀 جاري الإرسال...")
        # في الخلفية: الإرسال الطويل (آلاف الرسائل) لا يجمّد البوت عن بقية الأعضاء
        context.application.create_task(_do_send(update, context, owner_id))
        return

    if data == "numbedit":
        await query.answer()
        context.user_data["step"] = NB_MSG_STEP
        await query.edit_message_text("✏️ أرسل نص الرسالة الجديد:",
                                      reply_markup=_kb([[("❌ إلغاء", "numbcancel")]]))
        return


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
    if flow["mode"] == "multi" and not flow.get("rid"):
        # أول مرة بوضع عدة أرقام: الرسالة الآن جاهزة، نبدأ بأول رقم بالطابور.
        await _begin_next_account(update, context, owner_id)
        return
    await _send_confirm_text(update, context, owner_id)


def _parse_count_or_range(text: str, total: int):
    """يحوّل نص المالك إلى (من، إلى) بترقيم يبدأ من 1 (الأحدث مراسلةً = 1). None إن لم يُفهم."""
    t = (text or "").strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))
    if t.casefold() in {"الكل", "كل", "all"}:
        return 1, total
    m = re.fullmatch(r"(\d+)\s*[-–—~:]\s*(\d+)", t)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a > b:
            a, b = b, a
        return max(1, a), min(b, total)
    if re.fullmatch(r"\d+", t):
        return 1, min(int(t), total)
    return None


async def handle_numbc_count_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    owner_id = update.effective_user.id
    flow = _FLOWS.get(owner_id)
    if not flow:
        context.user_data.pop("step", None)
        await update.message.reply_text("⚠️ انتهت صلاحية هذا التدفق، ابدأ من جديد.")
        return
    total = len(flow["dialogs"])
    parsed = _parse_count_or_range(update.message.text or "", total)
    if not parsed or parsed[0] > total or parsed[1] < 1:
        await update.message.reply_text(
            f"⚠️ لم أفهم. أرسل عدداً بين 1 و{total} مثل 50، أو نطاقاً مثل 10-50، أو الكل.")
        return                                   # يبقى الـ step لإعادة المحاولة
    context.user_data.pop("step", None)
    start, end = parsed
    flow["selected"] = set(range(start - 1, end))
    flow["page"] = 0
    await update.message.reply_text(
        f"✅ تم تحديد <b>{len(flow['selected'])}</b> محادثة (من {start} إلى {end}).",
        parse_mode=ParseMode.HTML)
    await _show_pick(update, context, owner_id, fresh=True)


async def _send_confirm_text(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    flow = _FLOWS[owner_id]
    names = [_dialog_label(flow["dialogs"][i]) for i in sorted(flow["selected"])[:10]]
    preview = "\n".join(f"• {n}" for n in names)
    more = f"\n… و{len(flow['selected']) - 10} آخرين" if len(flow["selected"]) > 10 else ""
    await update.message.reply_text(
        f"📨 <b>تأكيد الإرسال</b>\n\nمن رقم: {tg_html_escape(flow['phone'])}\n"
        f"عدد المستلمين: <b>{len(flow['selected'])}</b>\n\n{tg_html_escape(preview)}{more}\n\n"
        f"━━━━━━━━━━\n<b>نص الرسالة:</b>\n{tg_html_escape(flow['message'])}\n━━━━━━━━━━\n\n"
        "سيُرسل بفاصل بضع ثوانٍ بين كل رسالة لتقليل خطر تقييد الحساب.",
        parse_mode=ParseMode.HTML,
        reply_markup=_kb([[("🚀 إرسال", "numbsend")], [("✏️ تعديل الرسالة", "numbedit")],
                          [("❌ إلغاء الكل وإيقاف", "numbcancel")]]))


async def _show_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    """وضع عدة أرقام: الرسالة مضبوطة مسبقاً، نعرض التأكيد مباشرة بعد التأشير."""
    flow = _FLOWS[owner_id]
    names = [_dialog_label(flow["dialogs"][i]) for i in sorted(flow["selected"])[:10]]
    preview = "\n".join(f"• {n}" for n in names)
    more = f"\n… و{len(flow['selected']) - 10} آخرين" if len(flow["selected"]) > 10 else ""
    query = update.callback_query
    rows = [[("🚀 إرسال", "numbsend")]]
    if flow["queue"]:
        rows.append([("⏭ تخطي هذا الرقم", "numbskip")])
    rows.append([("❌ إلغاء الكل وإيقاف", "numbcancel")])
    await query.edit_message_text(
        f"📨 <b>تأكيد الإرسال</b>\n\nمن رقم: {tg_html_escape(flow['phone'])}\n"
        f"عدد المستلمين: <b>{len(flow['selected'])}</b>\n\n{tg_html_escape(preview)}{more}\n\n"
        f"━━━━━━━━━━\n<b>نص الرسالة (ثابت لكل الأرقام):</b>\n{tg_html_escape(flow['message'])}\n━━━━━━━━━━",
        parse_mode=ParseMode.HTML, reply_markup=_kb(rows))


async def _do_send(update: Update, context: ContextTypes.DEFAULT_TYPE, owner_id: int) -> None:
    flow = _FLOWS.get(owner_id)
    if not flow:
        return
    client = flow["client"]
    targets = [flow["dialogs"][i] for i in sorted(flow["selected"])]
    message = flow["message"]
    chat_id = update.effective_chat.id
    status_msg = await context.bot.send_message(chat_id, f"🚀 جاري الإرسال... 0/{len(targets)}")
    sent, failed = [], []
    try:
        from telethon.errors import FloodWaitError
    except Exception:
        FloodWaitError = Exception
    for i, d in enumerate(targets, 1):
        if _FLOWS.get(owner_id) is not flow:        # ألغاه المالك أثناء الإرسال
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
                await status_msg.edit_text(f"🚀 جاري الإرسال... {i}/{len(targets)}")
            except Exception:
                pass
        if i < len(targets):
            await asyncio.sleep(random.uniform(*_SEND_DELAY_RANGE))

    mode, rid, phone = flow["mode"], flow["rid"], flow["phone"]
    lines = [f"✅ <b>انتهى الإرسال من رقم {tg_html_escape(phone)}</b>",
             f"نجح: <b>{len(sent)}</b> — فشل: <b>{len(failed)}</b>"]
    if failed:
        lines.append("\n❌ فشل الإرسال لـ:")
        lines += [f"• {tg_html_escape(n)}" for n in failed[:20]]
        if len(failed) > 20:
            lines.append(f"… و{len(failed) - 20} آخرين")
    try:
        await status_msg.edit_text("\n".join(lines), parse_mode=ParseMode.HTML)
    except Exception:
        await context.bot.send_message(chat_id, "\n".join(lines), parse_mode=ParseMode.HTML)

    if mode == "single":
        await _cleanup_flow(owner_id)
        await context.bot.send_message(chat_id, "🔙 رجعتك لقائمة الأرقام.",
                                       reply_markup=_kb([[("🔙 رجوع للرقم", f"numn:{rid}")]]))
        return
    flow["results"].append({"phone": phone, "sent": len(sent), "failed": len(failed), "note": ""})
    await _begin_next_account(update, context, owner_id)


__all__ = [name for name in globals() if not name.startswith("__")]
