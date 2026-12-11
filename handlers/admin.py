from functools import wraps
from html import escape
import io
import logging
from telegram import Document, Update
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
from keyboards import (
    admin_keywords_keyboard,
    admin_panel_keyboard,
    admin_users_keyboard,
)
from services.access_service import AccessService
from services.bulk_import import BulkImportService
from services.file_service import DuplicateFileError, FileService, format_file_size
from services.keyword_service import (
    KeywordService,
    KeywordValidationError,
    build_share_link,
)
from services.telegram_service import (
    TelegramLinkError,
    TelegramStorageService,
    extract_metadata_from_message,
)

logger = logging.getLogger(__name__)

(
    ADD_FILE_INPUT,
    BULK_TXT_UPLOAD,
) = range(2)

access_service = AccessService()
file_service = FileService()
keyword_service = KeywordService()
bulk_import_service = BulkImportService()


def admin_only(func):
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        if not update.effective_user:
            return None
        async with get_session() as session:
            await access_service.sync_user(session, update.effective_user)
            if not await access_service.is_admin(session, update.effective_user.id):
                if update.callback_query:
                    await update.callback_query.answer("🚫 Unauthorized: Admin access only.", show_alert=True)
                elif update.effective_message:
                    await update.effective_message.reply_text("🚫 Unauthorized: This command is restricted to administrators.")
                return None
        return await func(update, context, *args, **kwargs)

    return wrapper


async def render_admin_panel_text(session) -> tuple[str, str, bool]:
    stats = await file_service.get_system_stats(session)
    policy = await access_service.get_access_policy(session)
    force_sub = await access_service.is_force_sub_enabled(session)
    sub_channel_id, sub_link = await access_service.get_subscription_config(session)

    policy_human = (
        "Subscription + Manual Approval"
        if policy == AccessService.POLICY_SUBSCRIPTION_AND_APPROVAL
        else "Subscription Only"
    )
    text = (
        "🛠 <b>Hamsan Cloud — Administrator Control Panel</b>\n\n"
        f"• <b>Total Files:</b> {stats['files']}\n"
        f"• <b>Keywords / Collections:</b> {stats['keywords']}\n"
        f"• <b>Total Users:</b> {stats['users']} (Approved: {stats['approved_users']})\n"
        f"• <b>Total Downloads:</b> {stats['downloads']}\n"
        f"• <b>Bulk Imports Run:</b> {stats['imports']}\n\n"
        f"🔐 <b>Access Policy:</b> {policy_human}\n"
        f"📢 <b>Force Sub Channel:</b> <code>{sub_channel_id}</code>\n"
        f"🔗 <b>Invite Link:</b> {escape(sub_link)}\n\n"
        "<b>Commands:</b> /addfile • /bulk • /makelink • /list • /delete • /stats • /approve • /users"
    )
    return text, policy, force_sub


@admin_only
async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    async with get_session() as session:
        text, policy, force_sub = await render_admin_panel_text(session)
    await update.effective_message.reply_text(
        text=text,
        reply_markup=admin_panel_keyboard(policy, force_sub),
        parse_mode="HTML",
    )


@admin_only
async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    async with get_session() as session:
        text, policy, force_sub = await render_admin_panel_text(session)
    await update.effective_message.reply_text(
        text=text,
        reply_markup=admin_panel_keyboard(policy, force_sub),
        parse_mode="HTML",
    )


@admin_only
async def makelink_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message or not update.effective_user:
        return
    if not context.args:
        await update.effective_message.reply_text(
            "Usage: <code>/makelink &lt;keyword&gt; [optional collection title]</code>\n"
            "Example: <code>/makelink onepiece One Piece Complete Series</code>",
            parse_mode="HTML",
        )
        return

    raw_kw = context.args[0]
    title = " ".join(context.args[1:]).strip() or None

    try:
        async with get_session() as session:
            kw, created = await keyword_service.get_or_create_keyword(
                session=session,
                raw_keyword=raw_kw,
                created_by=update.effective_user.id,
                title=title,
            )
            share_url = build_share_link(kw.keyword)
    except KeywordValidationError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")
        return

    status = "Created new keyword" if created else "Existing keyword"
    await update.effective_message.reply_text(
        f"🔗 <b>{status}:</b> <code>{escape(kw.keyword)}</code>\n"
        f"📦 <b>Collection:</b> {escape(kw.title)}\n"
        f"🌐 <b>Shareable Deep Link:</b>\n<code>{escape(share_url)}</code>",
        parse_mode="HTML",
    )


