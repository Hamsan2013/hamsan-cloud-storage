from functools import wraps
from html import escape
import io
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
from keyboards import admin_keywords_keyboard, admin_panel_keyboard, admin_users_keyboard
from services.access_service import AccessService
from services.bulk_import import BulkImportService
from services.file_service import DuplicateFileError, FileService, format_file_size
from services.keyword_service import KeywordService, KeywordValidationError, build_share_link
from services.telegram_service import (
    TelegramLinkError,
    TelegramStorageService,
    extract_metadata_from_message,
)

ADD_FILE_INPUT, BULK_TXT_UPLOAD = 0, 1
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
                    await update.callback_query.answer("🚫 Admin access only.", show_alert=True)
                elif update.effective_message:
                    await update.effective_message.reply_text("🚫 Unauthorized: Admin access only.")
                return None
        return await func(update, context, *args, **kwargs)

    return wrapper


async def render_admin_panel_text(session) -> tuple[str, str, bool]:
    stats = await file_service.get_system_stats(session)
    policy = await access_service.get_access_policy(session)
    force_sub = await access_service.is_force_sub_enabled(session)
    sub_id, sub_link = await access_service.get_subscription_config(session)
    mode = "Sub + Approval" if policy == AccessService.POLICY_SUBSCRIPTION_AND_APPROVAL else "Sub Only"
    text = (
        "🛠 <b>Hamsan Cloud — Admin Panel</b>\n\n"
        f"• <b>Files:</b> {stats['files']} | <b>Keywords:</b> {stats['keywords']}\n"
        f"• <b>Users:</b> {stats['users']} (Approved: {stats['approved_users']})\n"
        f"• <b>Downloads:</b> {stats['downloads']} | <b>Imports:</b> {stats['imports']}\n"
        f"• <b>Policy:</b> {mode} | <b>Sub Channel:</b> <code>{sub_id}</code>\n"
        f"• <b>Invite:</b> {escape(sub_link)}\n\n"
        "<b>Commands:</b> /addfile /bulk /makelink /list /delete /stats /approve /users"
    )
    return text, policy, force_sub


@admin_only
async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    async with get_session() as session:
        text, policy, force_sub = await render_admin_panel_text(session)
    await update.effective_message.reply_text(text, reply_markup=admin_panel_keyboard(policy, force_sub), parse_mode="HTML")


@admin_only
async def makelink_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message or not update.effective_user or not context.args:
        if update.effective_message:
            await update.effective_message.reply_text("Usage: <code>/makelink keyword [Title]</code>", parse_mode="HTML")
        return
    try:
        async with get_session() as session:
            kw, created = await keyword_service.get_or_create_keyword(
                session, context.args[0], update.effective_user.id, " ".join(context.args[1:]).strip() or None
            )
            url = build_share_link(kw.keyword)
    except KeywordValidationError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")
        return
    tag = "Created" if created else "Existing"
    await update.effective_message.reply_text(
        f"🔗 <b>{tag}:</b> <code>{escape(kw.keyword)}</code>\n<code>{escape(url)}</code>", parse_mode="HTML"
    )


@admin_only
async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    per_page = get_settings().items_per_page
    q = " ".join(context.args).strip() if context.args else None
    async with get_session() as session:
        kws, total = await keyword_service.list_keywords(session, 0, per_page, q)
    if not total:
        await update.effective_message.reply_text("No keywords registered yet.")
        return
    lines = [f"🔑 <b>Keywords ({total})</b>\n"] + [
        f"• <code>{escape(k.keyword)}</code> ({c} files)\n  <code>{escape(build_share_link(k.keyword))}</code>" for k, c in kws
    ]
    await update.effective_message.reply_text(
        "\n".join(lines), reply_markup=admin_keywords_keyboard(kws, 1, total, per_page), parse_mode="HTML"
    )


@admin_only
async def delete_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message or len(context.args) < 2:
        if update.effective_message:
            await update.effective_message.reply_text(
                "Usage: <code>/delete file &lt;id&gt;</code> or <code>/delete keyword &lt;slug&gt;</code>", parse_mode="HTML"
            )
        return
    kind, val = context.args[0].lower(), context.args[1].strip()
    async with get_session() as session:
        if kind == "file" and val.isdigit():
            ok = await file_service.delete_file(session, int(val))
        elif kind in ("keyword", "kw"):
            ok = await keyword_service.delete_keyword(session, val)
        else:
            await update.effective_message.reply_text("❌ Use <code>file</code> or <code>keyword</code>.", parse_mode="HTML")
            return
    await update.effective_message.reply_text("✅ Deleted." if ok else "❌ Record not found.")


