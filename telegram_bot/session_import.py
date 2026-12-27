"""استيراد الجلسات في بوت الإيميلات — نفس ميزة "إنشاء جلسة جديدة وتأمين
الحساب" الموجودة في بوت الشغلي بالكامل، منقولة هنا.

المالك يرسل ملف أو نص جلسة (قد يحتوي حساباً واحداً أو عدة حسابات دفعة واحدة:
.session، .json، .txt بعدة أسطر، أو قائمة JSON) — بأي شكل: ملف بأي امتداد، أو
حتى الصقه كنص مباشرة في الرسالة، بدون أي زر أو قائمة. البوت يفتح *كل* حساب
فيه على حدة، ولكل حساب يحسم المسار حسب حالة 2FA عليه (فحص فقط، لا يُغيّر شيئاً
قبل أن يُحسم المسار):

  1) بلا 2FA إطلاقاً: يفتح جلسة جديدة فارغة (qr_login — نفس آلية "ربط جهاز
     جديد" الرسمية)، يضبط عليها كلمة 2FA الثابتة، يطرد كل الجلسات الأخرى، ثم
     يُسجّل الحساب في مخزون أرقام هذا البوت (numbers.json، كرقم "مالك").

  2) 2FA موجود وكلمته معروفة (الكلمة الثابتة نفسها، ويُتحقَّق منها فعلياً دون
     أي تعديل قبل الاعتماد عليها): نفس تدوير الجلسة أعلاه.

  3) 2FA موجود وكلمته مجهولة: لا تُنشأ أي جلسة جديدة الآن ولا تُمس كلمة
     المرور. تُطرَد كل الجلسات الأخرى فوراً، يُسجَّل الحساب في المخزون، وتُجدوَل
     مهلة تيليجرام الرسمية لإعادة تعيين 2FA (نحو أسبوع). المهمة الدورية
     الموجودة أصلاً في numbers_import.py (numbers_twofa_reset_job) تتولى
     إكمال التعيين تلقائياً بعد انتهاء المهلة — هي عامة لكل الأرقام في هذا
     الملف، فتشمل هذه الحسابات دون أي تعديل إضافي عليها.

ملاحظة فرق بسيط عن بوت الشغلي: هناك بعد اكتمال إعادة التعيين (3) يُنشئ خطوة
إضافية جلسة ثانية نظيفة عبر كود OTP ويُلغي المؤقتة؛ هنا تكتفي المهمة الدورية
بضبط كلمة 2FA على الكلمة الثابتة مباشرة (الحساب يبقى مؤمَّناً بالكامل، فقط
دون هذه الخطوة الإضافية لتبسيط عدم الاعتماد على تدفق OTP تفاعلي هنا).

يحتاج هذا الملف api_id/api_hash — يأتيان تلقائياً من آخر عملية "📥 سحب
الأرقام" الناجحة. إن لم تُسحب الأرقام ولو مرة واحدة من قبل، لا توجد طريقة
لمعرفتهما، فيُطلب من المالك تنفيذ السحب مرة واحدة أولاً.
"""

import asyncio
import base64
import io as _io
import json as _json
import re as _re2
import socket as _socket
import sqlite3 as _sq3
import struct
import tempfile
from datetime import datetime, timezone

from telegram import Update
from telegram.ext import ApplicationHandlerStop, ContextTypes

from telegram_bot.core import *
from telegram_bot.numbers_import import _load, _save_record, OWNER_FIXED_2FA_PASSWORD

# خريطة مراكز بيانات تيليجرام الاحتياطية
_TG_DC = {
    1: ("149.154.175.53", 443),
    2: ("149.154.167.51", 443),
    3: ("149.154.175.100", 443),
    4: ("149.154.167.91", 443),
    5: ("91.108.56.130", 443),
}

