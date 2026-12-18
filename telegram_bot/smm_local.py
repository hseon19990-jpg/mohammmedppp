"""خدمات الرشق داخل بوت الإيميلات (بدون الاعتماد على بوت ستارت أثناء العمل).

• الخدمات تُحفظ محلياً في smm_services.json، والطلبات في smm_orders.json.
• التنفيذ مباشرة على مواقع الرشق (SMMMAIN / JustAnotherPanel / SmmFollows)،
  ومفاتيح المواقع تُوضع في متغيرات البيئة فقط:
      SMMMAIN_API_KEY ، JUSTANOTHERPANEL_API_KEY ، SMMFOLLOWS_API_KEY
• «سحب الخدمات» (المالك): يستورد الخدمات مرة واحدة من بوت ستارت عبر /partner/smm-export.
• «إضافة خدمة» (المالك): الموقع ← المنصة ← القسم ← رقم الخدمة ← الاسم ← الوصف ← الحدود ← السعر.

السعر المخزّن price_per_point هو نفسه في ستارت (نقاط لكل 1000 وحدة، كل 1000 نقطة = نجمة = 0.01$).
"""

import html
from decimal import Decimal, ROUND_CEILING

from telegram_bot.core import *

SMM_DB = DATA_DIR / "smm_services.json"
SMM_ORDERS_DB = DATA_DIR / "smm_orders.json"

# رقم الموقع ← (الاسم، رابط الـ API، متغير البيئة الذي يحمل المفتاح)
PANELS = {
    1: ("SMMMAIN", "https://smmmain.com/api/v2", "SMMMAIN_API_KEY"),
    2: ("JustAnotherPanel", "https://justanotherpanel.com/api/v2", "JUSTANOTHERPANEL_API_KEY"),
    3: ("SmmFollows", "https://smmfollows.com/api/v2", "SMMFOLLOWS_API_KEY"),
}

PLATFORMS = [
    ("tg", "📱 تيلجرام"), ("ig", "📸 انستغرام"), ("tt", "🎵 تيك توك"), ("wa", "💬 واتساب"),
    ("fb", "📘 فيس بوك"), ("yt", "▶️ يوتيوب"), ("sc", "👻 سناب شات"), ("tw", "🐦 تويتر"),
]
PLATFORM_LABELS = dict(PLATFORMS)
CATEGORIES = [
    ("followers", "رشق متابعين"), ("views", "رشق مشاهدات"), ("interactions", "رشق تفاعلات"),
    ("story_views", "رشق مشاهدات ستوري"), ("start_bot", "رشق بدء (ستارت) بوت"),
    ("boost", "تعزيز قناة أو كروب"), ("post_stars", "نجوم على بوست قناة"), ("other", "خدمات أخرى"),
]
CATEGORY_LABELS = dict(CATEGORIES)

PAGE_SIZE = 10
PANEL_TIMEOUT = 20
_PANEL_SERVICES_CACHE: Dict[int, tuple] = {}


# ==================== التخزين ====================
def _db() -> dict:
    data = load_json(SMM_DB)
    if not isinstance(data.get("services"), dict):
        data["services"] = {}
    try:
        data["next_id"] = max(1, int(data.get("next_id") or 1))
    except (TypeError, ValueError):
        data["next_id"] = 1
    return data


def _save(data: dict) -> None:
    save_json(SMM_DB, data)


def _usd_per_1000(ppp: float) -> float:
    return float(ppp or 0) / 100000.0


def cost_stars(quantity: int, ppp) -> int:
    """نفس حساب ستارت: نقاط = ⌈الكمية × السعر ÷ 1000⌉ ثم نجوم = ⌈النقاط ÷ 1000⌉."""
    try:
        qty, rate = Decimal(int(quantity)), Decimal(str(ppp or 0))
        if qty <= 0 or rate <= 0:
            return 0
        points = (qty * rate / Decimal(1000)).to_integral_value(rounding=ROUND_CEILING)
        return int((points / Decimal(1000)).to_integral_value(rounding=ROUND_CEILING))
    except Exception:
        return 0


