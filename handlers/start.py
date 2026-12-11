from html import escape
import math
from telegram import Update
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes
from config import get_settings
from database import get_session
from handlers.subscription import send_subscription_prompt
from keyboards import collection_files_keyboard, main_menu_keyboard
from services.access_service import AccessService
from services.file_service import FileService, format_file_size

access_service = AccessService()
file_service = FileService()


def build_collection_caption(title: str, keyword: str, files: list, page: int, total: int, per_page: int) -> str:
    total_pages = max(1, math.ceil(total / per_page))
    lines = [
        f"📦 <b>{escape(title)}</b>",
        f"🔑 Keyword: <code>{escape(keyword)}</code> • Total Files: <b>{total}</b>",
        f"📄 Page <b>{page}</b> of <b>{total_pages}</b>\n",
    ]
    start_idx = (page - 1) * per_page + 1
    for idx, f in enumerate(files, start=start_idx):
        cat_name = f.category.name if f.category else "Other"
        size_str = format_file_size(f.file_size)
        lines.append(
            f"<b>{idx}.</b> {escape(f.title)}\n"
            f"    └ <i>{escape(f.file_type.upper())}</i> • {size_str} • {escape(cat_name)}"
        )
    lines.append("\n👇 Tap a file button below to download:")
    return "\n".join(lines)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.effective_message:
        return

    allowed_rate, retry_after = access_service.rate_limiter.check(update.effective_user.id)
    if not allowed_rate:
        await update.effective_message.reply_text(
            f"⏳ Rate limit exceeded. Please wait {retry_after}s before trying again."
        )
        return

    payload = context.args[0].strip() if context.args else ""

    async with get_session() as session:
        user = await access_service.sync_user(session, update.effective_user)
        is_admin = await access_service.is_admin(session, user.id)

        if payload:
            keyword_slug = payload.lower()
            allowed, reason = await access_service.can_access_files(session, context.bot, user)
            if not allowed:
                await send_subscription_prompt(
                    update=update,
                    context=context,
                    verify_callback=f"sub:verify:kw:{keyword_slug}",
                    reason=reason,
                )
                return

            per_page = get_settings().items_per_page
            kw, files, total = await file_service.get_files_by_keyword(
                session=session,
                raw_keyword=keyword_slug,
                offset=0,
                limit=per_page,
            )
            if kw is None or total == 0:
                await update.effective_message.reply_text(
                    f"❌ No collection or files found for keyword <code>{escape(keyword_slug)}</code>.\n\n"
                    "Use the menu below to search or browse available files.",
                    reply_markup=main_menu_keyboard(is_admin=is_admin),
                    parse_mode="HTML",
                )
                return

            text = build_collection_caption(kw.title, kw.keyword, files, 1, total, per_page)
            await update.effective_message.reply_text(
                text=text,
                reply_markup=collection_files_keyboard(
                    keyword=kw.keyword,
                    files=files,
                    page=1,
                    total_items=total,
                    per_page=per_page,
                ),
                parse_mode="HTML",
            )
            return

        welcome_text = (
            f"☁️ <b>Welcome to Hamsan Cloud Storage, {escape(update.effective_user.first_name or 'User')}!</b>\n\n"
            "Access curated collections, episodes, software, and documents delivered instantly straight to your chat.\n\n"
            "Use the buttons below to search by title/keyword, browse categories, or review your download history."
        )
        await update.effective_message.reply_text(
            text=welcome_text,
            reply_markup=main_menu_keyboard(is_admin=is_admin),
            parse_mode="HTML",
        )


async def handle_collection_pagination(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data or not update.effective_user:
        return

    # kw:page:<keyword>:<page>
    parts = query.data.split(":", 3)
    if len(parts) != 4:
        await query.answer()
        return

    keyword_slug = parts[2]
    page = max(1, int(parts[3]))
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
                verify_callback=f"sub:verify:kw:{keyword_slug}",
                reason=reason,
            )
            return

        kw, files, total = await file_service.get_files_by_keyword(
            session=session,
            raw_keyword=keyword_slug,
            offset=offset,
            limit=per_page,
        )
        if kw is None or not files:
            await query.answer("No more items on this page.", show_alert=True)
            return

        await query.answer()
        text = build_collection_caption(kw.title, kw.keyword, files, page, total, per_page)
        await query.edit_message_text(
            text=text,
            reply_markup=collection_files_keyboard(
                keyword=kw.keyword,
                files=files,
                page=page,
                total_items=total,
                per_page=per_page,
            ),
            parse_mode="HTML",
        )


async def handle_menu_navigation(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data or not update.effective_user:
        return

    action = query.data.split(":", 1)[1]
    async with get_session() as session:
        user = await access_service.sync_user(session, update.effective_user)
        is_admin = await access_service.is_admin(session, user.id)

        if action == "home":
            await query.answer()
            await query.edit_message_text(
                "☁️ <b>Hamsan Cloud Storage — Main Menu</b>\n\nChoose an action below:",
                reply_markup=main_menu_keyboard(is_admin=is_admin),
                parse_mode="HTML",
            )
        elif action == "help":
            await query.answer()
            help_text = (
                "❓ <b>How to Use Hamsan Cloud Storage</b>\n\n"
                "• <b>Deep Links:</b> Open any shared <code>?start=keyword</code> link to load a complete file collection.\n"
                "• <b>Search Files:</b> Tap <i>Search Files</i> or send <code>/search &lt;query&gt;</code> to search by title, keyword, or category.\n"
                "• <b>Browse Categories:</b> Explore files organized by Anime, Movies, Software, Documents, Images, Videos, and Archives.\n"
                "• <b>My Downloads:</b> Quickly re-access files you previously downloaded."
            )
            await query.edit_message_text(
                help_text,
                reply_markup=main_menu_keyboard(is_admin=is_admin),
                parse_mode="HTML",
            )


async def handle_noop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()


def register_start_handlers(app) -> None:
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CallbackQueryHandler(handle_collection_pagination, pattern=r"^kw:page:"))
    app.add_handler(CallbackQueryHandler(handle_menu_navigation, pattern=r"^menu:(home|help)$"))
    app.add_handler(CallbackQueryHandler(handle_noop, pattern=r"^noop$"))
  
