"""شراء النجوم: الأسعار، طرق الدفع، إثبات التحويل، وإعدادات المالك."""
import uuid
from decimal import Decimal, ROUND_UP

import httpx
from telegram.ext import ApplicationHandlerStop

from telegram_bot.core import *

MIN_STARS = 50
MAX_STARS = 1_000_000
MASTER_IQD_PER_STAR = 30
# (من هذا العدد فأكثر، سعر النجمة بالدولار) — الأدنى 0.016
USD_TIERS = ((5000, "0.016"), (3000, "0.0165"), (1000, "0.0168"),
             (500, "0.017"), (100, "0.0172"), (MIN_STARS, "0.0175"))

# key: (الاسم، مفتاح العنوان، العملة)
METHODS = {
    "points": ("🪙 نقاط البوت", None, "POINTS"),
    "master": ("💳 ماستر", "master", "IQD"),
    "ton_usdt": ("💵 USDT على شبكة TON", "ton", "USDT"),
    "ton": ("💎 TON (GRAM)", "ton", "TON"),
    "bsc_usdt": ("💵 USDT (BEP20)", "bsc", "USDT"),
    "bnb": ("🟡 BNB (BEP20)", "bsc", "BNB"),
}
ADDRESSES = {"master": "رقم الماستر", "ton": "عنوان TON", "bsc": "عنوان BNB Smart Chain"}
_PRICE_SOURCES = {
    "TON": ("GRAMUSDT", "GRAM-USDT", "the-open-network"),  # TON صار اسمه GRAM
    "BNB": ("BNBUSDT", "BNB-USDT", "binancecoin"),
}
DISCOUNT_NOTE = "🎁 كلما ازداد عدد نجومك حصلت على خصم أكبر."


def usd_per_star(stars: int) -> Decimal:
    return next(Decimal(price) for start, price in USD_TIERS if stars >= start)


async def live_usd_price(coin: str):
    """سعر العملة بالدولار من Binance ثم OKX ثم CoinGecko، أو None."""
    binance, okx, gecko = _PRICE_SOURCES[coin]
    sources = (
        (f"https://api.binance.com/api/v3/ticker/price?symbol={binance}", lambda d: d["price"]),
        (f"https://www.okx.com/api/v5/market/ticker?instId={okx}", lambda d: d["data"][0]["last"]),
        (f"https://api.coingecko.com/api/v3/simple/price?ids={gecko}&vs_currencies=usd", lambda d: d[gecko]["usd"]),
    )
    async with httpx.AsyncClient(timeout=8) as client:
        for url, pick in sources:
            try:
                response = await client.get(url)
                response.raise_for_status()
                price = Decimal(str(pick(response.json())))
                if price > 0:
                    return price
            except Exception:
                logger.warning("Price source failed: %s", url)
    return None


async def quote(method: str, stars: int):
    """المبلغ المطلوب كنص، أو None إذا تعذر جلب سعر العملة."""
    currency = METHODS[method][2]
    if currency == "IQD":
        return f"{stars * MASTER_IQD_PER_STAR:,} دينار"
    usd = usd_per_star(stars) * stars
    if currency == "POINTS":  # نفس سعر USDT، يخصم من رصيد البوت
        return f"{usd.quantize(Decimal('0.01'), rounding=ROUND_UP)}$ من نقاطك"
    if currency == "USDT":
        return f"{usd.quantize(Decimal('0.01'), rounding=ROUND_UP)} USDT"
    price = await live_usd_price(currency)
    if price is None:
        return None
    step = Decimal("0.001") if currency == "TON" else Decimal("0.000001")
    return f"{(usd / price).quantize(step, rounding=ROUND_UP)} {'TON (GRAM)' if currency == 'TON' else currency}"


