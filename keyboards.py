import math
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from models import Category, FileRecord, Keyword, User
from services.file_service import format_file_size


def main_menu_keyboard(is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("🔍 Search Files", callback_data="menu:search"),
            InlineKeyboardButton("📂 Browse Categories", callback_data="menu:categories"),
        ],
        [
            InlineKeyboardButton("📥 My Downloads", callback_data="menu:downloads"),
            InlineKeyboardButton("❓ Help", callback_data="menu:help"),
        ],
    ]
    if is_admin:
        rows.append([InlineKeyboardButton("🛠 Admin Control Panel", callback_data="admin:panel")])
    return InlineKeyboardMarkup(rows)


def subscription_required_keyboard(
    invite_link: str,
    verify_callback: str,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📢 Join Channel", url=invite_link)],
            [InlineKeyboardButton("✅ I've Subscribed", callback_data=verify_callback)],
        ]
    )


def collection_files_keyboard(
    keyword: str,
    files: list[FileRecord],
    page: int,
    total_items: int,
    per_page: int,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(total_items / per_page))
    rows: list[list[InlineKeyboardButton]] = []

    for idx, f in enumerate(files, start=(page - 1) * per_page + 1):
        size_tag = f" • {format_file_size(f.file_size)}" if f.file_size else ""
        label = f"📄 {idx}. {f.title[:34]}{size_tag}"
        rows.append([InlineKeyboardButton(label, callback_data=f"dl:file:{f.id}")])

    if files:
        rows.append(
            [
                InlineKeyboardButton(
                    f"📦 Send All ({len(files)} files on this page)",
                    callback_data=f"dl:batch:{keyword}:{page}",
                )
            ]
        )

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton("⬅️ Prev", callback_data=f"kw:page:{keyword}:{page - 1}")
            )
        nav_row.append(
            InlineKeyboardButton(f"Page {page}/{total_pages}", callback_data="noop")
        )
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton("Next ➡️", callback_data=f"kw:page:{keyword}:{page + 1}")
            )
        rows.append(nav_row)

    rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def paginated_files_keyboard(
    files: list[FileRecord],
    page: int,
    total_items: int,
    per_page: int,
    page_prefix: str,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(total_items / per_page))
    rows: list[list[InlineKeyboardButton]] = []

    for f in files:
        size_tag = f" • {format_file_size(f.file_size)}" if f.file_size else ""
        label = f"⬇️ {f.title[:36]}{size_tag}"
        rows.append([InlineKeyboardButton(label, callback_data=f"dl:file:{f.id}")])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton("⬅️ Prev", callback_data=f"{page_prefix}:{page - 1}")
            )
        nav_row.append(
            InlineKeyboardButton(f"Page {page}/{total_pages}", callback_data="noop")
        )
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton("Next ➡️", callback_data=f"{page_prefix}:{page + 1}")
            )
        rows.append(nav_row)

    rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def categories_keyboard(categories_with_counts: list[tuple[Category, int]]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    current_row: list[InlineKeyboardButton] = []

    for category, count in categories_with_counts:
        btn = InlineKeyboardButton(
            f"📁 {category.name} ({count})",
            callback_data=f"cat:view:{category.id}:1",
        )
        current_row.append(btn)
        if len(current_row) == 2:
            rows.append(current_row)
            current_row = []

    if current_row:
        rows.append(current_row)

    rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def admin_panel_keyboard(access_policy: str, force_sub_enabled: bool) -> InlineKeyboardMarkup:
    policy_label = (
        "🔐 Policy: Sub + Approval"
        if access_policy == "subscription_and_approval"
        else "🔓 Policy: Sub Only"
    )
    sub_label = "📢 Force Sub: ON" if force_sub_enabled else "🔇 Force Sub: OFF"

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("➕ Add File", callback_data="admin:addfile"),
                InlineKeyboardButton("📦 Bulk TXT Import", callback_data="admin:bulk"),
            ],
            [
                InlineKeyboardButton("🔗 Keywords & Links", callback_data="admin:keywords:1"),
                InlineKeyboardButton("📊 Statistics", callback_data="admin:stats"),
            ],
            [
                InlineKeyboardButton("👥 Manage Users", callback_data="admin:users:1"),
                InlineKeyboardButton("🗑 Delete File/Keyword", callback_data="admin:delete_help"),
            ],
            [
                InlineKeyboardButton(policy_label, callback_data="admin:toggle_policy"),
                InlineKeyboardButton(sub_label, callback_data="admin:toggle_forcesub"),
            ],
            [InlineKeyboardButton("🏠 User Main Menu", callback_data="menu:home")],
        ]
    )


def admin_keywords_keyboard(
    keywords: list[tuple[Keyword, int]],
    page: int,
    total_items: int,
    per_page: int,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(total_items / per_page))
    rows: list[list[InlineKeyboardButton]] = []

    for kw, count in keywords:
        rows.append(
            [
                InlineKeyboardButton(
                    f"🔑 {kw.keyword} ({count} files)",
                    callback_data=f"admin:kw_detail:{kw.keyword}",
                ),
                InlineKeyboardButton("🗑", callback_data=f"admin:del_kw:{kw.keyword}"),
            ]
        )

    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 1:
            nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"admin:keywords:{page - 1}"))
        nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))
        if page < total_pages:
            nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"admin:keywords:{page + 1}"))
        rows.append(nav)

    rows.append([InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="admin:panel")])
    return InlineKeyboardMarkup(rows)


def admin_users_keyboard(
    users: list[User],
    page: int,
    total_items: int,
    per_page: int,
) -> InlineKeyboardMarkup:
    total_pages = max(1, math.ceil(total_items / per_page))
    rows: list[list[InlineKeyboardButton]] = []

    for u in users:
        badge = "✅" if u.is_approved else "⏳"
        action_label = "Revoke" if u.is_approved else "Approve"
        rows.append(
            [
                InlineKeyboardButton(
                    f"{badge} {u.display_name[:24]} ({u.id})",
                    callback_data="noop",
                ),
                InlineKeyboardButton(
                    action_label,
                    callback_data=f"admin:toggle_user:{u.id}:{page}",
                ),
            ]
        )

    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 1:
            nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"admin:users:{page - 1}"))
        nav.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))
        if page < total_pages:
            nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"admin:users:{page + 1}"))
        rows.append(nav)

    rows.append([InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="admin:panel")])
    return InlineKeyboardMarkup(rows)
                       
