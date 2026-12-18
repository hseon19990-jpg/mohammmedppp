# ==================== أزرار المالك الثلاثة: طرد/إعادة 2FA لحسابات المالك المجهولة فقط ====================
def _eligible_owner_unknown_kickable(records: dict) -> list:
    """أرقام المالك فقط (ليس الأعضاء)، 2FA مجهولة، ولها جلسة — صالحة للطرد
    بصرف النظر عن وجود مهلة إعادة تعيين سابقة (الطرد لا يتأثر بها)."""
    return [
        rid for rid, r in records.items()
        if r.get("owner")
        and not str(r.get("twofa") or "").strip()
        and r.get("session")
    ]


def _eligible_owner_unknown_resettable(records: dict) -> list:
    """أرقام المالك فقط، 2FA مجهولة، ولها جلسة، ولم تُجدوَل لها إعادة تعيين
    بعد — نفس شرط الزر الجماعي العام لكنه مقصور على المالك."""
    return [
        rid for rid, r in records.items()
        if r.get("owner")
        and not str(r.get("twofa") or "").strip()
        and not r.get("twofa_reset_date")
        and r.get("session")
    ]


_OWNER_BULK_LABELS = {
    "kick": "🚪 طرد كل الجلسات فقط",
    "reset": "🔐 إعادة تعيين 2FA فقط",
    "both": "🚪🔐 طرد الجلسات + إعادة 2FA",
}
_OWNER_BULK_DESC = {
    "kick": "طرد كل الجلسات الأخرى فقط، بلا أي لمس لكلمة 2FA",
    "reset": "بدء/إكمال إعادة تعيين 2FA فقط، بلا طرد للجلسات",
    "both": "طرد كل الجلسات الأخرى ثم بدء/إكمال إعادة تعيين 2FA",
}


async def _bulk_action_owner_unknown(bot, rids: list, api_id: str, api_hash: str, mode: str):
    """مثل _bulk_kick_and_reset_all لكن مقصورة على أرقام المالك المجهولة 2FA،
    وقابلة لتنفيذ الطرد فقط أو إعادة التعيين فقط أو الاثنين معاً (mode)."""
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from telethon.tl.functions.auth import ResetAuthorizationsRequest
        from telethon.tl.functions.account import GetPasswordRequest, ResetPasswordRequest
    except ImportError:
        try:
            await bot.send_message(OWNER_ID, "⚠️ مكتبة telethon غير مثبتة، تعذّر تنفيذ العملية الجماعية.")
        except Exception:
            pass
        return

    kicked = kick_failed = done_now = scheduled = reset_failed = expired = 0
    do_kick = mode in ("kick", "both")
    do_reset = mode in ("reset", "both")

    for rid in rids:
        db = _load()
        rec = db["records"].get(rid)
        if not rec or not rec.get("session"):
            continue
        phone = rec.get("phone") or rid
        client = TelegramClient(StringSession(rec["session"]), int(api_id), api_hash)
        try:
            await asyncio.wait_for(client.connect(), timeout=20)
            if not await asyncio.wait_for(client.is_user_authorized(), timeout=10):
                expired += 1
                await client.disconnect()
                await asyncio.sleep(2)
                continue

            if do_kick:
                try:
                    await asyncio.wait_for(client(ResetAuthorizationsRequest()), timeout=15)
                    kicked += 1
                except Exception:
                    kick_failed += 1  # نكمل حتى لو تعذّر الطرد لهذا الحساب تحديداً

            if do_reset:
                pwd_state = await client(GetPasswordRequest())
                if not pwd_state.has_password:
                    await client.edit_2fa(new_password=OWNER_FIXED_2FA_PASSWORD, hint="Auto")
                    rec["twofa"] = OWNER_FIXED_2FA_PASSWORD
                    rec.pop("twofa_reset_date", None)
                    _save_record(rid, rec)
                    done_now += 1
                else:
                    try:
                        result = await client(ResetPasswordRequest())
                    except Exception:
                        reset_failed += 1
                        result = None
                    if result is not None:
                        retry_raw = getattr(result, "retry_date", None) or getattr(result, "until_date", None)
                        retry_dt = None
                        if isinstance(retry_raw, (int, float)):
                            retry_dt = datetime.fromtimestamp(retry_raw, tz=timezone.utc)
                        elif isinstance(retry_raw, datetime):
                            retry_dt = retry_raw if retry_raw.tzinfo else retry_raw.replace(tzinfo=timezone.utc)
                        if retry_dt:
                            rec["twofa_reset_date"] = retry_dt.isoformat()
                            _save_record(rid, rec)
                            scheduled += 1
                        else:
                            await client.edit_2fa(new_password=OWNER_FIXED_2FA_PASSWORD)
                            rec["twofa"] = OWNER_FIXED_2FA_PASSWORD
                            rec.pop("twofa_reset_date", None)
                            _save_record(rid, rec)
                            done_now += 1
            await client.disconnect()
        except Exception as exc:
            if do_reset:
                reset_failed += 1
            if do_kick:
                kick_failed += 1
            logger.warning("owner bulk(%s) failed for %s (%s)", mode, phone, type(exc).__name__)
            try:
                await client.disconnect()
            except Exception:
                pass
        await asyncio.sleep(2)

    lines = [f"✅ *انتهت عملية «{_OWNER_BULK_LABELS[mode]}» لأرقام المالك*", ""]
    if do_kick:
        lines.append(f"🚪 طُردت جلساتها: *{kicked}*")
        if kick_failed:
            lines.append(f"⚠️ تعذّر طرد جلساتها: *{kick_failed}*")
    if do_reset:
        lines.append(f"🔐 فُعِّلت الكلمة الثابتة فوراً: *{done_now}*")
        lines.append(f"⏳ بدأت مهلة الانتظار (ستُكمَل تلقائياً لاحقاً): *{scheduled}*")
        if reset_failed:
            lines.append(f"⚠️ فشلت إعادة التعيين: *{reset_failed}*")
    if expired:
        lines.append(f"❌ جلسة منتهية/غير مصرّحة: *{expired}*")
    try:
        await bot.send_message(OWNER_ID, "\n".join(lines), parse_mode=ParseMode.MARKDOWN)
    except Exception:
        pass