@admin_only
async def approve_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message or not context.args or not context.args[0].lstrip("-").isdigit():
        if update.effective_message:
            await update.effective_message.reply_text("Usage: <code>/approve &lt;user_id&gt; [revoke]</code>", parse_mode="HTML")
        return
    uid = int(context.args[0])
    flag = not (len(context.args) > 1 and context.args[1].lower() in ("revoke", "false", "0"))
    async with get_session() as session:
        user = await access_service.set_user_approval(session, uid, flag)
    if not user:
        await update.effective_message.reply_text("❌ User not found in database.")
        return
    await update.effective_message.reply_text(f"✅ User <code>{uid}</code> approved={flag}.", parse_mode="HTML")


@admin_only
async def users_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    async with get_session() as session:
        users, total = await access_service.list_users(session, 0, 10)
    if not total:
        await update.effective_message.reply_text("No users yet.")
        return
    lines = [f"👥 <b>Users ({total})</b>\n"] + [
        f"• {escape(u.display_name)} — <code>{u.id}</code> ({'✅' if u.is_approved else '⏳'})" for u in users
    ]
    await update.effective_message.reply_text(
        "\n".join(lines), reply_markup=admin_users_keyboard(users, 1, total, 10), parse_mode="HTML"
    )


async def _save_line(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_line: str) -> None:
    msg, user = update.effective_message, update.effective_user
    if not msg or not user:
        return
    parts = [p.strip() for p in raw_line.split("|")]
    if len(parts) != 4:
        await msg.reply_text("❌ Format: <code>keyword | Title | Category | telegram_link</code>", parse_mode="HTML")
        return
    kw_raw, title, cat, link = parts
    tg = TelegramStorageService(get_settings().storage_channel_id)
    try:
        meta = await tg.resolve_and_inspect_post(context.bot, link, user.id, enforce_storage_channel=True)
        async with get_session() as session:
            rec = await file_service.add_file_record(session, kw_raw, title, cat, meta, user.id)
            slug = rec.keyword.keyword if rec.keyword else kw_raw.lower()
            share = build_share_link(slug)
    except (KeywordValidationError, TelegramLinkError, DuplicateFileError) as exc:
        await msg.reply_text(f"❌ {escape(str(exc))}", parse_mode="HTML")
        return
    await msg.reply_text(
        f"✅ Added <b>{escape(rec.title)}</b> ({format_file_size(rec.file_size)})\n"
        f"🔗 <code>{escape(share)}</code>",
        parse_mode="HTML",
    )


@admin_only
async def addfile_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    prompt = (
        "➕ Send: <code>keyword | Title | Category | telegram_link</code>\n"
        "Or forward a storage channel post with caption <code>keyword | Title | Category</code> (/cancel to stop)."
    )
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(prompt, parse_mode="HTML")
    elif update.effective_message:
        if context.args:
            await _save_line(update, context, " ".join(context.args))
            return ConversationHandler.END
        await update.effective_message.reply_text(prompt, parse_mode="HTML")
    return ADD_FILE_INPUT


