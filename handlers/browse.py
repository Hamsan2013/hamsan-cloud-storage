from html import escape
import math
from telegram import Update
from telegram.ext import CallbackQueryHandler, ContextTypes
from config import get_settings
from database import get_session
from handlers.subscription import send_subscription_prompt
from keyboards import categories_keyboard, main_menu_keyboard, paginated_files_keyboard
from services.access_service import AccessService
from services.file_service import FileService, format_file_size

access_service = AccessService()
file_service = FileService()


async def handle_browse_categories(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not update.effective_user:
        return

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

        categories_counts = await file_service.list_categories_with_counts(session)
        await query.answer()
        await query.edit_message_text(
            "📂 <b>Browse by Category</b>\n\nSelect a category below to view stored files:",
            reply_markup=categories_keyboard(categories_counts),
            parse_mode="HTML",
        )


async def handle_view_category_files(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data or not update.effective_user:
        return

    # cat:view:<category_id>:<page>
    parts = query.data.split(":")
    if len(parts) != 4:
        await query.answer()
        return

    category_id = int(parts[2])
    page = max(1, int(parts[3]))
    per_page = get_settings().items_per_page
    offset = (page - 1) * per_page

    async with get_session() as session:
        user = await access_service.sync_user(session, update.effective_user)
        is_admin = await access_service.is_admin(session, user.id)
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

        category, files, total = await file_service.get_files_by_category(
            session=session,
            category_id=category_id,
            offset=offset,
            limit=per_page,
        )
        if category is None:
            await query.answer("Category not found.", show_alert=True)
            return

        if total == 0:
            await query.answer("No files in this category yet.", show_alert=True)
            return

        await query.answer()
        total_pages = max(1, math.ceil(total / per_page))
        lines = [
            f"📁 <b>Category: {escape(category.name)}</b>",
            f"Total Files: <b>{total}</b> • Page <b>{page}/{total_pages}</b>\n",
        ]
        start_idx = offset + 1
        for idx, f in enumerate(files, start=start_idx):
            kw_slug = f.keyword.keyword if f.keyword else "-"
            lines.append(
                f"<b>{idx}.</b> {escape(f.title)}\n"
                f"    └ 🔑 <code>{escape(kw_slug)}</code> • {f.file_type.upper()} • {format_file_size(f.file_size)}"
            )

        await query.edit_message_text(
            text="\n".join(lines),
            reply_markup=paginated_files_keyboard(
                files=files,
                page=page,
                total_items=total,
                per_page=per_page,
                page_prefix=f"cat:view:{category_id}",
            ),
            parse_mode="HTML",
        )


async def handle_my_downloads(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not update.effective_user:
        return

    async with get_session() as session:
        user = await access_service.sync_user(session, update.effective_user)
        is_admin = await access_service.is_admin(session, user.id)
        history = await file_service.get_user_downloads(session, user.id, limit=10)

        await query.answer()
        if not history:
            await query.edit_message_text(
                "📥 <b>My Downloads</b>\n\nYou haven't downloaded any files yet.",
                reply_markup=main_menu_keyboard(is_admin=is_admin),
                parse_mode="HTML",
            )
            return

        seen_files = []
        seen_ids: set[int] = set()
        lines = ["📥 <b>Recent Downloads</b>\n"]
        for idx, (dl_rec, file_rec) in enumerate(history, start=1):
            ts = dl_rec.downloaded_at.strftime("%Y-%m-%d %H:%M UTC")
            lines.append(
                f"<b>{idx}.</b> {escape(file_rec.title)}\n"
                f"    └ {format_file_size(file_rec.file_size)} • <i>{ts}</i>"
            )
            if file_rec.id not in seen_ids:
                seen_ids.add(file_rec.id)
                seen_files.append(file_rec)

        await query.edit_message_text(
            text="\n".join(lines),
            reply_markup=paginated_files_keyboard(
                files=seen_files[:8],
                page=1,
                total_items=len(seen_files[:8]),
                per_page=10,
                page_prefix="noop",
            ),
            parse_mode="HTML",
        )


def register_browse_handlers(app) -> None:
    app.add_handler(CallbackQueryHandler(handle_browse_categories, pattern=r"^menu:categories$"))
    app.add_handler(CallbackQueryHandler(handle_view_category_files, pattern=r"^cat:view:\d+:\d+$"))
    app.add_handler(CallbackQueryHandler(handle_my_downloads, pattern=r"^menu:downloads$"))
  