async def buy_prices_text() -> str:
    lines = ["📥 <b>أسعار شراء النجوم</b>", "",
             f"💳 ماستر: {MASTER_IQD_PER_STAR} دينار للنجمة",
             f"💵 USDT أو 🪙 نقاط البوت: ‏{usd_per_star(MIN_STARS)}$ للنجمة"]
    for coin, label in (("TON", "💎 TON (GRAM)"), ("BNB", "🟡 BNB")):
        price = await live_usd_price(coin)
        if price is None:
            lines.append(f"{label}: تعذر جلب السعر الآن")
        else:
            value = (usd_per_star(MIN_STARS) / price).quantize(Decimal("0.00000001"), rounding=ROUND_UP)
            lines.append(f"{label}: ‏{value} للنجمة (حسب السعر الحالي)")
    lines += ["", f"أقل طلب: {MIN_STARS} نجمة", DISCOUNT_NOTE]
    return "\n".join(lines)


def _addresses() -> dict:
    return load_config().get("star_pay_addresses") or {}


def _reset(context):
    context.user_data.pop("sbuy", None)
    if str(context.user_data.get("state", "")).startswith("sbuy_"):
        context.user_data.pop("state", None)


def _support_button():
    link = normalize_support_link(load_config().get("support_link"))
    if link:
        return InlineKeyboardButton("📞 تواصل مع الدعم", url=link)
    return InlineKeyboardButton("📞 تواصل مع الدعم", callback_data="support_link_unavailable")


def _kb(rows, back="stars_buy"):
    keys = [[InlineKeyboardButton(label, callback_data=data)] for label, data in rows]
    keys += [[_support_button()], [InlineKeyboardButton("🔙 رجوع", callback_data=back)]]
    return InlineKeyboardMarkup(keys)