_COUNTRY_CODES = {
    "1": "🇺🇸 أمريكا/كندا", "7": "🇷🇺 روسيا", "20": "🇪🇬 مصر", "27": "🇿🇦 جنوب أفريقيا",
    "30": "🇬🇷 اليونان", "31": "🇳🇱 هولندا", "32": "🇧🇪 بلجيكا", "33": "🇫🇷 فرنسا",
    "34": "🇪🇸 إسبانيا", "36": "🇭🇺 المجر", "39": "🇮🇹 إيطاليا", "40": "🇷🇴 رومانيا",
    "44": "🇬🇧 بريطانيا", "45": "🇩🇰 الدنمارك", "46": "🇸🇪 السويد", "48": "🇵🇱 بولندا",
    "49": "🇩🇪 ألمانيا", "51": "🇵🇪 بيرو", "52": "🇲🇽 المكسيك", "54": "🇦🇷 الأرجنتين",
    "55": "🇧🇷 البرازيل", "56": "🇨🇱 تشيلي", "60": "🇲🇾 ماليزيا", "62": "🇮🇩 إندونيسيا",
    "63": "🇵🇭 الفلبين", "64": "🇳🇿 نيوزيلندا", "65": "🇸🇬 سنغافورة", "66": "🇹🇭 تايلاند",
    "81": "🇯🇵 اليابان", "82": "🇰🇷 كوريا الجنوبية", "84": "🇻🇳 فيتنام", "86": "🇨🇳 الصين",
    "90": "🇹🇷 تركيا", "91": "🇮🇳 الهند", "92": "🇵🇰 باكستان", "93": "🇦🇫 أفغانستان",
    "94": "🇱🇰 سريلانكا", "95": "🇲🇲 ميانمار", "98": "🇮🇷 إيران",
    "212": "🇲🇦 المغرب", "213": "🇩🇿 الجزائر", "216": "🇹🇳 تونس", "218": "🇱🇾 ليبيا",
    "220": "🇬🇲 غامبيا", "221": "🇸🇳 السنغال", "234": "🇳🇬 نيجيريا", "249": "🇸🇩 السودان",
    "251": "🇪🇹 إثيوبيا", "254": "🇰🇪 كينيا", "255": "🇹🇿 تنزانيا", "256": "🇺🇬 أوغندا",
    "260": "🇿🇲 زامبيا", "351": "🇵🇹 البرتغال", "355": "🇦🇱 ألبانيا", "358": "🇫🇮 فنلندا",
    "370": "🇱🇹 ليتوانيا", "371": "🇱🇻 لاتفيا", "372": "🇪🇪 إستونيا", "373": "🇲🇩 مولدوفا",
    "374": "🇦🇲 أرمينيا", "375": "🇧🇾 بيلاروسيا", "376": "🇦🇩 أندورا", "380": "🇺🇦 أوكرانيا",
    "381": "🇷🇸 صربيا", "385": "🇭🇷 كرواتيا", "386": "🇸🇮 سلوفينيا", "420": "🇨🇿 التشيك",
    "421": "🇸🇰 سلوفاكيا",
    "852": "🇭🇰 هونغ كونغ", "855": "🇰🇭 كمبوديا", "880": "🇧🇩 بنغلاديش", "886": "🇹🇼 تايوان",
    "960": "🇲🇻 المالديف", "961": "🇱🇧 لبنان", "962": "🇯🇴 الأردن", "963": "🇸🇾 سوريا",
    "964": "🇮🇶 العراق", "965": "🇰🇼 الكويت", "966": "🇸🇦 السعودية", "967": "🇾🇪 اليمن",
    "968": "🇴🇲 عمان", "970": "🇵🇸 فلسطين", "971": "🇦🇪 الإمارات", "972": "🇮🇱 إسرائيل",
    "973": "🇧🇭 البحرين", "974": "🇶🇦 قطر", "975": "🇧🇹 بوتان", "976": "🇲🇳 منغوليا",
    "992": "🇹🇯 طاجيكستان", "993": "🇹🇲 تركمانستان", "994": "🇦🇿 أذربيجان", "995": "🇬🇪 جورجيا",
    "996": "🇰🇬 قيرغيزستان", "998": "🇺🇿 أوزبكستان",
}
_COUNTRY_PREFIXES_SORTED = sorted(_COUNTRY_CODES.keys(), key=len, reverse=True)


def _guess_country(phone: str) -> str:
    digits = (phone or "").lstrip("+").strip()
    for prefix in _COUNTRY_PREFIXES_SORTED:
        if digits.startswith(prefix):
            return _COUNTRY_CODES[prefix]
    return "🌍 غير معروفة"


# ==================== تحويل صيغ الجلسات المختلفة إلى Telethon StringSession ====================
def _pyrogram_json_to_telethon(data: dict):
    try:
        dc_id = int(data.get("dc_id") or 0)
        auth_hex = (data.get("auth_key") or "").strip()
        if not dc_id or not auth_hex:
            return None
        auth_key = bytes.fromhex(auth_hex)
        if len(auth_key) != 256:
            return None
        ip, port = _TG_DC.get(dc_id, ("149.154.167.51", 443))
        packed = struct.pack(">B4sH256s", dc_id, _socket.inet_aton(ip), port, auth_key)
        return "1" + base64.urlsafe_b64encode(packed).decode("ascii")
    except Exception:
        return None


def _pyrogram_string_to_telethon(raw: str):
    try:
        text = (raw or "").strip()
        if not text or text.startswith("{") or len(text) < 300 or len(text) > 400:
            return None
        data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        if len(data) == 271:
            dc_id, _api_id, test_mode, auth_key, _uid, _bot = struct.unpack(">BI?256sQ?", data)
        elif len(data) == 263:
            dc_id, test_mode, auth_key, _uid, _bot = struct.unpack(">B?256sI?", data)
        else:
            return None
        if test_mode or dc_id not in _TG_DC:
            return None
        return _pyrogram_json_to_telethon({"dc_id": dc_id, "auth_key": auth_key.hex()})
    except Exception:
        return None


