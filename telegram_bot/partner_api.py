"""
خادم HTTP صغير داخل هذا البوت (بوت الإيميلات) يعرض نفس نقطة الـ API التي كان
بوت ستارت يعرضها لبوت نشر (Nshr): /partner/external-sessions — بنفس الصيغة
بالضبط (sessions / counts، ack و bad عبر الاستعلام، X-Partner-Key كهيدر)،
حتى يستطيع بوت نشر سحب الحسابات من هذا البوت مباشرة دون أي تعديل في كوده.

مصدر الحسابات هنا: نفس مخزون الأرقام (numbers.json) الذي يستخدمه هذا البوت —
أي رقم فيه جلسة صالحة (مسحوب من بوت الشغلي، أو مستورَد يدويًا، أو ناتج عن
الكشف التلقائي لجلسة يرسلها المالك) يصبح متاحًا لبوت نشر تلقائيًا، فور توفره،
دون أي خطوة تصدير يدوية.

التفعيل (بدون أي شيء سري داخل الكود):
1) أضف متغير بيئة NSHR_PARTNER_KEY في إعدادات استضافة هذا البوت (أي رمز
   تختاره، 6 خانات على الأقل) — هذا هو «رمز ربط بوت خارجي (Nshr)».
2) من إعدادات الشبكة (Networking) في الاستضافة، فعّل رابطًا عامًا (Public
   Domain) لهذا البوت إن لم يكن له واحد (هذا البوت الآن يستمع أيضًا على
   المنفذ PORT وليس فقط يسحب تحديثات تيليجرام).
3) في بوت نشر: «🔗 رابط بوت الإيميلات» = الرابط العام لهذا البوت،
   «🔑 رمز ربط بوت الإيميلات» = نفس قيمة NSHR_PARTNER_KEY.
4) بعدها بوت نشر يسحب تلقائيًا كل رقم فيه جلسة جاهزة هنا كل 30 ثانية.
"""
import os
from datetime import datetime, timezone

from aiohttp import web

from telegram_bot.core import DATA_DIR, load_json, save_json, logger

NSHR_PARTNER_KEY = os.environ.get("NSHR_PARTNER_KEY", "").strip()
NUMBERS_DB = DATA_DIR / "numbers.json"


def _load() -> dict:
    data = load_json(NUMBERS_DB)
    data.setdefault("records", {})
    return data


def _save(data: dict) -> None:
    save_json(NUMBERS_DB, data)


def _norm(phone: str) -> str:
    return (phone or "").strip().lstrip("+")


async def _external_sessions(request: web.Request):
    if not NSHR_PARTNER_KEY:
        return web.json_response({"error": "not_configured"}, status=503)
    if request.headers.get("X-Partner-Key", "").strip() != NSHR_PARTNER_KEY:
        return web.json_response({"error": "forbidden"}, status=403)

    ack = {_norm(p) for p in (request.rel_url.query.get("ack") or "").split(",") if p.strip()}
    bad = {_norm(p) for p in (request.rel_url.query.get("bad") or "").split(",") if p.strip()}

    db = _load()
    records = db["records"]
    changed = False
    if ack or bad:
        for r in records.values():
            phone = _norm(str(r.get("phone") or ""))
            if not phone:
                continue
            if phone in ack and not r.get("nshr_delivered"):
                r["nshr_delivered"] = True
                r["nshr_delivered_at"] = datetime.now(timezone.utc).isoformat()
                changed = True
            if phone in bad and not r.get("nshr_bad"):
                r["nshr_bad"] = True
                changed = True
    if changed:
        _save(db)

    sessions, delivered, failed = [], 0, 0
    for r in records.values():
        phone = str(r.get("phone") or "").strip()
        sess = str(r.get("session") or "").strip()
        if not phone or not sess:
            continue
        if r.get("nshr_bad"):
            failed += 1
            continue
        if r.get("nshr_delivered"):
            delivered += 1
            continue
        sessions.append({"phone_number": phone, "session_string": sess})

    return web.json_response({
        "sessions": sessions,
        "counts": {
            "pending": 0,
            "ready_undelivered": len(sessions),
            "delivered": delivered,
            "failed": failed,
        },
    })


async def start_partner_api() -> None:
    """يُستدعى مرة واحدة من initialize_application على نفس حلقة أحداث البوت
    (لا يحجب تشغيل البوت نفسه؛ aiohttp يعمل جنبًا إلى جنب مع استطلاع تيليجرام)."""
    if not NSHR_PARTNER_KEY:
        logger.info(
            "NSHR_PARTNER_KEY غير مضبوط — خادم /partner/external-sessions "
            "(لبوت نشر) معطّل. أضف المتغير لتفعيله."
        )
        return
    app = web.Application()
    app.router.add_get("/partner/external-sessions", _external_sessions)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", "8080") or "8080")
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("🔗 خادم شراكة بوت نشر (Nshr) يعمل على المنفذ %s.", port)