async def stars_buy_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    data = query.data
    if data.startswith("sbuyadm:"):
        await _owner_decision(update, context)
        return
    if data.startswith("sbuyo"):
        await _owner_settings(update, context)
        return
    if data.startswith("sbuy:confirm:"):
        await _pay_with_points(update, context)
        return
    _reset(context)
    if data == "stars_buy":
        text = "📥 <b>شراء النجوم</b>\n\nاختر إحدى طرق الدفع:"
        markup = _kb([("🪙 نقاط البوت", "stars_buy:pay:points"), ("💳 ماستر", "stars_buy:pay:master"), ("💎 TON", "stars_buy:ton"),
                      ("🟡 BNB Smart Chain (BEP20)", "stars_buy:bep20")], back="stars_trade_menu")
    elif data in ("stars_buy:ton", "stars_buy:bep20"):
        keys = ("ton_usdt", "ton") if data.endswith("ton") else ("bsc_usdt", "bnb")
        text = "اختر العملة:"
        markup = _kb([(METHODS[k][0], f"stars_buy:pay:{k}") for k in keys])
    elif data.startswith("stars_buy:pay:") and data.rsplit(":", 1)[1] in METHODS:
        method = data.rsplit(":", 1)[1]
        restriction = get_any_restriction_message(get_user(uid))
        if restriction:
            text, markup = restriction, _kb([])
        elif method != "points" and not _addresses().get(METHODS[method][1]):
            text, markup = "⚠️ طريقة الدفع هذه غير متاحة حالياً.", _kb([])
        else:
            clear_pending_input(context, uid)
            context.user_data["sbuy"] = {"method": method}
            context.user_data["state"] = "sbuy_qty"
            text = f"⭐ كم نجمة تريد؟ أرسل العدد (أقل شيء {MIN_STARS}).\n\n{DISCOUNT_NOTE}"
            markup = _kb([])
    else:
        return
    await _safe_edit(query, text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def stars_buy_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """يستقبل العدد واليوزر وصورة الإثبات وعناوين المالك."""
    message, user = update.message, update.effective_user
    state = str(context.user_data.get("state", "")) if user and message else ""
    if not (state.startswith("sbuy_") or state == "stars_sell_amount"):
        return
    if not await maintenance_access_allowed(update) or not await check_forced_channel(update, context):
        raise ApplicationHandlerStop
    text = (message.text or "").strip()
    if state == "stars_sell_amount":  # العدد الذي يكتبه البائع بنفسه
        from telegram_bot.members import handle_stars_sell_text
        await handle_stars_sell_text(update, context, text)
        raise ApplicationHandlerStop
    if user.id != OWNER_ID and get_any_restriction_message(get_user(user.id)):
        _reset(context)
        return

    if state.startswith("sbuy_addr:"):
        key = state.split(":", 1)[1]
        if user.id == OWNER_ID and key in ADDRESSES and text:
            config = load_config()
            config["star_pay_addresses"] = {**_addresses(), key: "" if text == "حذف" else text[:200]}
            save_config(config)
            _reset(context)
            await message.reply_text("✅ تم الحفظ.", reply_markup=kb_single("🔙 رجوع", "sbuyo"))
        else:
            await message.reply_text("⚠️ أرسل العنوان كنص.")
        raise ApplicationHandlerStop

    order = context.user_data.get("sbuy")
    if not order or order.get("method") not in METHODS:
        _reset(context)
        return
    method = order["method"]

    if state == "sbuy_qty":
        if not (text.isdecimal() and len(text) <= 7 and MIN_STARS <= int(text) <= MAX_STARS):
            await message.reply_text(f"⚠️ أرسل عدداً صحيحاً من {MIN_STARS} إلى {MAX_STARS:,}.", reply_markup=_kb([]))
        else:
            order["stars"] = int(text)
            context.user_data["state"] = "sbuy_user"
            await message.reply_text("👤 أرسل يوزر الحساب الذي تريد استلام النجوم عليه (مثل @username).",
                                     reply_markup=_kb([]))
    elif state == "sbuy_user":
        name = text.lstrip("@")
        if not (4 <= len(name) <= 32 and name.isascii() and name.replace("_", "").isalnum()):
            await message.reply_text("⚠️ اليوزر غير صحيح، أرسله مثل @username.", reply_markup=_kb([]))
            raise ApplicationHandlerStop
        amount = await quote(method, order["stars"])
        if amount is None:
            await message.reply_text("⚠️ تعذر جلب سعر العملة الآن. حاول بعد قليل أو ادفع بـ USDT.",
                                     reply_markup=_kb([]))
            raise ApplicationHandlerStop
        if method == "points":
            order.update(username=name, amount=amount, id=uuid.uuid4().hex[:10],
                         cents=int((usd_per_star(order["stars"]) * order["stars"] * 100).to_integral_value(rounding=ROUND_UP)))
            context.user_data["state"] = "sbuy_confirm"
            balance = spendable_balance_cents(get_user(user.id)) / 100
            await message.reply_text(
                f"🧾 <b>طلبك</b>\n\n⭐ النجوم: <b>{order['stars']:,}</b>\n👤 إلى: @{name}\n"
                f"💰 السعر: {amount}\n🪙 رصيدك: {balance:.2f}$",
                parse_mode=ParseMode.HTML,
                reply_markup=_kb([("✅ تأكيد الشراء", f"sbuy:confirm:{order['id']}")]))
            raise ApplicationHandlerStop
        address = _addresses().get(METHODS[method][1])
        if not address:
            _reset(context)
            await message.reply_text("⚠️ طريقة الدفع هذه غير متاحة حالياً.", reply_markup=_kb([]))
            raise ApplicationHandlerStop
        order.update(username=name, amount=amount, at=time.time())
        context.user_data["state"] = "sbuy_proof"
        live = "\n⏱ السعر صالح لمدة 15 دقيقة." if METHODS[method][2] in ("TON", "BNB") else ""
        await message.reply_text(
            f"🧾 <b>طلبك</b>\n\n⭐ النجوم: <b>{order['stars']:,}</b>\n👤 إلى: @{name}\n"
            f"💰 المبلغ: <code>{amount}</code>\nالطريقة: {METHODS[method][0]}\n\n"
            f"أرسل المبلغ إلى:\n<code>{tg_html_escape(address)}</code>\n\n"
            f"ثم أرسل هنا <b>صورة (سكرين) إثبات التحويل</b>.{live}",
            parse_mode=ParseMode.HTML, reply_markup=_kb([]))
    elif state == "sbuy_confirm":
        await message.reply_text("اضغط «✅ تأكيد الشراء» أو «رجوع».", reply_markup=_kb([]))
    elif state == "sbuy_proof":
        document = message.document
        image_file = bool(document and str(document.mime_type or "").startswith("image/"))
        if not (message.photo or image_file):
            await message.reply_text("📸 أرسل صورة إثبات التحويل.", reply_markup=_kb([]))
        elif METHODS[method][2] in ("TON", "BNB") and time.time() - order["at"] > 3600:
            # مهلة ساعة للرفع؛ بعدها يعاد حساب السعر
            _reset(context)
            await message.reply_text("⌛ انتهت صلاحية السعر. إن كنت قد حولت المبلغ تواصل مع الدعم.",
                                     reply_markup=_kb([]))
        else:
            await _send_to_owner(context, message, user, order)
    raise ApplicationHandlerStop


async def _send_to_owner(context, message, user, order):
    order_id = uuid.uuid4().hex[:10]
    late = " ⚠️ بعد انتهاء الـ15 دقيقة" if (
        METHODS[order["method"]][2] in ("TON", "BNB") and time.time() - order["at"] > 900) else ""
    caption = (f"⭐ طلب شراء نجوم #{order_id}\n🆔 {user.id} @{user.username or '-'}\n"
               f"النجوم: {order['stars']:,}\nإلى: @{order['username']}\n"
               f"المبلغ: {order['amount']}{late}\nالطريقة: {METHODS[order['method']][0]}")
    config = load_config()
    orders = config.get("star_orders") or {}
    orders[order_id] = {"uid": user.id, "stars": order["stars"], "username": order["username"],
                        "amount": order["amount"], "status": "pending"}
    config["star_orders"] = dict(list(orders.items())[-500:])
    save_config(config)
    markup = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ تم الإرسال", callback_data=f"sbuyadm:ok:{order_id}"),
        InlineKeyboardButton("❌ رفض", callback_data=f"sbuyadm:no:{order_id}")]])
    try:
        if message.photo:
            await context.bot.send_photo(OWNER_ID, message.photo[-1].file_id, caption=caption, reply_markup=markup)
        else:
            await context.bot.send_document(OWNER_ID, message.document.file_id, caption=caption, reply_markup=markup)
    except Exception:
        logger.exception("Could not forward star order to owner")
        await message.reply_text("⚠️ تعذر إرسال الإثبات. أعد إرسال الصورة أو تواصل مع الدعم.", reply_markup=_kb([]))
        return
    _reset(context)
    await message.reply_text(f"✅ وصل إثباتك. رقم الطلب: {order_id}\nسيتم إرسال النجوم بعد التأكد من التحويل.",
                             reply_markup=_kb([], back="main_menu"))