@admin_only
async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    query_filter = " ".join(context.args).strip() if context.args else None
    per_page = get_settings().items_per_page

    async with get_session() as session:
        keywords, total = await keyword_service.list_keywords(
            session=session,
            offset=0,
            limit=per_page,
            query=query_filter,
        )

    if total == 0:
        await update.effective_message.reply_text("No keywords registered yet. Use /addfile or /bulk.")
        return

    lines = [f"🔑 <b>Registered Keywords ({total} total)</b>\n"]
    for kw, count in keywords:
        lines.append(
            f"• <code>{escape(kw.keyword)}</code> — {escape(kw.title)} (<b>{count}</b> files)\n"
            f"  <code>{escape(build_share_link(kw.keyword))}</code>"
        )

    await update.effective_message.reply_text(
        text="\n".join(lines),
        reply_markup=admin_keywords_keyboard(keywords, 1, total, per_page),
        parse_mode="HTML",
    )


@admin_only
async def delete_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text(
            "Usage:\n"
            "• Delete a single file: <code>/delete file &lt;file_id&gt;</code>\n"
            "• Delete an entire keyword collection: <code>/delete keyword &lt;keyword&gt;</code>",
            parse_mode="HTML",
        )
        return

    target_type = context.args[0].lower()
    target_val = context.args[1].strip()

    async with get_session() as session:
        if target_type == "file" and target_val.isdigit():
            deleted = await file_service.delete_file(session, int(target_val))
            msg = (
                f"✅ Deleted file ID <code>{target_val}</code>."
                if deleted
                else f"❌ File ID <code>{target_val}</code> not found."
            )
            await update.effective_message.reply_text(msg, parse_mode="HTML")
            return

        if target_type in ("keyword", "kw"):
            deleted = await keyword_service.delete_keyword(session, target_val)
            msg = (
                f"✅ Deleted keyword <code>{escape(target_val)}</code> and all associated files."
                if deleted
                else f"❌ Keyword <code>{escape(target_val)}</code> not found."
            )
            await update.effective_message.reply_text(msg, parse_mode="HTML")
            return

    await update.effective_message.reply_text(
        "❌ Invalid delete syntax. Use <code>/delete file &lt;id&gt;</code> or <code>/delete keyword &lt;slug&gt;</code>.",
        parse_mode="HTML",
    )


@admin_only
async def approve_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text(
            "Usage: <code>/approve &lt;user_id&gt; [revoke]</code>",
            parse_mode="HTML",
        )
        return

    target_user_id = int(context.args[0])
    approve_flag = not (len(context.args) > 1 and context.args[1].lower() in ("revoke", "false", "no", "0"))

    async with get_session() as session:
        user = await access_service.set_user_approval(session, target_user_id, approve_flag)

    if user is None:
        await update.effective_message.reply_text(
            f"❌ User <code>{target_user_id}</code> has not started the bot yet.",
            parse_mode="HTML",
        )
        return

    state_str = "approved ✅" if approve_flag else "revoked ⛔"
    await update.effective_message.reply_text(
        f"User <b>{escape(user.display_name)}</b> (<code>{user.id}</code>) is now <b>{state_str}</b>.",
        parse_mode="HTML",
    )


@admin_only
async def users_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    per_page = 10
    async with get_session() as session:
        users, total = await access_service.list_users(session, offset=0, limit=per_page)

    if total == 0:
        await update.effective_message.reply_text("No users recorded yet.")
        return

    lines = [f"👥 <b>Registered Users ({total} total)</b>\n"]
    for u in users:
        badge = "✅ Approved" if u.is_approved else "⏳ Unapproved"
        seen = u.last_active_at.strftime("%Y-%m-%d %H:%M")
        lines.append(f"• {escape(u.display_name)} — <code>{u.id}</code> ({badge}, seen {seen})")

    await update.effective_message.reply_text(
        text="\n".join(lines),
        reply_markup=admin_users_keyboard(users, 1, total, per_page),
        parse_mode="HTML",
    )


# --- Add Single File Workflow ---

