import logging
import signal
from telegram import BotCommand, BotCommandScopeChat, Update
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ContextTypes,
)

from config import get_settings
from database import engine, get_session, init_db
from handlers.admin import register_admin_handlers
from handlers.browse import register_browse_handlers
from handlers.download import register_download_handlers
from handlers.search import register_search_handlers
from handlers.start import register_start_handlers
from handlers.subscription import register_subscription_handlers
from services.access_service import AccessService
from services.file_service import FileService

logger = logging.getLogger("hamsan.bot")


def configure_logging(level_name: str) -> None:
    """Configure structured application logging and silence noisy third-party loggers."""
    numeric_level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        level=numeric_level,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)


async def configure_bot_commands(application: Application) -> None:
    """Register public commands globally and administrative commands per admin chat."""
    public_commands = [
        BotCommand("start", "Open Hamsan Cloud Storage"),
        BotCommand("search", "Search files by title, keyword, or category"),
    ]
    admin_commands = public_commands + [
        BotCommand("admin", "Open administrator control panel"),
        BotCommand("addfile", "Add a single Telegram channel file"),
        BotCommand("bulk", "Import multiple files via TXT document"),
        BotCommand("makelink", "Create or fetch a keyword share link"),
        BotCommand("list", "List registered keywords and collections"),
        BotCommand("delete", "Delete a file or keyword collection"),
        BotCommand("stats", "View storage and download statistics"),
        BotCommand("approve", "Approve or revoke user access"),
        BotCommand("users", "List and manage registered users"),
    ]

    await application.bot.set_my_commands(public_commands)

    for admin_id in get_settings().admin_ids:
        try:
            await application.bot.set_my_commands(
                commands=admin_commands,
                scope=BotCommandScopeChat(chat_id=admin_id),
            )
        except TelegramError as exc:
            logger.debug("Could not scope admin commands for %s: %s", admin_id, exc)


async def verify_telegram_channels(application: Application) -> None:
    """Verify bot access to both the private storage channel and subscription channel on startup."""
    settings = get_settings()

    for label, channel_id in (
        ("Storage Channel", settings.storage_channel_id),
        ("Subscription Channel", settings.subscription_channel_id),
    ):
        try:
            chat = await application.bot.get_chat(chat_id=channel_id)
            logger.info("Verified %s: '%s' (%s)", label, chat.title, chat.id)
        except TelegramError as exc:
            logger.error(
                "Startup check failed for %s (%s): %s. "
                "Ensure the bot is added as an administrator in that channel.",
                label,
                channel_id,
                exc,
            )


async def post_init(application: Application) -> None:
    """Initialize database schema, seed default records, and configure bot commands."""
    logger.info("Running startup initialization...")
    await init_db()

    access_service = AccessService()
    file_service = FileService()
    async with get_session() as session:
        await access_service.seed_root_admins(session)
        await file_service.seed_categories(session)

    await configure_bot_commands(application)
    await verify_telegram_channels(application)

    me = await application.bot.get_me()
    logger.info("Hamsan Cloud Storage Bot online as @%s (ID: %s)", me.username, me.id)


async def post_shutdown(application: Application) -> None:
    """Cleanly dispose async database connection pools on worker shutdown."""
    logger.info("Shutting down Hamsan Cloud Storage Bot and closing database pool...")
    await engine.dispose()
    logger.info("Shutdown complete.")


async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Catch unhandled handler exceptions and notify the user cleanly."""
    logger.exception(
        "Unhandled exception while processing update %s",
        update,
        exc_info=context.error,
    )
    if isinstance(update, Update):
        try:
            if update.callback_query:
                await update.callback_query.answer(
                    "⚠️ An unexpected error occurred. Please try again.",
                    show_alert=True,
                )
            elif update.effective_message:
                await update.effective_message.reply_text(
                    "⚠️ An unexpected error occurred while processing your request. Please try again."
                )
        except TelegramError:
            pass


def build_application() -> Application:
    """Construct and wire the python-telegram-bot Application instance."""
    settings = get_settings()

    application = (
        ApplicationBuilder()
        .token(settings.bot_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .concurrent_updates(True)
        .build()
    )

    # Register domain handlers
    register_start_handlers(application)
    register_subscription_handlers(application)
    register_search_handlers(application)
    register_browse_handlers(application)
    register_download_handlers(application)
    register_admin_handlers(application)

    application.add_error_handler(global_error_handler)
    return application


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)

    application = build_application()
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
        stop_signals=(signal.SIGINT, signal.SIGTERM),
    )


if __name__ == "__main__":
    main()
          