def panel_key(panel: int) -> str:
    info = PANELS.get(int(panel))
    return os.environ.get(info[2], "").strip() if info else ""


# ==================== الكتالوج الذي يراه الأعضاء ====================
def get_catalog() -> dict:
    """يعيد نفس شكل بيانات «رشق لكل شيء»: المنصات ← الأقسام ← الخدمات المفعّلة."""
    services = [s for s in _db()["services"].values() if s.get("active", True)]
    services.sort(key=lambda s: int(s["id"]))
    by_plat: Dict[str, Dict[str, list]] = {}
    for s in services:
        by_plat.setdefault(s.get("platform") or "tg", {}).setdefault(s.get("category") or "other", []).append({
            "id": int(s["id"]), "name": s.get("name") or "", "desc": s.get("desc") or "",
            "min": int(s.get("min") or 0), "max": int(s.get("max") or 0),
            "usd_per_1000": _usd_per_1000(s.get("ppp")),
        })
    plat_order = [k for k, _ in PLATFORMS] + [p for p in by_plat if p not in PLATFORM_LABELS]
    cat_order_all = [k for k, _ in CATEGORIES]
    platforms = []
    for plat in plat_order:
        cats = by_plat.get(plat)
        if not cats:
            continue
        cat_order = [k for k in cat_order_all if k in cats] + [k for k in cats if k not in cat_order_all]
        platforms.append({"key": plat, "label": PLATFORM_LABELS.get(plat, plat),
                          "categories": [{"key": k, "label": CATEGORY_LABELS.get(k, k), "services": cats[k]}
                                         for k in cat_order]})
    return {"platforms": platforms}


def quote(service_id: int, quantity: int) -> dict:
    s = _db()["services"].get(str(int(service_id)))
    if not s or not s.get("active", True):
        return {"ok": False, "error": "not_found"}
    mn, mx = int(s.get("min") or 0), int(s.get("max") or 0)
    if not (mn <= int(quantity) <= mx):
        return {"ok": False, "error": "min_max", "min": mn, "max": mx}
    stars = cost_stars(quantity, s.get("ppp"))
    if stars <= 0:
        return {"ok": False, "error": "no_price"}
    return {"ok": True, "stars": stars, "min": mn, "max": mx, "name": s.get("name") or ""}