def _normalize_session_candidate(raw: str):
    """يوحّد أي صيغة جلسة محتملة (hex:dc، Pyrogram JSON، Pyrogram string، أو
    Telethon StringSession خام) إلى Telethon StringSession صالح."""
    s = (raw or "").strip()
    if not s:
        return None
    if ":" in s and " " not in s:
        hex_part, _, dc_part = s.rpartition(":")
        compact_hex = "".join(hex_part.split())
        dc_part = dc_part.strip()
        if dc_part in {"1", "2", "3", "4", "5"} and _re2.fullmatch(r"[0-9a-fA-F]{512}", compact_hex):
            converted = _pyrogram_json_to_telethon({"dc_id": int(dc_part), "auth_key": compact_hex})
            if converted:
                return converted
            return None
    if s.startswith("{"):
        try:
            d = _json.loads(s)
            converted = _pyrogram_json_to_telethon(d)
            if converted:
                return converted
        except Exception:
            pass
        return s
    if not (s.startswith("1") and len(s) in (353, 369)):
        converted = _pyrogram_string_to_telethon(s)
        if converted:
            return converted
    return s


def _parse_json_session(raw_text: str):
    try:
        data = _json.loads(raw_text)
    except Exception:
        return None
    candidate = None
    if isinstance(data, str):
        candidate = data.strip() or None
    elif isinstance(data, dict):
        raw_s = (data.get("session_string") or data.get("session") or "").strip()
        if raw_s:
            candidate = raw_s
        elif "dc_id" in data and "auth_key" in data:
            return _pyrogram_json_to_telethon(data)
    elif isinstance(data, list) and data and isinstance(data[0], str):
        candidate = data[0].strip() or None
    if not candidate:
        return None
    return _normalize_session_candidate(candidate) or candidate


def _parse_sqlite_session(raw_bytes: bytes):
    tf_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".session", delete=False) as tf:
            tf.write(raw_bytes)
            tf_path = tf.name
        conn = _sq3.connect(tf_path)
        conn.row_factory = _sq3.Row
        cur = conn.cursor()
        try:
            row = cur.execute(
                "SELECT dc_id, server_address, port, auth_key FROM sessions LIMIT 1"
            ).fetchone()
            if row and row["auth_key"] and len(bytes(row["auth_key"])) == 256:
                dc_id = int(row["dc_id"])
                auth_key = bytes(row["auth_key"])
                try:
                    srv_ip = _socket.inet_aton(row["server_address"])
                    srv_port = int(row["port"])
                except Exception:
                    srv_ip_str, srv_port = _TG_DC.get(dc_id, ("149.154.167.51", 443))
                    srv_ip = _socket.inet_aton(srv_ip_str)
                packed = struct.pack(">B4sH256s", dc_id, srv_ip, srv_port, auth_key)
                conn.close()
                return "1" + base64.urlsafe_b64encode(packed).decode("ascii")
        except _sq3.OperationalError:
            pass
        try:
            row = cur.execute("SELECT dc_id, auth_key FROM sessions LIMIT 1").fetchone()
            if row and row["auth_key"] and len(bytes(row["auth_key"])) == 256:
                dc_id = int(row["dc_id"])
                auth_key = bytes(row["auth_key"])
                ip_str, port_dc = _TG_DC.get(dc_id, ("149.154.167.51", 443))
                packed = struct.pack(">B4sH256s", dc_id, _socket.inet_aton(ip_str), port_dc, auth_key)
                conn.close()
                return "1" + base64.urlsafe_b64encode(packed).decode("ascii")
        except _sq3.OperationalError:
            pass
        conn.close()
    except Exception:
        pass
    finally:
        if tf_path:
            try:
                import os as _os
                _os.unlink(tf_path)
            except Exception:
                pass
    return None


def _extract_all_session_candidates(raw_bytes: bytes, fname: str = ""):
    """يستخرج *كل* الجلسات من ملف قد يحتوي أكثر من حساب. يُرجع [(session_string, الصيغة), ...]."""
    fname_l = (fname or "").lower()
    results = []
    seen = set()

    def _add(raw_candidate, fmt):
        candidate = (raw_candidate or "").strip()
        if not candidate:
            return
        normalized = _normalize_session_candidate(candidate) or candidate
        if normalized not in seen:
            seen.add(normalized)
            results.append((normalized, fmt))

    def _consume_json_value(data, fmt):
        if isinstance(data, str):
            _add(data, fmt)
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, str):
                    _add(item, fmt)
                elif isinstance(item, dict):
                    s = item.get("session_string") or item.get("session")
                    if s:
                        _add(s, fmt)
                    elif "dc_id" in item and "auth_key" in item:
                        converted = _pyrogram_json_to_telethon(item)
                        if converted:
                            _add(converted, fmt + "-Pyrogram")
        elif isinstance(data, dict):
            s = data.get("session_string") or data.get("session")
            if s:
                _add(s, fmt)
            elif "dc_id" in data and "auth_key" in data:
                converted = _pyrogram_json_to_telethon(data)
                if converted:
                    _add(converted, fmt + "-Pyrogram")

    if not fname_l.endswith(".session"):
        try:
            raw_text = raw_bytes.decode("utf-8-sig", errors="ignore").strip()
        except Exception:
            raw_text = ""
        if raw_text.startswith("{") or raw_text.startswith("["):
            try:
                data = _json.loads(raw_text)
                _consume_json_value(data, "JSON")
            except Exception:
                pass
        for line in raw_text.splitlines():
            candidate = line.strip()
            # سطر فيه "@" هو بيانات إيميل (مثل فحص IMAP: email:pass:totp:app_pass)
            # وليس جلسة تيليجرام أبداً — Telethon/Pyrogram لا تحتوي "@" في ترميزها.
            if (candidate and len(candidate) > 100 and "@" not in candidate
                    and not candidate.startswith("{") and not candidate.startswith("[")):
                _add(candidate, "TXT/StringSession")

    if not results:
        s = _parse_sqlite_session(raw_bytes)
        if s:
            _add(s, "Session-DB")

    return results