@admin_only
async def addfile_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    prompt = (
        "➕ <b>Add Single File to Cloud Storage</b>\n\n"
        "Send a line in the format:\n"
        "<code>keyword | Title | Category | telegram_message_link</code>\n\n"
        "<b>Example:</b>\n"
        "<code>onepiece | One Piece Episode 001 | Anime | https://t.me/c/1234567890/42</code>\n\n"
        "Or forward a post directly from the storage channel with caption:\n"
        "<code>keyword | Title | Category</code>\n\n"
        "Send /cancel to abort."
    )
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(prompt, parse_mode="HTML")
    elif update.effective_message:
        if context.args:
            raw_line = " ".join(context.args)
            await process_single_add_line(update, context, raw_line)
            return ConversationHandler.END
        await update.effective_message.reply_text(prompt, parse_mode="HTML")
    return ADD_FILE_INPUT


async def process_single_add_line(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    raw_line: str,
) -> None:
    if not update.effective_message or not update.effective_user:
        return

    parts = [p.strip() for p in raw_line.split("|")]
    if len(parts) != 4:
        await update.effective_message.reply_text(
            "❌ Invalid format. Expected:\n<code>keyword | Title | Category | telegram_message_link</code>",
            parse_mode="HTML",
        )
        return

    raw_kw, title, category_name, link = parts
    settings = get_settings()
    tg_service = TelegramStorageService(settings.storage_channel_id)

    try:
        metadata = await tg_service.resolve_and_inspect_post(
            bot=context.bot,
            link=link,
            probe_chat_id=update.effective_user.id,
            enforce_storage_channel=True,
        )
        async with get_session() as session:
            record = await file_service.add_file_record(
                session=session,
                raw_keyword=raw_kw,
                title=title,
                category_name=category_name,
                metadata=metadata,
                added_by=update.effective_user.id,
            )
            kw_slug = record.keyword.keyword if record.keyword else raw_kw.lower()
            share_link = build_share_link(kw_slug)
    except (KeywordValidationError, TelegramLinkError, DuplicateFileError) as exc:
        await update.effective_message.reply_text(f"❌ {escape(str(exc))}", parse_mode="HTML")
        return

    await update.effective_message.reply_text(
        f"✅ <b>File Added Successfully!</b>\n\n"
        f"• <b>ID:</b> <code>{record.id}</code>\n"
        f"• <b>Title:</b> {escape(record.title)}\n"
        f"• <b>Keyword:</b> <code>{escape(kw_slug)}</code>\n"
        f"• <b>Type / Size:</b> {record.file_type.upper()} • {format_file_size(record.file_size)}\n"
        f"• <b>Share URL:</b>\n<code>{escape(share_link)}</code>",
        parse_mode="HTML",
    )


