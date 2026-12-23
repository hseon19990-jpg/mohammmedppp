"""قائمة أسعار الجلسات: للعرض فقط، بلا شراء ولا خصم ولا طلبات."""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from telegram_bot.core import *
from telegram_bot.store import tg_lion_country_flag

# أسعار الجلسات للعرض فقط (ثابتة، منقولة من الصفحة الأولى في TG-Lion بتاريخ 2026-12-23).
SESSION_PRICES = [
    ("BD", "0.17"),
    ("SA", "0.38"),
    ("RU", "0.64"),
    ("IT", "0.4"),
    ("MX", "0.18"),
    ("KZ", "0.44"),
    ("US", "0.17"),
    ("EG", "0.18"),
    ("IQ", "0.52"),
    ("TR", "0.34"),
    ("VE", "0.32"),
    ("CO", "0.17"),
    ("FR", "0.36"),
    ("AR", "0.28"),
    ("NL", "0.36"),
    ("GB", "0.22"),
    ("TH", "0.22"),
    ("ES", "0.48"),
    ("TN", "0.28"),
    ("MA", "0.17"),
    ("IN", "0.17"),
    ("VN", "0.3"),
    ("AE", "0.6"),
    ("PE", "0.34"),
    ("TZ", "0.17"),
    ("GT", "0.38"),
    ("ID", "0.17"),
    ("KH", "0.28"),
    ("SD", "0.18"),
    ("SZ", "0.24"),
    ("NG", "0.17"),
    ("IL", "0.3"),
    ("PH", "0.18"),
    ("RO", "0.48"),
    ("ET", "0.17"),
    ("NI", "0.4"),
    ("PY", "0.34"),
    ("NP", "0.17"),
    ("CA", "0.17"),
    ("PL", "0.22"),
    ("KE", "0.18"),
    ("MM", "0.17"),
    ("BO", "0.36"),
    ("CR", "0.26"),
    ("JP", "0.32"),
    ("CL", "0.17"),
    ("CU", "0.24"),
    ("PA", "0.34"),
]
_VIEW_ONLY = "للعرض فقط، غير متاح للشراء."


def _visible(config: dict = None) -> bool:
    return (config or load_config()).get("tg_lion_sessions_visible", True)


async def tg_lion_ses_catalog(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0):
    if not await check_forced_channel(update, context):
        return
    context.user_data.pop("tg_lion_ses_confirmation", None)
    context.user_data.pop("tg_lion_ses_qty_flow", None)
    context.user_data.pop("tg_lion_ses_search_page", None)
    query = update.callback_query
    if not query:
        return
    if not _visible():
        await query.answer("هذا القسم مخفي حالياً.", show_alert=True)
        return
    await query.answer()
    buttons = [InlineKeyboardButton(f"{tg_lion_country_flag(code)} {code} {price}$",
                                    callback_data=f"tg_lion_ses_country:{code}:0")
               for code, price in SESSION_PRICES]
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    rows.append([InlineKeyboardButton("🔙 رجوع", callback_data="tg_lion_type_menu")])
    await query.edit_message_text(
        f"📋 <b>أسعار الجلسات</b>\n\n{_VIEW_ONLY}",
        parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))


async def _view_only_alert(update: Update):
    if update.callback_query:
        await update.callback_query.answer(_VIEW_ONLY, show_alert=True)


async def tg_lion_ses_type_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await tg_lion_ses_catalog(update, context)


# الأزرار القديمة (في رسائل سابقة) لا تنفذ أي طلب ولا تخصم شيئاً.
async def tg_lion_ses_country_menu(update, context, code: str, page: int):
    await _view_only_alert(update)


async def tg_lion_ses_search_start(update, context, page: int):
    await _view_only_alert(update)


async def tg_lion_ses_search_cancel(update, context, page: int):
    await tg_lion_ses_catalog(update, context)


async def tg_lion_ses_search_country_input(update, context):
    context.user_data.pop("tg_lion_ses_search_page", None)


async def tg_lion_ses_handle_text(update, context) -> bool:
    context.user_data.pop("tg_lion_ses_qty_flow", None)
    return False


async def tg_lion_ses_cancel_order(update, context, page: int):
    await tg_lion_ses_catalog(update, context)


async def tg_lion_ses_confirm_order(update, context, code: str, page: int):
    context.user_data.pop("tg_lion_ses_confirmation", None)
    await _view_only_alert(update)


# ==================== تبديل الظهور (owner) ====================
async def toggle_tg_lion_sessions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if update.effective_user.id != OWNER_ID:
        await query.answer("🚫", show_alert=True)
        return
    config = load_config()
    visible = not _visible(config)
    config["tg_lion_sessions_visible"] = visible
    save_config(config)
    await query.answer("✅ تم إظهار القسم." if visible else "✅ تم إخفاء القسم.")
    from telegram_bot.store import owner_store_section
    await owner_store_section(update, context)


__all__ = [name for name in globals() if not name.startswith("__")]