def _is_text_session_candidate(text: str) -> bool:
    text = (text or "").strip()
    if not text:
        return False
    if text.startswith("{") or text.startswith("["):
        return _parse_json_session(text) is not None
    return len(text.splitlines()) >= 1 and any(
        len(line.strip()) > 100 and " " not in line.strip() and "@" not in line
        for line in text.splitlines()
    )


async def _verify_current_2fa_password(client, password: str) -> bool | None:
    """يتحقّق فعلياً إن كانت كلمة المرور الحالية للحساب هي password، عبر
    CheckPasswordRequest (SRP) — يتحقق فقط ولا يُعدّل الكلمة أبداً."""
    from telethon.tl.functions.account import GetPasswordRequest
    from telethon.tl.functions.auth import CheckPasswordRequest
    from telethon.password import compute_check
    try:
        pwd_state = await client(GetPasswordRequest())
        if not pwd_state.has_password:
            return True
        pwd_check = compute_check(pwd_state, password)
        await client(CheckPasswordRequest(password=pwd_check))
        return True
    except Exception as e:
        err = str(e).upper()
        if "PASSWORD_HASH_INVALID" in err or "SRP_ID_INVALID" in err:
            return False
        logger.warning("session_import: تعذّر التحقق من كلمة 2FA الحالية: %s", e)
        return None


def _import_session_record(phone: str, session_string: str, twofa_password: str | None,
                            twofa_reset_date=None) -> None:
    """يسجّل الحساب في numbers.json كرقم مالك (owner=True) — نفس مخزون
    الأرقام الذي يعرضه زر «📱 الأرقام»."""
    rid = f"own:{phone}" if phone else f"own:{session_string[:24]}"
    rec = {
        "phone": phone or "",
        "session": session_string,
        "twofa": twofa_password or "",
        "country": _guess_country(phone) if phone else "🌍 غير معروفة",
        "added_at": datetime.now(timezone.utc).isoformat(),
        "owner": True,
        "twofa_reset_date": twofa_reset_date,
    }
    _save_record(rid, rec)


async def _is_client_still_authorized(client) -> bool:
    try:
        return bool(await asyncio.wait_for(client.is_user_authorized(), timeout=10))
    except Exception:
        return False


async def _retry_kick_other_sessions(session_string: str, phone, api_id: str, api_hash: str,
                                      notify_bot=None, notify_chat_id=None, max_attempts: int = 30):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.tl.functions.auth import ResetAuthorizationsRequest
    delay = 5
    for attempt in range(max_attempts):
        await asyncio.sleep(delay)
        delay = min(delay + 5, 60)
        try:
            client = TelegramClient(StringSession(session_string), int(api_id), api_hash)
            await client.connect()
            if not await client.is_user_authorized():
                await client.disconnect()
                return
            await client(ResetAuthorizationsRequest())
            await client.disconnect()
            if notify_bot and notify_chat_id:
                try:
                    await notify_bot.send_message(
                        chat_id=notify_chat_id,
                        text=f"🔒 تم الآن طرد كل الجلسات الأخرى للحساب `{phone or '?'}`.",
                        parse_mode=ParseMode.MARKDOWN,
                    )
                except Exception:
                    pass
            return
        except Exception as e:
            e_str = str(e).lower()
            if "too new" in e_str or "cannot be used to reset" in e_str:
                continue
            continue
    logger.warning("session_import: retry_kick استسلم للحساب %s", phone or "?")