async def receive_addfile_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user:
        return ConversationHandler.END

    if msg.forward_origin and getattr(msg.forward_origin, "chat", None):
        origin_chat = msg.forward_origin.chat
        origin_msg_id = getattr(msg.forward_origin, "message_id", None)
        settings = get_settings()
        if origin_chat.id != settings.storage_channel_id or not origin_msg_id:
            await msg.reply_text(
                f"❌ Forwarded message must originate from storage channel <code>{settings.storage_channel_id}</code>.",
                parse_mode="HTML",
            )
            return ADD_FILE_INPUT

        caption_parts = [p.strip() for p in (msg.caption or "").split("|")]
        if len(caption_parts) < 2:
            await msg.reply_text(
                "❌ When forwarding a post, include a caption formatted as:\n"
                "<code>keyword | Title | Category</code>",
                parse_mode="HTML",
            )
            return ADD_FILE_INPUT

        raw_kw = caption_parts[0]
        title = caption_parts[1]
        category_name = caption_parts[2] if len(caption_parts) >= 3 else "Other"
        metadata = extract_metadata_from_message(msg, origin_chat.id, origin_msg_id)

        try:
            async with get_session() as session:
                record = await file_service.add_file_record(
                    session=session,
                    raw_keyword=raw_kw,
                    title=title,
                    category_name=category_name,
                    metadata=metadata,
                    added_by=user.id,
                )
                kw_slug = record.keyword.keyword if record.keyword else raw_kw.lower()
                share_link = build_share_link(kw_slug)
        except (KeywordValidationError, DuplicateFileError) as exc:
            await msg.reply_text(f"❌ {escape(str(exc))}", parse_mode="HTML")
            return ADD_FILE_INPUT

        await msg.reply_text(
            f"✅ <b>Forwarded File Indexed!</b>\n"
            f"• <b>Title:</b> {escape(record.title)}\n"
            f"• <b>Share URL:</b> <code>{escape(share_link)}</code>",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    if msg.text:
        await process_single_add_line(update, context, msg.text)
        return ConversationHandler.END

    await msg.reply_text("Please send the formatted text line or forward a channel post (or /cancel).")
    return ADD_FILE_INPUT


# --- Bulk TXT Import Workflow ---

@admin_only
async def bulk_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    prompt = (
        "📦 <b>Bulk File Import (.TXT)</b>\n\n"
        "Upload a UTF-8 <code>.txt</code> file where each line follows:\n"
        "<code>keyword | title | category | telegram_message_link</code>\n\n"
        "<b>Example:</b>\n"
        "<code>onepiece | One Piece Episode 001 | Anime | https://t.me/c/1234567890/101</code>\n"
        "<code>onepiece | One Piece Episode 002 | Anime | https://t.me/c/1234567890/102</code>\n\n"
        "Send the <code>.txt</code> file now, or /cancel to abort."
    )
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(prompt, parse_mode="HTML")
    elif update.effective_message:
        await update.effective_message.reply_text(prompt, parse_mode="HTML")
    return BULK_TXT_UPLOAD


async def receive_bulk_txt_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user or not msg.document:
        return BULK_TXT_UPLOAD

    doc: Document = msg.document
    file_name = doc.file_name or "import.txt"
    if not file_name.lower().endswith(".txt"):
        await msg.reply_text("❌ Please upload a valid <code>.txt</code> file.", parse_mode="HTML")
        return BULK_TXT_UPLOAD

    if doc.file_size and doc.file_size > 2 * 1024 * 1024:
        await msg.reply_text("❌ TXT file exceeds the 2 MB limit.")
        return BULK_TXT_UPLOAD

    status_msg = await msg.reply_text("⏳ Validating links and importing entries. Please wait...")

    tg_file = await context.bot.get_file(doc.file_id)
    buf = io.BytesIO()
    await tg_file.download_to_memory(out=buf)
    try:
        raw_text = buf.getvalue().decode("utf-8-sig")
    except UnicodeDecodeError:
        await status_msg.edit_text("❌ File must be UTF-8 encoded plain text.")
        return ConversationHandler.END

    async with get_session() as session:
        result = await bulk_import_service.process_bulk_content(
            session=session,
            bot=context.bot,
            admin_id=user.id,
            source_file_name=file_name,
            raw_text=raw_text,
        )

    report_lines = [
        "📊 <b>Bulk Import Complete</b>\n",
        f"• <b>Total Lines Processed:</b> {result.total_lines}",
        f"• <b>Successfully Imported:</b> {result.imported_count} ✅",
        f"• <b>Duplicates Skipped:</b> {result.duplicate_count} ⚠️",
        f"• <b>Failed Entries:</b> {result.failed_count} ❌",
    ]

    if result.share_links:
        report_lines.append("\n🔗 <b>Generated Collection Share Links:</b>")
        for kw, url in result.share_links.items():
            report_lines.append(f"• <code>{escape(kw)}</code>:\n  <code>{escape(url)}</code>")

    if result.errors:
        preview = "\n".join(escape(e) for e in result.errors[:10])
        report_lines.append(f"\n⚠️ <b>Diagnostics (first {min(10, len(result.errors))}):</b>\n<code>{preview}</code>")

    await status_msg.edit_text("\n".join(report_lines), parse_mode="HTML")
    return ConversationHandler.END


async def cancel_admin_conv(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_message:
        await update.effective_message.reply_text("Operation cancelled.")
    return ConversationHandler.END


# --- Admin Inline Panel Callbacks ---

@admin_only
async def handle_admin_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    data = query.data
    per_page = get_settings().items_per_page

    async with get_session() as session:
        if data in ("admin:panel", "admin:stats"):
            await query.answer()
            text, policy, force_sub = await render_admin_panel_text(session)
            await query.edit_messag
