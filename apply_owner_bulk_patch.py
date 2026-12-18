#!/usr/bin/env python3
"""يضيف ثلاثة أزرار لأرقام المالك المجهولة 2FA فقط (بدون الأعضاء):
«🚪 طرد فقط» و«🔐 إعادة 2FA فقط» و«🚪🔐 طرد + إعادة 2FA»، داخل
«📱 الأرقام ← 👑 أرقام المالك».

التشغيل من جذر الريبو (الذي فيه telegram_bot/):
    python apply_owner_bulk_patch.py

يعدّل ملفين فقط: telegram_bot/numbers_import.py و telegram_bot/application.py
(إضافة أسطر لا استبدال). يحفظ .bak ويتراجع عند فشل فحص الصياغة.
"""
import py_compile
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PKG = ROOT / "telegram_bot" if (ROOT / "telegram_bot").is_dir() else ROOT

SNIPPET = (Path(__file__).resolve().parent / "numbers_import_owner_bulk_snippet.py").read_text(encoding="utf-8")
# نزيل الشرطة الأولى الدالة على أنها snippet مستقل عند الدمج داخل numbers_import.py
_FUNCS_BLOCK = SNIPPET


def patch_numbers_import(text):
    if "_eligible_owner_unknown_kickable" in text:
        return text, "موجود مسبقاً"

    anchor = '\n__all__ = ["pull_numbers_button", "numbers_browse", "numbers_router", "numbers_twofa_reset_job"]\n'
    if anchor not in text:
        raise LookupError("لم أجد سطر __all__ في نهاية numbers_import.py")
    text = text.replace(anchor, "\n" + _FUNCS_BLOCK + "\n" + anchor.lstrip("\n"), 1)

    # 1) الأزرار الثلاثة داخل شاشة numo:owner (بعد حساب known_n/unknown_n).
    m = re.search(
        r'(        label = "👑 أرقام المالك" if owner else "👥 أرقام الأعضاء"\n'
        r'        buttons = \[\n'
        r'            \(f"🔐 2FA معروفة \(\{known_n\}\)", f"numf:\{scope\}:known:0"\),\n'
        r'            \(f"❓ 2FA مجهولة \(\{unknown_n\}\)", f"numf:\{scope\}:unknown:0"\),\n)'
        r'(            \("🔙 الأرقام", "numbers_browse"\),\n'
        r'        \]\n)',
        text,
    )
    if not m:
        raise LookupError("لم أجد كتلة أزرار شاشة numo: في numbers_import.py")
    insertion = (
        '        if owner:\n'
        '            kick_n = len(_eligible_owner_unknown_kickable(subset_all))\n'
        '            reset_n = len(_eligible_owner_unknown_resettable(subset_all))\n'
        '            if kick_n:\n'
        '                buttons.append((f"🚪 طرد كل الجلسات فقط للمجهولة ({kick_n})", "numownerbulk:kick:confirm"))\n'
        '            if reset_n:\n'
        '                buttons.append((f"🔐 إعادة 2FA فقط للمجهولة ({reset_n})", "numownerbulk:reset:confirm"))\n'
        '            if reset_n:\n'
        '                buttons.append((f"🚪🔐 طرد + إعادة 2FA للمجهولة ({reset_n})", "numownerbulk:both:confirm"))\n'
    )
    text = text[: m.end(2)] + insertion + text[m.end(2):]

    # 2) التوجيه: numownerbulk:<mode>:<confirm|go>
    router_anchor = '    if data.startswith("numkick:"):\n'
    if router_anchor not in text:
        raise LookupError("لم أجد مُعالج numkick: في numbers_router")
    router_block = '''    if data.startswith("numownerbulk:"):
        _, mode, action = data.split(":")
        if mode not in ("kick", "reset", "both"):
            return
        owner_records = _group(records, owner=True)
        eligible = (
            _eligible_owner_unknown_kickable(owner_records) if mode == "kick"
            else _eligible_owner_unknown_resettable(owner_records)
        )
        if action == "confirm":
            if not eligible:
                await query.answer("لا توجد أرقام مالك مؤهلة الآن.", show_alert=True)
                return
            await query.edit_message_text(
                f"👑 سيُطبَّق «{_OWNER_BULK_LABELS[mode]}» على *{len(eligible)}* "
                f"رقم مالك (2FA مجهولة فقط).\\n\\n{_OWNER_BULK_DESC[mode]}.\\n\\n"
                "العملية تعمل بالخلفية وقد تستغرق عدة دقائق، وستصلك رسالة تلخيصية عند الانتهاء.",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=kb_vertical([
                    ("✅ نعم، نفّذ", f"numownerbulk:{mode}:go"),
                    ("❌ إلغاء", "numo:owner"),
                ]))
            return
        if action == "go":
            if not eligible:
                await query.answer("لا توجد أرقام مالك مؤهلة الآن.", show_alert=True)
                return
            api_id, api_hash = db.get("api_id"), db.get("api_hash")
            if not api_id or not api_hash:
                await query.answer("⚠️ بيانات الاتصال (API) غير محفوظة، أعد السحب.", show_alert=True)
                return
            await query.edit_message_text(
                f"⏳ بدأت «{_OWNER_BULK_LABELS[mode]}» بالخلفية لـ *{len(eligible)}* رقم مالك. "
                "ستصلك رسالة تلخيصية هنا عند الانتهاء.",
                parse_mode=ParseMode.MARKDOWN)
            asyncio.create_task(_bulk_action_owner_unknown(context.bot, eligible, api_id, api_hash, mode))
            return
        return

'''
    text = text.replace(router_anchor, router_block + router_anchor, 1)
    return text, "تمت إضافة الأزرار الثلاثة والمنطق الخاص بها"


def patch_application(text):
    old = '    elif data.startswith(("numo:", "numf:", "numc:", "numn:", "numget:", "numkick:", "numbulkkick:")):\n'
    if 'numownerbulk:' in text:
        return text, "موجود مسبقاً"
    if old not in text:
        raise LookupError('لم أجد سطر التوجيه startswith(("numo:", ...)) في application.py')
    new = old.replace('"numbulkkick:"', '"numbulkkick:", "numownerbulk:"')
    return text.replace(old, new, 1), "تمت إضافة numownerbulk: لتوجيه الكولباك"


PATCHES = [
    ("numbers_import.py", patch_numbers_import),
    ("application.py", patch_application),
]


def main():
    for name, fn in PATCHES:
        path = PKG / name
        if not path.exists():
            sys.exit(f"✖ الملف غير موجود: {path}")
        original = path.read_text(encoding="utf-8")
        try:
            patched, note = fn(original)
        except LookupError as exc:
            sys.exit(f"✖ {name}: {exc}. لم يُعدَّل أي شيء بعد هذا الملف.")
        if patched != original:
            shutil.copy2(path, str(path) + ".bak")
            path.write_text(patched, encoding="utf-8")
            try:
                py_compile.compile(str(path), doraise=True)
            except py_compile.PyCompileError as exc:
                shutil.copy2(str(path) + ".bak", path)
                sys.exit(f"✖ {name}: فشل فحص الصياغة وتم التراجع: {exc}")
        print(f"✔ {name}: {note}")
    print("\nتم. انشر التعديلات وجرّب الأزرار على رقم أو رقمين أولاً.")


if __name__ == "__main__":
    main()