async def _rotate_via_otp_fallback(old_client, phone: str, api_id: str, api_hash: str,
                                    resolved_password: str | None) -> dict:
    """محاولة ثانية بطريقة مختلفة (OTP عبر 777000) عندما يفشل QR في تفعيل
    الجلسة الجديدة. تُستخدم فقط كاحتياط — QR يبقى الطريقة الأولى دائماً."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.errors import SessionPasswordNeededError, FloodWaitError

    if not phone:
        return {"ok": False, "msg": "لا يُعرف رقم الحساب — لا يمكن إرسال كود OTP بدونه."}

    otp_client = TelegramClient(StringSession(), int(api_id), api_hash)
    success = False
    try:
        await asyncio.wait_for(otp_client.connect(), timeout=20)
        try:
            sent = await asyncio.wait_for(otp_client.send_code_request(phone), timeout=20)
        except FloodWaitError as fw:
            return {"ok": False, "msg": f"FloodWait {fw.seconds}ث — تيليجرام يطلب الانتظار قبل طلب كود جديد."}

        code = None
        for _ in range(15):  # حتى 30 ثانية
            await asyncio.sleep(2)
            try:
                msgs = await old_client.get_messages(777000, limit=5)
                for m in msgs:
                    if m.message:
                        match = _re2.search(r"(\d{4,7})", m.message)
                        if match:
                            code = match.group(1)
                            break
                if code:
                    break
            except Exception:
                pass

        if not code:
            return {"ok": False, "msg": "لم يصل كود OTP خلال 30 ثانية."}

        try:
            await asyncio.wait_for(
                otp_client.sign_in(phone, code, phone_code_hash=sent.phone_code_hash), timeout=15)
        except SessionPasswordNeededError:
            if not resolved_password:
                return {"ok": False, "msg": "الحساب يطلب كلمة 2FA ولا توجد كلمة معروفة لتجربتها."}
            try:
                await asyncio.wait_for(otp_client.sign_in(password=resolved_password), timeout=15)
            except Exception as pw_e:
                return {"ok": False, "msg": f"كلمة 2FA رُفضت: {str(pw_e)[:100]}"}
        except Exception as se:
            return {"ok": False, "msg": f"فشل sign_in: {str(se)[:100]}"}

        if not await asyncio.wait_for(otp_client.is_user_authorized(), timeout=10):
            return {"ok": False, "msg": "الجلسة الجديدة لم تُفعَّل بعد كود OTP."}

        success = True
        return {"ok": True, "client": otp_client, "session": otp_client.session.save()}
    except Exception as e:
        return {"ok": False, "msg": f"{type(e).__name__}: {str(e)[:120]}"}
    finally:
        # عند النجاح: المتصل (otp_client) يصبح new_client لدى المستدعي، وهو من
        # يُغلقه لاحقاً. عند الفشل: نُغلقه هنا فوراً لئلا تبقى جلسة معلّقة.
        if not success:
            try:
                await otp_client.disconnect()
            except Exception:
                pass


async def create_fresh_session(old_session_str: str, api_id: str, api_hash: str,
                                notify_bot=None, notify_chat_id=None) -> dict:
    """نفس منطق بوت الشغلي الثلاثي حسب حالة 2FA. يُرجع dict:
    {"ok", "phone", "session", "status", "msg", "kick_note"}."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.tl.functions.auth import AcceptLoginTokenRequest, ResetAuthorizationsRequest
    from telethon.tl.functions.account import GetPasswordRequest
    from telethon.errors import SessionPasswordNeededError

    old_client = None
    new_client = None
    try:
        old_client = TelegramClient(StringSession(old_session_str), int(api_id), api_hash)
        await asyncio.wait_for(old_client.connect(), timeout=20)
        if not await asyncio.wait_for(old_client.is_user_authorized(), timeout=10):
            return {"ok": False, "phone": None, "session": None, "status": "invalid",
                    "msg": "الجلسة المرسلة منتهية الصلاحية أو غير صالحة."}

        try:
            me = await asyncio.wait_for(old_client.get_me(), timeout=15)
            phone = "+" + str(getattr(me, "phone", "") or "").lstrip("+")
        except Exception:
            phone = None

        has_password = False
        resolved_password = None
        try:
            pwd_state = await asyncio.wait_for(old_client(GetPasswordRequest()), timeout=10)
            has_password = bool(getattr(pwd_state, "has_password", False))
        except Exception:
            has_password = False

        if has_password:
            try:
                existing_pwd = None
                if phone:
                    db = _load()
                    rec = db["records"].get(f"own:{phone}")
                    existing_pwd = (rec or {}).get("twofa") or OWNER_FIXED_2FA_PASSWORD
                else:
                    existing_pwd = OWNER_FIXED_2FA_PASSWORD
                if existing_pwd:
                    verified = await _verify_current_2fa_password(old_client, existing_pwd)
                    if verified is True:
                        resolved_password = existing_pwd
            except Exception:
                pass

        # ═══ المسار 3: 2FA موجود وكلمته مجهولة ═══
        if has_password and not resolved_password:
            kick_note = ""
            try:
                await asyncio.wait_for(old_client(ResetAuthorizationsRequest()), timeout=15)
                kick_note = "🔒 تم طرد كل الجلسات الأخرى الآن."
            except Exception as _ke:
                kick_note = f"⚠️ تعذّر طرد الجلسات الأخرى الآن: {str(_ke)[:120]}"

            schedule_note = ""
            if phone:
                try:
                    from telethon.tl.functions.account import ResetPasswordRequest
                    result = await old_client(ResetPasswordRequest())
                    retry_raw = getattr(result, "retry_date", None) or getattr(result, "until_date", None)
                    retry_dt = None
                    if isinstance(retry_raw, (int, float)):
                        retry_dt = datetime.fromtimestamp(retry_raw, tz=timezone.utc)
                    elif isinstance(retry_raw, datetime):
                        retry_dt = retry_raw if retry_raw.tzinfo else retry_raw.replace(tzinfo=timezone.utc)
                    _import_session_record(
                        phone, old_session_str, None,
                        twofa_reset_date=retry_dt.isoformat() if retry_dt else None,
                    )
                    if retry_dt:
                        days_left = max(0, (retry_dt - datetime.now(timezone.utc)).days)
                        schedule_note = (
                            f"⏳ بدأت مهلة تيليجرام الرسمية لإعادة تعيين 2FA — تبقى تقريباً "
                            f"*{days_left}* يوم (بتاريخ `{retry_dt.strftime('%Y-%m-%d %H:%M UTC')}`). "
                            "بعدها ستُضبط كلمة 2FA تلقائياً على الكلمة الثابتة."
                        )
                    else:
                        schedule_note = "✅ اكتمل تعيين 2FA فوراً (لم تكن هناك مهلة انتظار)."
                except Exception as _sch_e:
                    schedule_note = f"⚠️ تعذّر بدء مهلة إعادة التعيين: {str(_sch_e)[:120]}"
            else:
                schedule_note = "⚠️ تعذّر معرفة رقم الحساب، فلم يُسجَّل في المخزون ولم تُجدول إعادة التعيين."

            return {
                "ok": True, "phone": phone, "session": None,
                "status": "pending_2fa_reset",
                "msg": f"{kick_note} {schedule_note}".strip(),
                "kick_note": kick_note,
            }

        # ═══ المسارات 1 و2: بلا 2FA، أو 2FA بكلمة معروفة — تدوير كامل ═══
        new_client = TelegramClient(StringSession(), int(api_id), api_hash)
        await asyncio.wait_for(new_client.connect(), timeout=20)
        qr_login = await asyncio.wait_for(new_client.qr_login(), timeout=20)
        await asyncio.wait_for(old_client(AcceptLoginTokenRequest(token=qr_login.token)), timeout=15)

        try:
            await asyncio.wait_for(qr_login.wait(), timeout=45)
        except SessionPasswordNeededError:
            try:
                await asyncio.wait_for(new_client.sign_in(password=resolved_password), timeout=15)
            except Exception as _pw_e:
                return {"ok": False, "phone": phone, "session": None, "status": "failed_2fa_wrong",
                        "msg": f"كلمة 2FA المعروفة رُفضت من تيليجرام: {str(_pw_e)[:100]}"}
        except asyncio.TimeoutError:
            pass

        authorized = False
        for _attempt in range(6):
            try:
                authorized = bool(await asyncio.wait_for(new_client.is_user_authorized(), timeout=10))
            except Exception:
                authorized = False
            if authorized:
                break
            if _attempt < 5:
                await asyncio.sleep(5)

        if not authorized:
            # ── QR لم ينجح — نجرّب OTP كطريقة بديلة قبل الاستسلام ──────────
            try:
                await new_client.disconnect()
            except Exception:
                pass
            otp_result = await _rotate_via_otp_fallback(old_client, phone, api_id, api_hash, resolved_password)
            if not otp_result["ok"]:
                return {"ok": False, "phone": phone, "session": None, "status": "failed",
                        "msg": f"فشل QR ثم فشل OTP أيضاً — {otp_result['msg']}"}
            new_client = otp_result["client"]
            authorized = True

        new_session_str = new_client.session.save()

        twofa_note = ""
        try:
            if resolved_password == OWNER_FIXED_2FA_PASSWORD:
                twofa_note = "🔐 2FA كان أصلاً بالكلمة الثابتة."
            elif resolved_password:
                await asyncio.wait_for(
                    new_client.edit_2fa(current_password=resolved_password, new_password=OWNER_FIXED_2FA_PASSWORD),
                    timeout=20)
                twofa_note = "🔐 تم توحيد 2FA إلى الكلمة الثابتة."
            else:
                await asyncio.wait_for(
                    new_client.edit_2fa(new_password=OWNER_FIXED_2FA_PASSWORD, hint="Auto"), timeout=20)
                twofa_note = "🔐 تم تأمين الحساب بكلمة 2FA الثابتة (لم يكن مؤمَّناً سابقاً)."
        except Exception as _2fa_e:
            twofa_note = f"⚠️ تعذّر ضبط 2FA الثابتة: {str(_2fa_e)[:120]}"

        kick_note = ""
        try:
            await asyncio.wait_for(new_client(ResetAuthorizationsRequest()), timeout=15)
            kick_note = "🔒 تم طرد كل الجلسات الأخرى فوراً."
        except Exception as _ke:
            _ke_str = str(_ke).lower()
            if "too new" in _ke_str or "cannot be used to reset" in _ke_str:
                kick_note = "⏳ سيُعاد طرد باقي الجلسات تلقائياً خلال دقائق (الجلسة حديثة جداً الآن)."
                asyncio.create_task(_retry_kick_other_sessions(
                    new_session_str, phone, api_id, api_hash, notify_bot, notify_chat_id))
            else:
                kick_note = f"⚠️ تعذّر طرد الجلسات الأخرى: {str(_ke)[:120]}"

        if phone:
            try:
                _import_session_record(phone, new_session_str, OWNER_FIXED_2FA_PASSWORD)
            except Exception:
                logger.warning("session_import: تعذّر تسجيل الحساب %s بالمخزون", phone)

        return {
            "ok": True, "phone": phone, "session": new_session_str,
            "status": "success_secured",
            "msg": f"{twofa_note} {kick_note}".strip(),
            "kick_note": kick_note,
        }
    except Exception as e:
        logger.error("session_import: فشل إنشاء جلسة جديدة: %s", e)
        return {"ok": False, "phone": None, "session": None, "status": "error",
                "msg": f"{type(e).__name__}: {str(e)[:150]}"}
    finally:
        for _c in (old_client, new_client):
            if _c:
                try:
                    await _c.disconnect()
                except Exception:
                    pass


