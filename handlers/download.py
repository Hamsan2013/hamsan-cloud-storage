import asyncio
from html import escape
import logging
from telegram import Update
from telegram.error import TelegramError
from telegram.ext import CallbackQueryHandler, ContextTypes
from config import get_settings
from database import get_session
from handlers.subscription import send_subscription_prompt
from services.access_service import AccessService
from services.file_service import FileService
from services.telegram_service import TelegramStorageService

logger = logging.getLogger(__name__)

access_service = AccessService()
file_service = FileService()


async def handle_single_file_download(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data or not update.effective_user:
        return

    allowed_rate, retry_after = access_service.rate_limiter.check(update.effective_user.id)
    if not allowed_rate:
        await query.answer(f"⏳ Slow down! Try again in {retry_after}s.", show_alert=True)
        return

    # dl:file:<file_id>
    file_id = int(query.data.split(":")[-1])
    settings = get_settings()
    tg_service = TelegramStorageService(settings.storage_channel_id)

    async with get_session() as session:
        user = await access_service.sync_user(session, update.effective_user)
        allowed, reason = await access_service.can_access_files(session, context.bot, user)
        if not allowed:
            await query.answer()
            await send_subscription_prompt(
                update=update,
                context=context,
                verify_callback=f"sub:verify:dl:{file_id}",
                reason=reason,
            )
            return

        file_rec = await file_service.get_file_by_id(session, file_id)
        if file_rec is None:
            await query.answer("❌ File not found or removed.", show_alert=True)
            return

        try:
            await tg_service.deliver_stored_file(
                bot=context.bot,
                recipient_chat_id=user.id,
                source_channel_id=file_rec.source_channel_id,
                source_message_id=file_rec.source_message_id,
                protect_content=settings.protect_content,
            )
        except TelegramError as exc:
            logger.error("Failed to copy message %s from %s: %s", file_rec.source_message_id, file_rec.source_channel_id, exc)
            await query.answer(
                "⚠️ Unable to retrieve this file from storage. Please notify an admin.",
                show_alert=True,
            )
            return

        await file_service.record_download(session, user.id, file_rec)
        await query.answer(f"📤 Sent: {file_rec.title[:45]}")


async def handle_batch_page_download(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data or not update.effective_user:
        return

    allowed_rate, retry_after = access_service.rate_limiter.check(update.effective_user.id)
    if not allowed_rate:
        await query.answer(f"⏳ Slow down! Try again in {retry_after}s.", show_alert=True)
        return

    # dl:batch:<keyword>:<page>
    parts = query.data.split(":", 3)
    if len(parts) != 4:
        await query.answer()
        return

    keyword_slug = parts[2]
    page = max(1, int(parts[3]))
    settings = get_settings()
    per_page = settings.items_per_page
    offset = (page - 1) * per_page
    tg_service = TelegramStorageService(settings.storage_channel_id)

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

        kw, files, _ = await file_service.get_files_by_keyword(
            session=session,
            raw_keyword=keyword_slug,
            offset=offset,
            limit=per_page,
        )
        if kw is None or not files:
            await query.answer("No files found on this page.", show_alert=True)
            return

        await query.answer(f"📤 Sending {len(files)} files...")
        sent_count = 0
        for file_rec in files:
            try:
                await tg_service.deliver_stored_file(
                    bot=context.bot,
                    recipient_chat_id=user.id,
                    source_channel_id=file_rec.source_channel_id,
                    source_message_id=file_rec.source_message_id,
                    protect_content=settings.protect_content,
                )
                await file_service.record_download(session, user.id, file_rec)
                sent_count += 1
                await asyncio.sleep(0.35)
            except TelegramError as exc:
                logger.warning("Batch copy error on file_id=%s: %s", file_rec.id, exc)

        await context.bot.send_message(
            chat_id=user.id,
            text=f"✅ Delivered <b>{sent_count}/{len(files)}</b> files from <b>{escape(kw.title)}</b> (Page {page}).",
            parse_mode="HTML",
        )


def register_download_handlers(app) -> None:
    app.add_handler(CallbackQueryHandler(handle_single_file_download, pattern=r"^dl:file:\d+$"))
    app.add_handler(CallbackQueryHandler(handle_batch_page_download, pattern=r"^dl:batch:"))
  
