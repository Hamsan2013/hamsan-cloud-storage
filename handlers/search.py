from html import escape
import math
from telegram import Update
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)
from config import get_settings
from database import get_session
from handlers.subscription import send_subscription_prompt
from keyboards import main_menu_keyboard, paginated_files_keyboard
from services.access_service import AccessService
from services.file_service import FileService, format_file_size

WAITING_SEARCH_QUERY = 1

access_service = AccessService()
file_service = FileService()


def format_search_results(query_str: str, files: list, page: int, total: int, per_page: int) -> str:
    total_pages = max(1, math.ceil(total / per_page))
    lines = [
        f"🔍 <b>Search Results for:</b> <code>{escape(query_str)}</code>",
        f"Found <b>{total}</b> file(s) • Page <b>{page}/{total_pages}</b>\n",
    ]
    start_idx = (page - 1) * per_page + 1
    for idx, f in enumerate(files, start=start_idx):
        cat_name = f.category.name if f.category else "Other"
        kw_name = f.keyword.keyword if f.keyword else "-"
        lines.append(
            f"<b>{idx}.</b> {escape(f.title)}\n"
            f"    └ 🔑 <code>{escape(kw_name)}</code> • 📁 {escape(cat_name)} • {format_file_size(f.file_size)}"
        )
    return "\n".join(lines)


async def search_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.effective_user or not update.effective_message:
        return ConversationHandler.END

    allowed_rate, retry_after = access_service.rate_limiter.check(update.effective_user.id)
    if not allowed_rate:
        await update.effective_message.reply_text(f"⏳ Rate limit exceeded. Wait {retry_after}s.")
        return ConversationHandler.END

    query_str = " ".join(context.args).strip() if context.args else ""
    if not query_str:
        await update.effective_message.reply_text(
            "🔍 Send the <b>title, keyword, or category</b> you want to search for (or /cancel):",
            parse_mode="HTML",
        )
        return WAITING_SEARCH_QUERY

    await execute_search(update, context, query_str, page=1)
    return ConversationHandler.END


async def search_button_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    await query.answer()
    await query.edit_message_text(
        "🔍 <b>Search Cloud Storage</b>\n\nSend a file title, keyword, or category name (or send /cancel):",
        parse_mode="HTML",
    )
    return WAITING_SEARCH_QUERY


async def receive_search_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.effective_message or not update.effective_message.text:
        return WAITING_SEARCH_QUERY
    query_str = update.effective_message.text.strip()
    await execute_search(update, context, query_str, page=1)
    return ConversationHandler.END


async def cancel_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_message and update.effective_user:
        async with get_session() as session:
            is_admin = await access_service.is_admin(session, update.effective_user.id)
        await update.effective_message.reply_text(
            "Search cancelled.",
            reply_markup=main_menu_keyboard(is_admin=is_admin),
        )
    return ConversationHandler.END


async def execute_search(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    query_str: str,
    page: int = 1,
) -> None:
    if not update.effective_user or not update.effective_message:
        return

    context.user_data["last_search_query"] = query_str
    per_page = get_settings().items_per_page
    offset = (page - 1) * per_page

    async with get_session() as session:
        user = await access_service.sync_user(session, update.effective_user)
        is_admin = await access_service.is_admin(session, user.id)
        allowed, reason = await access_service.can_access_files(session, context.bot, user)
        if not allowed:
            await send_subscription_prompt(
                update=update,
                context=context,
                verify_callback="sub:verify:menu",
                reason=reason,
            )
            return

        files, total = await file_service.search_files(
            session=session,
            query=query_str,
            offset=offset,
            limit=per_page,
        )
        if total == 0:
            await update.effective_message.reply_text(
                f"🔍 No files matched <code>{escape(query_str)}</code>.",
                reply_markup=main_menu_keyboard(is_admin=is_admin),
                parse_mode="HTML",
            )
            return

        text = format_search_results(query_str, files, page, total, per_page)
        await update.effective_message.reply_text(
            text=text,
            reply_markup=paginated_files_keyboard(
                files=files,
                page=page,
                total_items=total,
                per_page=per_page,
                page_prefix="search:page",
            ),
            parse_mode="HTML",
        )


async def handle_search_pagination(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data or not update.effective_user:
        return

    page = max(1, int(query.data.split(":")[-1]))
    query_str = context.user_data.get("last_search_query", "")
    if not query_str:
        await query.answer("Search session expired. Start a new search.", show_alert=True)
        return

    per_page = get_settings().items_per_page
    offset = (page - 1) * per_page

    async with get_session() as session:
        user = await access_service.sync_user(session, update.effective_user)
        allowed, reason = await access_service.can_access_files(session, context.bot, user)
        if not allowed:
            await query.answer()
            await send_subscription_prompt(
                update=update,
                context=context,
                verify_callback="sub:verify:menu",
                reason=reason,
            )
            return

        files, total = await file_service.search_files(
            session=session,
            query=query_str,
            offset=offset,
            limit=per_page,
        )
        if not files:
            await query.answer("No items on this page.", show_alert=True)
            return

        await query.answer()
        text = format_search_results(query_str, files, page, total, per_page)
        await query.edit_message_text(
            text=text,
            reply_markup=paginated_files_keyboard(
                files=files,
                page=page,
                total_items=total,
                per_page=per_page,
                page_prefix="search:page",
            ),
            parse_mode="HTML",
        )


def register_search_handlers(app) -> None:
    conv = ConversationHandler(
        entry_points=[
            CommandHandler("search", search_command),
            CallbackQueryHandler(search_button_entry, pattern=r"^menu:search$"),
        ],
        states={
            WAITING_SEARCH_QUERY: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_search_query),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel_search)],
        per_message=False,
    )
    app.add_handler(conv)
    app.add_handler(CallbackQueryHandler(handle_search_pagination, pattern=r"^search:page:\d+$"))
  