async def _store_session_untouched(session_str: str, api_id: str, api_hash: str) -> dict:
    """يفحص الجلسة المرسلة فقط (اتصال + get_me) ويخزّنها كما هي في مخزون
    أرقام المالك — بلا أي فتح/تدوير/طرد/لمس لـ2FA. كل تلك الإجراءات أصبحت
    يدوية الآن من داخل «👑 أرقام المالك ← الرقم» (أزرار: طرد الجلسات فقط،
    الأجهزة المسجلة، تغيير الاسم/اليوزر)."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client = TelegramClient(StringSession(session_str), int(api_id), api_hash)
    try:
        await asyncio.wait_for(client.connect(), timeout=20)
        if not await asyncio.wait_for(client.is_user_authorized(), timeout=10):
            return {"ok": False, "phone": None, "status": "invalid",
                    "msg": "الجلسة المرسلة منتهية الصلاحية أو غير صالحة."}
        try:
            me = await asyncio.wait_for(client.get_me(), timeout=15)
            phone = "+" + str(getattr(me, "phone", "") or "").lstrip("+")
        except Exception:
            phone = None
        _import_session_record(phone, session_str, None)
        return {"ok": True, "phone": phone, "status": "stored", "msg": ""}
    except Exception as exc:
        return {"ok": False, "phone": None, "status": "failed",
                "msg": f"{type(exc).__name__}: {str(exc)[:120]}"}
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def store_sessions_batch_untouched(candidates, api_id: str, api_hash: str) -> dict:
    report = {"stored": [], "failed": [], "total": len(candidates)}
    for session_str, fmt in candidates:
        result = await _store_session_untouched(session_str, api_id, api_hash)
        entry = {"phone": result.get("phone"), "msg": result.get("msg"), "format": fmt}
        if result.get("ok"):
            report["stored"].append(entry)
        else:
            report["failed"].append(entry)
        await asyncio.sleep(1.0)
    return report


async def create_fresh_sessions_batch(candidates, api_id: str, api_hash: str,
                                       notify_bot=None, notify_chat_id=None) -> dict:
    report = {"success": [], "pending": [], "failed": [], "total": len(candidates)}
    for session_str, fmt in candidates:
        result = await create_fresh_session(session_str, api_id, api_hash,
                                             notify_bot=notify_bot, notify_chat_id=notify_chat_id)
        entry = {"phone": result.get("phone"), "msg": result.get("msg"),
                  "status": result.get("status") or ("success_secured" if result.get("ok") else "failed"),
                  "format": fmt}
        if entry["status"] == "success_secured":
            entry["session"] = result.get("session")
            report["success"].append(entry)
        elif entry["status"] == "pending_2fa_reset":
            report["pending"].append(entry)
        else:
            report["failed"].append(entry)
        await asyncio.sleep(1.5)
    return report


async def maybe_auto_clone_session_from_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = update.effective_user
    message = update.effective_message
    if not user or user.id != OWNER_ID or not message:
        return False

    candidates = []
    fname = "session"

    if message.document:
        fname = message.document.file_name or "session"
        raw_bytes = None
        for attempt in range(3):
            try:
                tg_file = await context.bot.get_file(message.document.file_id)
                raw_bytes = await tg_file.download_as_bytearray()
                break
            except Exception:
                if attempt < 2:
                    await asyncio.sleep(1.5)
        if raw_bytes is None:
            return False
        candidates = _extract_all_session_candidates(bytes(raw_bytes), fname)
        if not candidates:
            return False
    else:
        text = message.text or message.caption or ""
        if not _is_text_session_candidate(text):
            return False
        candidates = _extract_all_session_candidates(text.strip().encode("utf-8"), "message.txt")
        if not candidates:
            return False

    db = _load()
    api_id, api_hash = db.get("api_id"), db.get("api_hash")
    if not api_id or not api_hash:
        await message.reply_text(
            "⚠️ تم اكتشاف جلسة، لكن لا توجد بيانات اتصال (API) محفوظة بعد.\n"
            "اضغط «📥 سحب الأرقام» مرة واحدة فقط (حتى لو لم توجد أرقام بعد — "
            "المهم أنها تحفظ api_id/api_hash)، ثم أعد إرسال الجلسة.")
        return True

    msg = await message.reply_text(
        ("⏳ تم اكتشاف جلسة — جاري تسجيل الدخول والتحقق منها..." if len(candidates) == 1 else
         f"⏳ هذا يحتوي *{len(candidates)}* حساب/جلسة — جاري تسجيل الدخول والتحقق من كل واحدة..."),
        parse_mode=ParseMode.MARKDOWN,
    )

    report = await store_sessions_batch_untouched(candidates, api_id, api_hash)

    lines = []
    if len(candidates) > 1:
        lines.append("📋 *تقرير تسجيل الدخول*")
        lines.append(f"📦 الإجمالي: {report['total']}")
        lines.append("")
    if report["stored"]:
        lines.append(f"✅ *سُجِّل الدخول وتحقَّقنا منها ({len(report['stored'])})*:")
        for item in report["stored"]:
            lines.append(f"• `{item['phone'] or 'بدون رقم'}`")
        lines.append("")
        lines.append(
            "🔁 خلال ثوانٍ سيبدأ البوت تلقائياً بإنشاء جلسة جديدة لكل حساب منها وطرد الجلسة "
            "الأصلية (تدوير تلقائي) — ستصلك رسالة تأكيد منفصلة لكل رقم عند الانتهاء."
        )
        lines.append("")
        lines.append(
            "في أي وقت يمكنك أيضاً تعديل معلومات الحساب يدوياً (الاسم، اليوزر، الأجهزة "
            "المسجلة، طرد الجلسات) من «👑 أرقام المالك» ← اختر الرقم."
        )
        lines.append("")
    if report["failed"]:
        lines.append(f"❌ *فشلت ({len(report['failed'])})*")
        for item in report["failed"]:
            lines.append(f"• `{item['phone'] or 'بدون رقم'}` — {item['msg']}")
        lines.append("")
    if not report["stored"]:
        lines.append("لم يُنجز شيء — الجلسة/الجلسات الأصلية لم تُمس بأي شكل.")

    await msg.edit_text("\n".join(lines).strip() or "لا نتيجة.", parse_mode=ParseMode.MARKDOWN)

    # ── تدوير تلقائي بعد مهلة قصيرة (~10 ثوانٍ) لكل حساب سُجِّل دخوله بنجاح ──
    for item in report["stored"]:
        if item.get("phone"):
            asyncio.create_task(
                _auto_rotate_after_delay(item["phone"], api_id, api_hash,
                                          context.bot, user.id, delay=10)
            )

    return True


async def _auto_rotate_after_delay(phone: str, api_id: str, api_hash: str,
                                    bot, notify_chat_id: int, delay: int = 10):
    """بعد تسجيل الدخول للحساب مباشرة، ينتظر مهلة قصيرة ثم يُنشئ جلسة جديدة
    تلقائياً (بأي طريقة ممكنة)، يسجّل الدخول بها، ويطرد كل الجلسات الأخرى —
    بما فيها الجلسة الأصلية — بلا أي تدخّل من المالك. المالك يبقى قادراً في
    أي لحظة على تعديل معلومات الحساب يدوياً (اسم/يوزر/أجهزة) من «👑 أرقام
    المالك» سواء قبل أو بعد اكتمال هذا التدوير."""
    await asyncio.sleep(delay)
    rid = f"own:{phone}"
    db = _load()
    rec = db["records"].get(rid)
    if not rec or not rec.get("session"):
        return  # رُفع الرقم أو حُذف قبل أن يحين دور التدوير

    result = await create_fresh_session(rec["session"], api_id, api_hash)
    status = result.get("status")

    try:
        if status == "invalid":
            await bot.send_message(
                notify_chat_id,
                f"🔒 تعذّر التدوير التلقائي لرقم `{phone}` — الجلسة أصبحت منتهية قبل أن يحين دورها.",
                parse_mode=ParseMode.MARKDOWN,
            )
            return

        if status == "pending_2fa_reset":
            await bot.send_message(
                notify_chat_id,
                f"❓ *2FA مفعّل وكلمته مجهولة فعلاً لرقم* `{phone}` — لا يمكن إنشاء جلسة جديدة "
                f"بدون الكلمة الحقيقية (قيد أمني من تيليجرام نفسه).\n\n{result.get('msg', '')}\n\n"
                "طُردت كل الجلسات الأخرى الآن، وبدأت/استمرت مهلة إعادة تعيين 2FA الرسمية — "
                "ستكتمل تلقائياً بعدها.",
                parse_mode=ParseMode.MARKDOWN,
            )
            return

        if not result.get("ok"):
            await bot.send_message(
                notify_chat_id,
                f"❌ فشل التدوير التلقائي لرقم `{phone}`:\n{result.get('msg', '')}\n\n"
                f"يمكنك إعادة المحاولة يدوياً من «👑 أرقام المالك ← {phone} ← 🔁 تدوير كامل».",
                parse_mode=ParseMode.MARKDOWN,
            )
            return

        await bot.send_message(
            notify_chat_id,
            f"✅ *اكتمل التدوير التلقائي لرقم* `{phone}`!\n\n"
            "أُنشئت جلسة جديدة كلياً، سُجِّل الدخول بها، وطُردت كل الجلسات الأخرى — بما فيها "
            f"الجلسة الأصلية التي رُفعت.\n\n{result.get('msg', '')}",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception:
        logger.warning("session_import: تعذّر إرسال رسالة نتيجة التدوير التلقائي لرقم %s", phone)


async def auto_clone_session_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    handled = await maybe_auto_clone_session_from_message(update, context)
    if handled:
        raise ApplicationHandlerStop


__all__ = ["auto_clone_session_entry", "maybe_auto_clone_session_from_message"]