async def _pay_with_points(update, context):
    query = update.callback_query
    uid = query.from_user.id
    order = context.user_data.get("sbuy") or {}
    if order.get("id") != query.data.rsplit(":", 1)[1]:
        await _safe_edit(query, "⌛ انتهى هذا الطلب، ابدأ من جديد.", reply_markup=_kb([]))
        return
    _reset(context)  # قبل الخصم: الضغط مرتين لا يخصم مرتين
    user_data = get_user(uid)
    restriction = get_any_restriction_message(user_data)
    if restriction:
        await _safe_edit(query, restriction, parse_mode=ParseMode.HTML, reply_markup=_kb([]))
        return
    regular = money_to_cents(user_data.get("balance", 0))
    admin = money_to_cents(user_data.get("admin_received_balance", 0))
    cents = order["cents"]
    if not debit_spendable_balance(user_data, cents):
        await _safe_edit(query, "❌ رصيدك غير كافٍ.", reply_markup=_kb([]))
        return
    regular -= money_to_cents(user_data.get("balance", 0))
    admin -= money_to_cents(user_data.get("admin_received_balance", 0))
    add_transaction(user_data, "purchase", cents_to_money(cents), f"شراء {order['stars']} نجمة")
    save_user(uid, user_data)
    order_id = order["id"]
    config = load_config()
    orders = config.get("star_orders") or {}
    orders[order_id] = {"uid": uid, "stars": order["stars"], "username": order["username"],
                        "amount": order["amount"], "status": "pending",
                        "refund": [cents, regular, admin]}
    config["star_orders"] = dict(list(orders.items())[-500:])
    save_config(config)
    try:
        await context.bot.send_message(
            OWNER_ID,
            f"⭐ طلب شراء نجوم بالنقاط #{order_id}\n🆔 {uid} @{query.from_user.username or '-'}\n"
            f"النجوم: {order['stars']:,}\nإلى: @{order['username']}\nالمدفوع: {order['amount']} (تم خصمه)",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ تم الإرسال", callback_data=f"sbuyadm:ok:{order_id}"),
                InlineKeyboardButton("❌ رفض وإرجاع النقاط", callback_data=f"sbuyadm:no:{order_id}")]]))
    except Exception:
        logger.exception("Could not notify owner of points star order")
        _refund(uid, orders[order_id]["refund"], order_id)
        orders[order_id]["status"] = "rejected"
        save_config(config)
        await _safe_edit(query, "⚠️ تعذر إرسال الطلب، وأعيدت نقاطك.", reply_markup=_kb([]))
        return
    await _safe_edit(query, f"✅ تم خصم النقاط وإرسال طلبك. رقم الطلب: {order_id}",
                     reply_markup=_kb([], back="main_menu"))