# ==================== الاتصال بمواقع الرشق ====================
def _panel_post(panel: int, action: str, params: dict, timeout: int = PANEL_TIMEOUT):
    """يعيد (النوع، البيانات): ok | rejected | no_key | unknown. unknown = لا نعرف هل نُفِّذ الطلب."""
    info = PANELS.get(int(panel))
    key = panel_key(panel)
    if not info or not key:
        return "no_key", None
    body = urllib.parse.urlencode({"key": key, "action": action, **params}).encode()
    request = urllib.request.Request(info[1], data=body, headers={"User-Agent": "mohammmedppp-bot"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read(8_000_000).decode("utf-8"))
    except Exception as exc:
        logger.warning("SMM panel %s %s failed (%s)", info[0], action, type(exc).__name__)
        return "unknown", None
    if isinstance(payload, dict) and payload.get("error"):
        return "rejected", payload
    return "ok", payload


def panel_service_info(panel: int, service_id: int) -> Optional[dict]:
    """معلومات خدمة من قائمة الموقع (مخزّنة ساعة). None إن تعذر الجلب، {} إن لم توجد."""
    now = time.time()
    cached = _PANEL_SERVICES_CACHE.get(panel)
    if cached and now - cached[0] < 3600:
        services = cached[1]
    else:
        kind, payload = _panel_post(panel, "services", {}, timeout=45)
        if kind != "ok":
            return None
        if isinstance(payload, dict):
            payload = [v for v in payload.values() if isinstance(v, dict)]
        if not isinstance(payload, list):
            return None
        services = payload
        _PANEL_SERVICES_CACHE[panel] = (now, services)
    for s in services:
        if isinstance(s, dict) and str(s.get("service")) == str(service_id):
            return s
    return {}


def place_order(ref: str, uid: int, service_id: int, quantity: int, link: str, stars: int) -> dict:
    """ينفّذ الطلب على موقع الرشق. يعيد status = ok | failed | unknown.

    failed = رفضه الموقع أو لم يُرسَل أصلاً (يُعاد المبلغ). unknown = لا نعرف (لا يُعاد تلقائياً).
    """
    orders = load_json(SMM_ORDERS_DB)
    if ref in orders:
        old = orders[ref]
        return {"ok": old.get("status") == "ok", "status": old.get("status"), "order": old.get("order")}
    q = quote(service_id, quantity)
    if not q.get("ok"):
        return {"ok": False, "status": "failed", "error": q.get("error", "quote")}
    if int(q["stars"]) != int(stars):
        return {"ok": False, "status": "failed", "error": "price_changed"}
    s = _db()["services"][str(int(service_id))]
    orders[ref] = {"uid": int(uid), "svc": int(service_id), "qty": int(quantity), "link": link[:500],
                   "stars": int(stars), "status": "pending", "at": time.time()}
    save_json(SMM_ORDERS_DB, orders)
    kind, payload = _panel_post(int(s.get("panel") or 1), "add",
                                {"service": int(s["api_id"]), "link": link, "quantity": int(quantity)})
    orders = load_json(SMM_ORDERS_DB)
    rec = orders.setdefault(ref, {})
    if kind == "ok" and isinstance(payload, dict) and payload.get("order"):
        rec.update(status="ok", order=str(payload["order"]))
        save_json(SMM_ORDERS_DB, orders)
        return {"ok": True, "status": "ok", "order": str(payload["order"])}
    if kind in ("rejected", "no_key"):
        err = str((payload or {}).get("error") or kind)[:200]
        rec.update(status="failed", error=err)
        save_json(SMM_ORDERS_DB, orders)
        return {"ok": False, "status": "failed", "error": "panel_error"}
    rec.update(status="unknown")
    save_json(SMM_ORDERS_DB, orders)
    return {"ok": False, "status": "unknown"}


# ==================== سحب الخدمات من ستارت ====================
def _fetch_export_sync() -> Optional[dict]:
    from telegram_bot.store import normalize_partner_api_url
    api = normalize_partner_api_url(str(load_config().get("ref2_api_url") or ""))
    key = str(load_config().get("task_link_key") or "").strip()
    if not api or not key:
        return {"error": "not_configured"}
    request = urllib.request.Request(
        f"{api}/partner/smm-export",
        headers={"X-Partner-Key": key, "Accept": "application/json", "User-Agent": "mohammmedppp-bot"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read(8_000_000).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return {"error": "forbidden" if exc.code == 403 else "not_found" if exc.code == 404 else "http"}
    except Exception as exc:
        logger.warning("SMM export request failed (%s)", type(exc).__name__)
        return {"error": "network"}
    if not isinstance(payload, dict) or not isinstance(payload.get("services"), list):
        return {"error": "bad_payload"}
    return payload


def import_services(rows: list) -> Tuple[int, int, int]:
    """يضيف الجديد ويحدّث الموجود (بحسب رقم الخدمة في ستارت). يعيد (مضاف، محدّث، متجاهل)."""
    data = _db()
    by_src = {int(s["src"]): s for s in data["services"].values() if s.get("src") is not None}
    added = updated = skipped = 0
    for r in rows:
        try:
            src = int(r["id"])
            rec = {
                "src": src, "platform": str(r.get("platform") or "tg"),
                "category": str(r.get("category") or "other"), "panel": int(r.get("panel") or 1),
                "api_id": int(r["api_service_id"]), "name": str(r.get("name") or "")[:200],
                "desc": str(r.get("description") or "")[:1500],
                "min": int(r.get("min") or 0), "max": int(r.get("max") or 0),
                "ppp": float(r.get("price_per_point") or 0), "active": True,
            }
        except (KeyError, TypeError, ValueError):
            skipped += 1
            continue
        if rec["panel"] not in PANELS or not rec["name"] or rec["max"] < rec["min"]:
            skipped += 1
            continue
        old = by_src.get(src)
        if old:
            rec["id"] = old["id"]
            rec["active"] = old.get("active", True)
            data["services"][str(old["id"])] = rec
            updated += 1
        else:
            rec["id"] = data["next_id"]
            data["next_id"] += 1
            data["services"][str(rec["id"])] = rec
            added += 1
    _save(data)
    return added, updated, skipped


# ==================== لوحة المالك ====================
def _is_owner(update: Update) -> bool:
    return update.effective_user is not None and update.effective_user.id == OWNER_ID


async def _alert(query, text: str):
    try:
        await query.answer(text, show_alert=True)
    except Exception:
        pass


async def _show(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, buttons: list):
    markup = kb_vertical(buttons)
    if update.callback_query:
        try:
            await update.callback_query.edit_message_text(
                text, parse_mode=ParseMode.HTML, reply_markup=markup, disable_web_page_preview=True)
            return
        except Exception:
            pass
    await context.bot.send_message(update.effective_chat.id, text, parse_mode=ParseMode.HTML,
                                   reply_markup=markup, disable_web_page_preview=True)


def _back_menu():
    return ("🔙 خدمات الرشق", "smm_adm")


async def smm_admin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("smm_add", None)
    if context.user_data.get("mode") == "smm_add":
        context.user_data.pop("mode", None)
    services = list(_db()["services"].values())
    active = sum(1 for s in services if s.get("active", True))
    keys = "\n".join(f"{'✅' if panel_key(p) else '❌'} {PANELS[p][0]} (<code>{PANELS[p][2]}</code>)"
                     for p in PANELS)
    await _show(update, context,
                "🚀 <b>خدمات الرشق</b>\n\n"
                f"📦 الخدمات: <b>{len(services)}</b> (مفعّلة: {active})\n\n"
                f"🔑 مفاتيح المواقع:\n{keys}",
                [("📥 سحب الخدمات", "smm_adm_pull"), ("➕ إضافة خدمة", "smm_adm_add"),
                 ("📋 الخدمات", "smm_adm_list:0"), ("🔙 لوحة المالك", "owner_panel")])


_EXPORT_ERRORS = {
    "not_configured": "اضبط رابط البوت الأول (API) ومفتاح المهام من «نظام الإحالة» أولاً.",
    "forbidden": "ستارت رفض المفتاح. تأكد أن مفتاح المهام والشحن هو نفسه في البوتين.",
    "not_found": "ستارت لا يحتوي نقطة التصدير بعد. ارفع تحديث ستارت (bot_app/shared.py) أولاً.",
    "network": "تعذر الاتصال بستارت الآن. تأكد أنه يعمل وأن الرابط صحيح.",
    "http": "ستارت ردّ بخطأ. راجع سجله.",
    "bad_payload": "ردّ ستارت غير مفهوم. تأكد من تحديث ستارت.",
}


async def smm_admin_pull(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _show(update, context, "⏳ جاري سحب الخدمات من ستارت...", [])
    payload = await asyncio.to_thread(_fetch_export_sync)
    if not payload or payload.get("error"):
        reason = _EXPORT_ERRORS.get((payload or {}).get("error"), "فشل غير معروف.")
        await _show(update, context, f"❌ فشل السحب.\n{reason}", [_back_menu()])
        return
    added, updated, skipped = await asyncio.to_thread(import_services, payload["services"])
    used = {int(s.get("panel") or 1) for s in _db()["services"].values()}
    missing = [PANELS[p][2] for p in sorted(used) if p in PANELS and not panel_key(p)]
    warn = ("\n\n⚠️ مفاتيح مواقع ناقصة، ضعها في متغيرات البيئة وإلا فلن تُنفَّذ الطلبات:\n"
            + "\n".join(f"<code>{m}</code>" for m in missing)) if missing else ""
    await _show(update, context,
                "✅ <b>تم سحب الخدمات</b>\n\n"
                f"➕ جديدة: <b>{added}</b>\n🔄 محدَّثة: <b>{updated}</b>\n⏭ متجاهلة: <b>{skipped}</b>" + warn,
                [("📋 الخدمات", "smm_adm_list:0"), _back_menu()])


# ----- إضافة خدمة -----
async def smm_admin_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["smm_add"] = {"stage": "panel"}
    context.user_data.pop("mode", None)
    buttons = [(f"{'✅' if panel_key(p) else '❌'} {PANELS[p][0]}", f"smm_adm_p:{p}") for p in PANELS]
    buttons.append(_back_menu())
    await _show(update, context, "➕ <b>إضافة خدمة</b>\n\nاختر موقع الرشق:", buttons)


async def _ask_platform(update, context):
    buttons = [(label, f"smm_adm_pl:{key}") for key, label in PLATFORMS] + [_back_menu()]
    await _show(update, context, "اختر المنصة:", buttons)


async def _ask_category(update, context):
    buttons = [(label, f"smm_adm_ct:{key}") for key, label in CATEGORIES] + [_back_menu()]
    await _show(update, context, "اختر القسم:", buttons)


async def _ask_min(update, context, flow):
    mn = flow["info"].get("min", 0)
    flow["stage"] = "min"
    context.user_data["mode"] = "smm_add"
    await _show(update, context, f"📉 الحد الأدنى من الموقع: <b>{html.escape(str(mn))}</b>\nاضغط الزر أو أرسل رقماً آخر:",
                [(f"✅ استخدم ({mn})", "smm_adm_use:min"), _back_menu()])


async def _ask_max(update, context, flow):
    mx = flow["info"].get("max", 0)
    flow["stage"] = "max"
    context.user_data["mode"] = "smm_add"
    await _show(update, context, f"📈 الحد الأعلى من الموقع: <b>{html.escape(str(mx))}</b>\nاضغط الزر أو أرسل رقماً آخر:",
                [(f"✅ استخدم ({mx})", "smm_adm_use:max"), _back_menu()])


async def _ask_price(update, context, flow):
    try:
        rate = float(flow["info"].get("rate", 0))
    except (TypeError, ValueError):
        rate = 0.0
    flow["stage"] = "price"
    flow["suggested"] = rate
    context.user_data["mode"] = "smm_add"
    await _show(update, context,
                f"💰 سعر الموقع: <b>${rate}</b> لكل 1000.\n"
                "أرسل <b>سعر البيع بالدولار لكل 1000 وحدة</b>، أو اضغط الزر لاستخدام سعر الموقع نفسه:",
                [(f"✅ استخدم (${rate})", "smm_adm_use:price"), _back_menu()])


async def _save_new_service(update, context, flow, usd_per_1000: float):
    ppp = round(usd_per_1000 * 100000, 4)
    if ppp <= 0:
        await _show(update, context, "⚠️ السعر يجب أن يكون أكبر من صفر. أرسله مرة أخرى:", [_back_menu()])
        return
    data = _db()
    sid = data["next_id"]
    data["next_id"] += 1
    data["services"][str(sid)] = {
        "id": sid, "src": None, "platform": flow["platform"], "category": flow["category"],
        "panel": flow["panel"], "api_id": flow["api_id"], "name": flow["name"], "desc": flow.get("desc", ""),
        "min": flow["min"], "max": flow["max"], "ppp": ppp, "active": True,
    }
    _save(data)
    context.user_data.pop("smm_add", None)
    context.user_data.pop("mode", None)
    await _show(update, context,
                f"✅ <b>تمت إضافة الخدمة</b>\n\n🔹 {html.escape(flow['name'])}\n"
                f"🌐 الموقع: {PANELS[flow['panel']][0]}\n📉 {flow['min']} — 📈 {flow['max']}\n"
                f"💰 ${usd_per_1000:g} لكل 1000",
                [("➕ إضافة أخرى", "smm_adm_add"), _back_menu()])


async def smm_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not _is_owner(update):
        return False
    flow = context.user_data.get("smm_add")
    if not isinstance(flow, dict):
        context.user_data.pop("mode", None)
        return False
    text = (update.message.text or "").strip().translate(
        str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))
    stage = flow.get("stage")
    reply = update.message.reply_text
    if stage == "api_id":
        if not text.isdigit():
            await reply("⚠️ أرسل رقم الخدمة (أرقام فقط).")
            return True
        info = await asyncio.to_thread(panel_service_info, flow["panel"], int(text))
        if info is None:
            await reply("⚠️ تعذر جلب قائمة الموقع (تأكد من المفتاح والاتصال).")
            return True
        if not info:
            await reply(f"⚠️ لم أجد الخدمة في {PANELS[flow['panel']][0]}. تأكد من الرقم.")
            return True
        flow.update(api_id=int(text), info=info, stage="name")
        await reply(
            "📋 <b>معلومات الخدمة من الموقع</b>\n\n"
            f"📌 الاسم: {html.escape(str(info.get('name', '')))}\n"
            f"📝 النوع: {html.escape(str(info.get('type', '')))}\n"
            f"📉 الحد الأدنى: {info.get('min')}\n📈 الحد الأعلى: {info.get('max')}\n"
            f"💵 السعر: ${info.get('rate')} لكل 1000\n\nأرسل الآن <b>اسم الخدمة بالعربية</b>:",
            parse_mode=ParseMode.HTML)
        return True
    if stage == "name":
        flow.update(name=text[:200], stage="desc")
        await reply("📝 أرسل <b>وصف الخدمة</b> (يظهر للعضو في تفاصيل الطلب)، أو اضغط تخطي:",
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb_single("⏭ بدون وصف", "smm_adm_use:nodesc"))
        return True
    if stage == "desc":
        flow["desc"] = text[:1500]
        await _ask_min(update, context, flow)
        return True
    if stage in ("min", "max"):
        if not text.isdigit():
            await reply("⚠️ أرسل رقماً صحيحاً.")
            return True
        flow[stage] = int(text)
        if stage == "min":
            await _ask_max(update, context, flow)
        elif flow["max"] < flow["min"]:
            await reply("⚠️ الحد الأعلى أصغر من الأدنى. أرسل رقماً أكبر.")
        else:
            await _ask_price(update, context, flow)
        return True
    if stage == "price":
        try:
            price = float(text)
        except ValueError:
            await reply("⚠️ أرسل رقماً (دولار لكل 1000).")
            return True
        await _save_new_service(update, context, flow, price)
        return True
    return False


# ----- قائمة الخدمات وإدارتها -----
async def smm_admin_list(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int):
    services = sorted(_db()["services"].values(), key=lambda s: int(s["id"]))
    pages = max(1, (len(services) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(0, page), pages - 1)
    chunk = services[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    buttons = [(f"{'🟢' if s.get('active', True) else '⚪'} {s['name'][:40]} [{s['id']}]", f"smm_adm_s:{s['id']}")
               for s in chunk]
    nav = []
    if page > 0:
        nav.append(("⬅️", f"smm_adm_list:{page - 1}"))
    if page < pages - 1:
        nav.append(("➡️", f"smm_adm_list:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append(_back_menu())
    await _show(update, context, f"📋 <b>الخدمات</b> ({len(services)}) — صفحة {page + 1}/{pages}", buttons)


async def smm_admin_service(update: Update, context: ContextTypes.DEFAULT_TYPE, sid: str):
    s = _db()["services"].get(sid)
    if not s:
        await _show(update, context, "⚠️ الخدمة غير موجودة.", [("🔙 الخدمات", "smm_adm_list:0")])
        return
    on = s.get("active", True)
    await _show(update, context,
                f"🔹 <b>{html.escape(s['name'])}</b> [{s['id']}]\n"
                f"🌐 {PANELS.get(int(s.get('panel') or 1), ('؟',))[0]} — خدمة الموقع: <code>{s['api_id']}</code>\n"
                f"📂 {PLATFORM_LABELS.get(s.get('platform'), s.get('platform'))} / "
                f"{CATEGORY_LABELS.get(s.get('category'), s.get('category'))}\n"
                f"📉 {s['min']} — 📈 {s['max']}\n💰 ${_usd_per_1000(s.get('ppp')):g} لكل 1000\n"
                f"الحالة: {'مفعّلة' if on else 'متوقفة'}"
                + (f"\n📝 {html.escape(s['desc'])}" if s.get("desc") else ""),
                [("⏸ إيقاف" if on else "▶️ تفعيل", f"smm_adm_t:{sid}"), ("🗑 حذف", f"smm_adm_del:{sid}"),
                 ("🔙 الخدمات", "smm_adm_list:0")])


async def smm_admin_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not _is_owner(update):
        await _alert(query, "🚫 مالك فقط.")
        return
    data = query.data
    name, _, arg = data.partition(":")
    if name == "smm_adm":
        await smm_admin_menu(update, context)
    elif name == "smm_adm_pull":
        await smm_admin_pull(update, context)
    elif name == "smm_adm_add":
        await smm_admin_add_start(update, context)
    elif name == "smm_adm_list":
        await smm_admin_list(update, context, int(arg) if arg.isdigit() else 0)
    elif name == "smm_adm_s":
        await smm_admin_service(update, context, arg)
    elif name == "smm_adm_t":
        db = _db()
        if arg in db["services"]:
            db["services"][arg]["active"] = not db["services"][arg].get("active", True)
            _save(db)
        await smm_admin_service(update, context, arg)
    elif name == "smm_adm_del":
        await _show(update, context, "⚠️ حذف هذه الخدمة نهائياً؟",
                    [("✅ نعم، احذف", f"smm_adm_delok:{arg}"), ("🔙 رجوع", f"smm_adm_s:{arg}")])
    elif name == "smm_adm_delok":
        db = _db()
        if db["services"].pop(arg, None) is not None:
            _save(db)
        await smm_admin_list(update, context, 0)
    elif name.startswith("smm_adm_") and name in ("smm_adm_p", "smm_adm_pl", "smm_adm_ct", "smm_adm_use"):
        flow = context.user_data.get("smm_add")
        if not isinstance(flow, dict):
            await smm_admin_menu(update, context)
            return
        if name == "smm_adm_p" and arg.isdigit() and int(arg) in PANELS:
            if not panel_key(int(arg)):
                await _alert(query, f"ضع المفتاح {PANELS[int(arg)][2]} في متغيرات البيئة أولاً.")
                return
            flow.update(panel=int(arg), stage="platform")
            await _ask_platform(update, context)
        elif name == "smm_adm_pl" and arg in PLATFORM_LABELS:
            flow.update(platform=arg, stage="category")
            await _ask_category(update, context)
        elif name == "smm_adm_ct" and arg in CATEGORY_LABELS:
            flow.update(category=arg, stage="api_id")
            context.user_data["mode"] = "smm_add"
            await _show(update, context, "🔢 أرسل <b>رقم الخدمة</b> في موقع الرشق:", [_back_menu()])
        elif name == "smm_adm_use":
            if arg == "nodesc" and flow.get("stage") == "desc":
                flow["desc"] = ""
                await _ask_min(update, context, flow)
            elif arg == "min" and flow.get("stage") == "min":
                flow["min"] = int(flow["info"].get("min", 0) or 0)
                await _ask_max(update, context, flow)
            elif arg == "max" and flow.get("stage") == "max":
                flow["max"] = int(flow["info"].get("max", 0) or 0)
                await _ask_price(update, context, flow)
            elif arg == "price" and flow.get("stage") == "price":
                await _save_new_service(update, context, flow, float(flow.get("suggested") or 0))


__all__ = [name for name in globals() if not name.startswith("__")]
