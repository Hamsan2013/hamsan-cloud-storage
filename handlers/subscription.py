from html import escape
from telegram import Update
from telegram.ext import CallbackQueryHandler, ContextTypes
from config import get_settings
from database import get_session
from keyboards import collection_files_keyboard, main_menu_keyboard, subscription_required_keyboard
from services.access_service import AccessService
from services.file_service import FileService
from services.telegram_service import TelegramStorageService

access_service = AccessService()
file_service = FileService()


async def send_subscription_prompt(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    verify_callback: str,
    reason: str = "subscription_required",
) -> None:
    async with get_session() as session:
        _, invite_link = await access_service.get_subscription_config(session)

    if reason == "banned":
        text = "🚫 <b>Access Denied</b>\n\nYour account has been restricted from accessing this bot."
        if update.callback_query:
            await update.callback_query.answer("Account restricted.", show_alert=True)
            await update.callback_query.edit_message_text(text, parse_mode="HTML")
        elif update.effective_message:
            await update.effective_message.reply_text(text, parse_mode="HTML")
        return

    if reason == "approval_required":
        user_id = update.effective_user.id if update.effective_user else 0
        text = (
            "🔐 <b>Administrator Approval Required</b>\n\n"
            "This cloud repository currently requires manual administrator approval before files can be accessed.\n\n"
            f"Your Telegram ID: <code>{user_id}</code>\n"
            "Share your ID with an administrator to request access."
        )
        if update.callback_query:
            await update.callback_query.answer("Approval required.", show_alert=True)
            await update.callback_query.edit_message_text(text, parse_mode="HTML")
        elif update.effective_message:
            await update.effective_message.reply_text(text, parse_mode="HTML")
        return

    text = (
        "📢 <b>Channel Subscription Required</b>\n\n"
        "To unlock and download files from <b>Hamsan Cloud Storage</b>, you must subscribe to our official channel first.\n\n"
        "1. Tap <b>Join Channel</b> below.\n"
        "2. Return here and tap <b>I've Subscribed</b> to verify instantly."
    )
    markup = subscription_required_keyboard(
        invite_link=invite_link,
        verify_callback=verify_callback,
    )

    if update.callback_query:
        await update.callback_query.edit_message_text(
            text=text,
            reply_markup=markup,
            parse_mode="HTML",
        )
    elif update.effective_message:
        await update.effective_message.reply_text(
            text=text,
            reply_markup=markup,
            parse_mode="HTML",
        )


async def handle_verify_subscription_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    query = update.callback_query
    if not query or not query.data or not update.effective_user:
        return

    # Callback format: sub:verify:<action>:<target>
    parts = query.data.split(":", 3)
    action = parts[2] if len(parts) > 2 else "menu"
    target = parts[3] if len(parts) > 3 else ""

    async with get_session() as session:
        user = await access_service.sync_user(session, update.effective_user)
        allowed, reason = await access_service.can_access_files(session, context.bot, user)
        is_admin = await access_service.is_admin(session, user.id)

        if not allowed:
            await query.answer(
                "❌ Subscription not detected yet. Please join the channel first!",
                show_alert=True,
            )
            await send_subscription_prompt(
                update=update,
                context=context,
                verify_callback=query.data,
                reason=reason,
            )
            return

        await query.answer("✅ Subscription verified!")

        if action == "kw" and target:
            per_page = get_settings().items_per_page
            kw, files, total = await file_service.get_files_by_keyword(
                session=session,
                raw_keyword=target,
                offset=0,
                limit=per_page,
            )
            if kw is None or total == 0:
                await query.edit_message_text(
                    f"⚠️ No files found for keyword <code>{escape(target)}</code>.",
                    reply_markup=main_menu_keyboard(is_admin=is_admin),
                    parse_mode="HTML",
                )
                return

            header = (
                f"📦 <b>Collection:</b> {escape(kw.title)}\n"
                f"🔑 <b>Keyword:</b> <code>{escape(kw.keyword)}</code>\n"
                f"📊 <b>Total Files:</b> {total}\n\n"
                "Select any file below to receive it immediately:"
            )
            await query.edit_message_text(
                text=header,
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

        if action == "dl" and target.isdigit():
            file_rec = await file_service.get_file_by_id(session, int(target))
            if file_rec is None:
                await query.edit_message_text(
                    "⚠️ That file is no longer available.",
                    reply_markup=main_menu_keyboard(is_admin=is_admin),
                )
                return

            settings = get_settings()
            tg_service = TelegramStorageService(settings.storage_channel_id)
            await tg_service.deliver_stored_file(
                bot=context.bot,
                recipient_chat_id=user.id,
                source_channel_id=file_rec.source_channel_id,
                source_message_id=file_rec.source_message_id,
                protect_content=settings.protect_content,
            )
            await file_service.record_download(session, user.id, file_rec)
            await query.edit_message_text(
                f"✅ Delivered: <b>{escape(file_rec.title)}</b>",
                reply_markup=main_menu_keyboard(is_admin=is_admin),
                parse_mode="HTML",
            )
            return

        await query.edit_message_text(
            "✅ <b>Verified!</b> Welcome to <b>Hamsan Cloud Storage</b>.\nChoose an option below:",
            reply_markup=main_menu_keyboard(is_admin=is_admin),
            parse_mode="HTML",
        )


def register_subscription_handlers(app) -> None:
    app.add_handler(CallbackQueryHandler(handle_verify_subscription_callback, pattern=r"^sub:verify:"))
  