def _refund(uid, refund, order_id):
    from telegram_bot.store import _tg_lion_restore_balances
    cents, regular, admin = refund
    user_data = get_user(uid)
    _tg_lion_restore_balances(user_data, cents, regular, admin)
    add_transaction(user_data, "credit", cents_to_money(cents), f"إرجاع طلب نجوم #{order_id}")
    save_user(uid, user_data)


async def _owner_decision(update, context):
    query = update.callback_query
    if query.from_user.id != OWNER_ID:
        return
    _, action, order_id = query.data.split(":", 2)
    config = load_config()
    order = (config.get("star_orders") or {}).get(order_id)
    if not order or order["status"] != "pending":
        await query.message.reply_text("ℹ️ الطلب غير موجود أو تمت معالجته.")
        return
    order["status"] = "done" if action == "ok" else "rejected"
    save_config(config)
    refunded = action != "ok" and bool(order.get("refund"))
    if refunded:
        _refund(order["uid"], order["refund"], order_id)
    result = "✅ تم الإرسال" if action == "ok" else "❌ مرفوض"
    text = (f"✅ تم إرسال {order['stars']:,} ⭐ إلى @{order['username']}." if action == "ok"
            else f"❌ رُفض طلب النجوم #{order_id}. تواصل مع الدعم إذا كنت قد حولت المبلغ.")
    if refunded:
        text = f"❌ رُفض طلب النجوم #{order_id}، وأعيدت النقاط إلى رصيدك."
        result = "❌ مرفوض وأعيدت النقاط"
    try:
        await context.bot.send_message(order["uid"], text, reply_markup=InlineKeyboardMarkup([[_support_button()]]))
    except Exception:
        result += " (تعذر إبلاغ العضو)"
    if query.message.caption:
        await query.edit_message_caption(f"{query.message.caption}\n\n{result}")
    else:
        await query.edit_message_text(f"{query.message.text}\n\n{result}")


async def _owner_settings(update, context):
    query = update.callback_query
    if query.from_user.id != OWNER_ID:
        return
    _reset(context)
    key = query.data.partition(":")[2]
    if key in ADDRESSES:
        clear_pending_input(context, OWNER_ID)
        context.user_data["state"] = f"sbuy_addr:{key}"
        await _safe_edit(query, f"أرسل {ADDRESSES[key]} (أو أرسل «حذف» لإيقاف الطريقة):",
                         reply_markup=kb_single("🔙 رجوع", "sbuyo"))
        return
    saved = _addresses()
    lines = ["⭐ <b>إعدادات شراء النجوم</b>", ""]
    lines += [f"{label}: <code>{tg_html_escape(saved.get(k) or 'غير مضاف')}</code>" for k, label in ADDRESSES.items()]
    await _safe_edit(query, "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=kb_vertical(
        [(f"✏️ {label}", f"sbuyo:{k}") for k, label in ADDRESSES.items()] + [("🔙 لوحة المالك", "owner_panel")]))