async def receive_addfile(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg, user = update.effective_message, update.effective_user
    if not msg or not user:
        return ConversationHandler.END
    if msg.forward_origin and getattr(msg.forward_origin, "chat", None):
        chat = msg.forward_origin.chat
        mid = getattr(msg.forward_origin, "message_id", None)
        if chat.id != get_settings().storage_channel_id or not mid:
            await msg.reply_text("❌ Must be forwarded from the configured storage channel.")
            return ADD_FILE_INPUT
        parts = [p.strip() for p in (msg.caption or "").split("|")]
        if len(parts) < 2:
            await msg.reply_text("❌ Caption format: <code>keyword | Title | Category</code>", parse_mode="HTML")
            return ADD_FILE_INPUT
        meta = extract_metadata_from_message(msg, chat.id, mid)
        try:
            async with get_session() as session:
                rec = await file_service.add_file_record(
                    session, parts[0], parts[1], parts[2] if len(parts) > 2 else "Other", meta, user.id
                )
                slug = rec.keyword.keyword if rec.keyword else parts[0].lower()
                share = build_share_link(slug)
        except (KeywordValidationError, DuplicateFileError) as exc:
            await msg.reply_text(f"❌ {escape(str(exc))}", parse_mode="HTML")
            return ADD_FILE_INPUT
        await msg.reply_text(f"✅ Indexed <b>{escape(rec.title)}</b>\n🔗 <code>{escape(share)}</code>", parse_mode="HTML")
        return ConversationHandler.END
    if msg.text:
        await _save_line(update, context, msg.text)
        return ConversationHandler.END
    return ADD_FILE_INPUT


@admin_only
async def bulk_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    prompt = "📦 Upload a UTF-8 <code>.txt</code> file with lines:\n<code>keyword | title | category | link</code>\n(/cancel to abort)"
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(prompt, parse_mode="HTML")
    elif update.effective_message:
        await update.effective_message.reply_text(prompt, parse_mode="HTML")
    return BULK_TXT_UPLOAD


async def receive_bulk_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg, user = update.effective_message, update.effective_user
    if not msg or not user or not msg.document:
        return BULK_TXT_UPLOAD
    fname = msg.document.file_name or "import.txt"
    if not fname.lower().endswith(".txt"):
        await msg.reply_text("❌ Upload a <code>.txt</code> file.", parse_mode="HTML")
        return BULK_TXT_UPLOAD
    status = await msg.reply_text("⏳ Importing entries...")
    tg_file = await context.bot.get_file(msg.document.file_id)
    buf = io.BytesIO()
    await tg_file.download_to_memory(out=buf)
    try:
        raw = buf.getvalue().decode("utf-8-sig")
    except UnicodeDecodeError:
        await status.edit_text("❌ File must be UTF-8 text.")
        return ConversationHandler.END
    async with get_session() as session:
        res = await bulk_import_service.process_bulk_content(session, context.bot, user.id, fname, raw)
    lines = [
        f"📊 <b>Import Summary</b>\n✅ Imported: {res.imported_count} | ⚠️ Dup: {res.duplicate_count} | ❌ Failed: {res.failed_count}"
    ]
    if res.share_links:
        lines.append("\n🔗 <b>Share Links:</b>")
        lines.extend(f"• <code>{escape(k)}</code>: <code>{escape(u)}</code>" for k, u in res.share_links.items())
    if res.errors:
        lines.append("\n⚠️ <b>Errors:</b>\n<code>" + "\n".join(escape(e) for e in res.errors[:8]) + "</code>")
    await status.edit_text("\n".join(lines), parse_mode="HTML")
    return ConversationHandler.END


async def cancel_conv(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_message:
        await update.effective_message.reply_text("Cancelled.")
    return ConversationHandler.END


@admin_only
async def handle_admin_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q or not q.data:
        return
    data, per_page = q.data, get_settings().items_per_page
    async with get_session() as session:
        if data in ("admin:panel", "admin:stats"):
            await q.answer()
            t, p, f = await render_admin_panel_text(session)
            await q.edit_message_text(t, reply_markup=admin_panel_keyboard(p, f), parse_mode="HTML")
        elif data == "admin:toggle_policy":
            cur = await access_service.get_access_policy(session)
            nxt = (
                AccessService.POLICY_SUBSCRIPTION_ONLY
                if cur == AccessService.POLICY_SUBSCRIPTION_AND_APPROVAL
                else AccessService.POLICY_SUBSCRIPTION_AND_APPROVAL
            )
            await access_service.set_access_policy(session, nxt)
            await q.answer(f"Policy: {nxt}")
            t, p, f = await render_admin_panel_text(session)
            await q.edit_message_text(t, reply_markup=admin_panel_keyboard(p, f), parse_mode="HTML")
        elif data == "admin:toggle_forcesub":
            cur = await access_service.is_force_sub_enabled(session)
            await access_service.set_setting(session, "force_sub_enabled", "false" if cur else "true")
            await q.answer(f"Force Sub: {not cur}")
            t, p, f = await render_admin_panel_text(session)
            await q.edit_message_text(t, reply_markup=admin_panel_keyboard(p, f), parse_mode="HTML")
        elif data.startswith("admin:keywords:"):
            page = max(1, int(data.split(":")[-1]))
            kws, total = await keyword_service.list_keywords(session, (page - 1) * per_page, per_page)
            await q.answer()
            await q.edit_message_text(
                f"🔑 <b>Keywords ({total})</b>", reply_markup=admin_keywords_keyboard(kws, page, total, per_page), parse_mode="HTML"
            )
        elif data.startswith("admin:kw_detail:"):
            slug = data.split(":", 2)[2]
            kw, _, total = await file_service.get_files_by_keyword(session, slug, 0, 1)
            if not kw:
                await q.answer("Not found.", show_alert=True)
                return
            await q.answer()
            await q.edit_message_text(
                f"🔑 <code>{escape(kw.keyword)}</code> ({total} files)\n<code>{escape(build_share_link(kw.keyword))}</code>",
                reply_markup=admin_keywords_keyboard([(kw, total)], 1, 1, per_page),
                parse_mode="HTML",
            )
        elif data.startswith("admin:del_kw:"):
            slug = data.split(":", 2)[2]
            await keyword_service.delete_keyword(session, slug)
            await q.answer("Deleted.")
            kws, total = await keyword_service.list_keywords(session, 0, per_page)
            await q.edit_message_text(
                f"🔑 <b>Keywords ({total})</b>", reply_markup=admin_keywords_keyboard(kws, 1, total, per_page), parse_mode="HTML"
            )
        elif data.startswith("admin:users:"):
            page = max(1, int(data.split(":")[-1]))
            users, total = await access_service.list_users(session, (page - 1) * 10, 10)
            await q.answer()
            await q.edit_message_text(
                f"👥 <b>Users ({total})</b>", reply_markup=admin_users_keyboard(users, page, total, 10), parse_mode="HTML"
            )
        elif data.startswith("admin:toggle_user:"):
            _, _, uid_s, page_s = data.split(":")
            uid, page = int(uid_s), max(1, int(page_s))
            users, _ = await access_service.list_users(session, (page - 1) * 10, 10)
            target = next((u for u in users if u.id == uid), None)
            if target:
                await access_service.set_user_approval(session, uid, not target.is_approved)
            users, total = await access_service.list_users(session, (page - 1) * 10, 10)
            await q.answer("Updated.")
            await q.edit_message_text(
                f"👥 <b>Users ({total})</b>", reply_markup=admin_users_keyboard(users, page, total, 10), parse_mode="HTML"
            )
        elif data == "admin:delete_help":
            await q.answer()
            t, p, f = await render_admin_panel_text(session)
            await q.edit_message_text(
                "🗑 Use <code>/delete file &lt;id&gt;</code> or <code>/delete keyword &lt;slug&gt;</code>",
                reply_markup=admin_panel_keyboard(p, f),
                parse_mode="HTML",
            )


def register_admin_handlers(app) -> None:
    app.add_handler(CommandHandler(["admin", "stats"], admin_command))
    app.add_handler(CommandHandler("makelink", makelink_command))
    app.add_handler(CommandHandler("list", list_command))
    app.add_handler(CommandHandler("delete", delete_command))
    app.add_handler(CommandHandler("approve", approve_command))
    app.add_handler(CommandHandler("users", users_command))
    app.add_handler(
        ConversationHandler(
            entry_points=[CommandHandler("addfile", addfile_entry), CallbackQueryHandler(addfile_entry, pattern=r"^admin:addfile$")],
            states={ADD_FILE_INPUT: [MessageHandler((filters.TEXT | filters.FORWARDED) & ~filters.COMMAND, receive_addfile)]},
            fallbacks=[CommandHandler("cancel", cancel_conv)],
            per_message=False,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[CommandHandler("bulk", bulk_entry), CallbackQueryHandler(bulk_entry, pattern=r"^admin:bulk$")],
            states={BULK_TXT_UPLOAD: [MessageHandler(filters.Document.ALL, receive_bulk_txt)]},
            fallbacks=[CommandHandler("cancel", cancel_conv)],
            per_message=False,
        )
    )
    app.add_handler(CallbackQueryHandler(handle_admin_callbacks, pattern=r"^admin:"))
        
