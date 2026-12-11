# Hamsan Cloud Storage Bot

A production-ready Telegram Cloud Storage and Keyword Deep-Link File Distribution Platform powered by Python 3.12+, `python-telegram-bot`, SQLAlchemy (async), and PostgreSQL/SQLite.

## Core Capabilities

- **Zero-Disk File Delivery:** Indexes message IDs from a private Telegram storage channel and delivers files directly via Telegram `copyMessage` without downloading binary payloads onto the worker host.
- **Keyword Deep-Link Collections:** Groups individual files or multi-hundred-episode collections under unique slugs (`https://t.me/<BOT_USERNAME>?start=<keyword>`) with paginated inline keyboards and batch delivery.
- **Verified Force-Subscription:** Verifies live channel membership via Telegram `getChatMember` before granting file access.
- **Bulk `.TXT` Ingestion:** Imports and validates `keyword | title | category | telegram_message_link` files with duplicate detection and automatic deep-link generation.
- **Configurable Access Policies:** Switch live between `subscription_only` and `subscription_and_approval` from `/admin`.

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `BOT_TOKEN` | Yes | Bot token from `@BotFather` |
| `BOT_USERNAME` | Yes | Bot username without `@` |
| `ADMIN_IDS` | Yes | Comma-separated Telegram numeric user IDs for administrators |
| `STORAGE_CHANNEL_ID` | Yes | Private Telegram storage channel ID (e.g. `-1001234567890`) |
| `SUBSCRIPTION_CHANNEL_ID` | Yes | Force-subscription channel ID (e.g. `-1001987654321`) |
| `SUBSCRIPTION_INVITE_LINK` | Yes | Public or private invite URL for the subscription channel |
| `DATABASE_URL` | Yes | `sqlite+aiosqlite:///./hamsan_cloud.db` locally or Render PostgreSQL connection string |
| `DEFAULT_ACCESS_POLICY` | No | `subscription_only` (default) or `subscription_and_approval` |
| `ITEMS_PER_PAGE` | No | Pagination page size (default `10`) |
| `PROTECT_CONTENT` | No | `true` to prevent forwarding/saving delivered messages (default `true`) |

## Local Development Setup

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env with your Telegram credentials
alembic upgrade head
pytest
python bot.py
```

## Telegram Channel Prerequisites

1. Add your bot as an **Administrator** in both `STORAGE_CHANNEL_ID` and `SUBSCRIPTION_CHANNEL_ID`.
2. Ensure the bot has permission to read messages in the storage channel and view members (`getChatMember`) in the subscription channel.

## Render Deployment (Background Worker + PostgreSQL)

1. Push this repository to GitHub/GitLab.
2. In Render, select **New + -> Blueprint** and point to `render.yaml` (which provisions both the managed PostgreSQL database `hamsan-cloud-db` and the `hamsan-cloud-storage-bot` Background Worker).
3. Populate the secret environment variables (`BOT_TOKEN`, `BOT_USERNAME`, `ADMIN_IDS`, `STORAGE_CHANNEL_ID`, `SUBSCRIPTION_CHANNEL_ID`, `SUBSCRIPTION_INVITE_LINK`) in the Render dashboard.
4. Render automatically runs `alembic upgrade head && python bot.py` on startup.
5. 
