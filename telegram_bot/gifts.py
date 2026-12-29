"""إرسال هدايا تيليجرام من رصيد نجوم البوت (للمالك فقط)."""

import httpx
from telegram.ext import ApplicationHandlerStop
from telegram_bot.core import *

_KEY = "gift_send"


async def _api(context, method: str, params: dict = None):
    """نداء مباشر لـ Bot API (الإصدار 20.7 من المكتبة لا يدعم الهدايا)."""
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(f"{context.bot.base_url}/{method}", json=params or {})
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "خطأ غير معروف"))
    return data["result"]


def _kb(rows):
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows])


_CANCEL = [[("❌ إلغاء", "gft:cancel")]]


def _confirm_text(state: dict) -> str:
    return (f"تأكيد الإرسال؟\n\n🎁 الهدية: {state['label']}\n👤 المستلم: {state['user_id']}\n"
            f"💬 الرسالة: {state.get('text') or '—'}\n\nسيُخصم {state['price']} ⭐ من رصيد البوت."
            + (f"\nمع الترقية: {state['price'] + state['upgrade']} ⭐." if state.get("upgrade") else ""))


def _confirm_kb(state: dict):
    rows = [[("✅ إرسال", "gft:send")]]
    if state.get("upgrade"):
        total = state["price"] + state["upgrade"]
        rows.append([(f"💎 إرسال مع الترقية ({total} ⭐)", "gft:send:up")])
    return _kb(rows + _CANCEL)


async def gift_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id != OWNER_ID:
        await query.answer("🚫 مالك فقط.", show_alert=True)
        return
    await query.answer()
    action = query.data.split(":")

    if action[1] == "menu":
        context.user_data.pop(_KEY, None)
        for key in ("step", "mode", "store_action"):
            context.user_data.pop(key, None)
        try:
            balance = (await _api(context, "getMyStarBalance"))["amount"]
            gifts = (await _api(context, "getAvailableGifts"))["gifts"]
        except Exception as exc:
            logger.warning("gift menu failed: %s", type(exc).__name__)
            await query.edit_message_text("⚠️ تعذر جلب الرصيد أو الهدايا. حاول بعد قليل.",
                                          reply_markup=_kb([[("🔙 لوحة المالك", "owner_panel")]]))
            return
        rows = [[(f"{g['sticker'].get('emoji', '🎁')} {g['star_count']} ⭐", f"gft:pick:{g['id']}")]
                for g in sorted(gifts, key=lambda g: g["star_count"])
                if g.get("remaining_count", 1) > 0]
        rows.append([("🔙 لوحة المالك", "owner_panel")])
        await query.edit_message_text(f"🎁 إرسال هدية\n\nرصيد البوت: {balance} ⭐\nاختر الهدية:",
                                      reply_markup=_kb(rows))

    elif action[1] == "pick":
        try:
            gifts = (await _api(context, "getAvailableGifts"))["gifts"]
        except Exception:
            gifts = []
        gift = next((g for g in gifts if g["id"] == action[2]), None)
        if not gift:
            await query.edit_message_text("⚠️ الهدية غير متاحة.", reply_markup=_kb([[("🔙 رجوع", "gft:menu")]]))
            return
        context.user_data[_KEY] = {"step": "user", "gift_id": gift["id"], "price": gift["star_count"],
                                   "upgrade": gift.get("upgrade_star_count"),
                                   "label": f"{gift['sticker'].get('emoji', '🎁')} ({gift['star_count']} ⭐)"}
        await query.edit_message_text("👤 أرسل الآيدي الرقمي للمستلم.", reply_markup=_kb(_CANCEL))

    elif action[1] == "notext":
        state = context.user_data.get(_KEY)
        if state and state["step"] == "text":
            state["step"] = "confirm"
            await query.edit_message_text(_confirm_text(state), reply_markup=_confirm_kb(state))

    elif action[1] == "send":
        # pop قبل الإرسال حتى لا تُرسل الهدية مرتين عند الضغط المكرر
        state = context.user_data.pop(_KEY, None)
        if not state or state["step"] != "confirm":
            return
        params = {"user_id": state["user_id"], "gift_id": state["gift_id"]}
        if state.get("text"):
            params["text"] = state["text"]
        stars, label = state["price"], state["label"]
        if action[2:] == ["up"] and state.get("upgrade"):
            params["pay_for_upgrade"] = True
            stars += state["upgrade"]
            label = f"{label} مع الترقية"
        back = _kb([[("🎁 هدية أخرى", "gft:menu")], [("🔙 لوحة المالك", "owner_panel")]])
        await query.edit_message_text("⏳ جارٍ الإرسال...")
        try:
            await _api(context, "sendGift", params)
        except RuntimeError as exc:
            await query.edit_message_text(f"❌ رفض تيليجرام الإرسال:\n{exc}", reply_markup=back)
            return
        except Exception:
            await query.edit_message_text(
                "⚠️ انقطع الاتصال ولا يمكن التأكد من الإرسال. افحص سجل نجوم البوت قبل إعادة المحاولة.",
                reply_markup=back)
            return
        logger.info("owner gift sent: user=%s gift=%s stars=%s",
                    state["user_id"], state["gift_id"], stars)
        await query.edit_message_text(f"✅ تم إرسال {label} إلى {state['user_id']}.", reply_markup=back)

    else:  # cancel
        context.user_data.pop(_KEY, None)
        await query.edit_message_text("❌ تم الإلغاء.",
                                      reply_markup=_kb([[("🔙 لوحة المالك", "owner_panel")]]))


async def gift_clear(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """أي زر خارج قسم الهدايا يلغي العملية المعلقة."""
    if not (update.callback_query.data or "").startswith("gft:"):
        context.user_data.pop(_KEY, None)


async def gift_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = context.user_data.get(_KEY)
    if update.effective_user.id != OWNER_ID or not state or state["step"] not in ("user", "text"):
        return
    message = update.effective_message
    value = (message.text or "").strip()
    if state["step"] == "user":
        if not value.isdecimal():
            await message.reply_text("⚠️ أرسل آيدي رقمي صحيح.", reply_markup=_kb(_CANCEL))
        else:
            state.update(user_id=int(value), step="text")
            await message.reply_text("💬 أرسل رسالة ترافق الهدية (حتى 128 حرفاً)، أو تخطَّ.",
                                     reply_markup=_kb([[("⏭ بدون رسالة", "gft:notext")]] + _CANCEL))
    elif len(value) > 128:
        await message.reply_text("⚠️ الرسالة أطول من 128 حرفاً.", reply_markup=_kb(_CANCEL))
    else:
        state.update(text=value, step="confirm")
        await message.reply_text(_confirm_text(state), reply_markup=_confirm_kb(state))
    raise ApplicationHandlerStop
