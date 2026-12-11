from collections import defaultdict, deque
from datetime import datetime, timezone
import time
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from telegram import Bot, User as TgUser
from config import get_settings
from models import (
    Administrator,
    SubscriptionVerification,
    SystemSetting,
    User,
)
from services.telegram_service import TelegramStorageService


class SlidingWindowRateLimiter:
    """In-memory per-user sliding window rate limiter."""

    def __init__(self, max_requests: int, window_seconds: int) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._buckets: dict[int, deque[float]] = defaultdict(deque)

    def check(self, user_id: int) -> tuple[bool, int]:
        now = time.monotonic()
        bucket = self._buckets[user_id]
        cutoff = now - self.window_seconds

        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= self.max_requests:
            retry_after = max(1, int(self.window_seconds - (now - bucket[0])))
            return False, retry_after

        bucket.append(now)
        return True, 0


class AccessService:
    POLICY_SUBSCRIPTION_ONLY = "subscription_only"
    POLICY_SUBSCRIPTION_AND_APPROVAL = "subscription_and_approval"

    def __init__(self) -> None:
        settings = get_settings()
        self.rate_limiter = SlidingWindowRateLimiter(
            max_requests=settings.rate_limit_requests,
            window_seconds=settings.rate_limit_window_seconds,
        )
        self.tg_service = TelegramStorageService(settings.storage_channel_id)

    async def sync_user(self, session: AsyncSession, tg_user: TgUser) -> User:
        result = await session.execute(select(User).where(User.id == tg_user.id))
        user = result.scalar_one_or_none()
        is_root_admin = tg_user.id in get_settings().admin_ids

        if user is None:
            user = User(
                id=tg_user.id,
                username=tg_user.username,
                first_name=tg_user.first_name,
                last_name=tg_user.last_name,
                is_approved=is_root_admin,
                is_banned=False,
            )
            session.add(user)
            await session.flush()
        else:
            user.username = tg_user.username
            user.first_name = tg_user.first_name
            user.last_name = tg_user.last_name
            user.last_active_at = datetime.now(timezone.utc)
            if is_root_admin and not user.is_approved:
                user.is_approved = True

        return user

    async def seed_root_admins(self, session: AsyncSession) -> None:
        for admin_id in get_settings().admin_ids:
            exists = await session.execute(
                select(Administrator).where(Administrator.user_id == admin_id)
            )
            if exists.scalar_one_or_none() is None:
                session.add(Administrator(user_id=admin_id, role="superadmin"))

    async def is_admin(self, session: AsyncSession, user_id: int) -> bool:
        if user_id in get_settings().admin_ids:
            return True
        result = await session.execute(
            select(Administrator.user_id).where(Administrator.user_id == user_id)
        )
        return result.scalar_one_or_none() is not None

    async def get_setting(self, session: AsyncSession, key: str, default: str) -> str:
        result = await session.execute(
            select(SystemSetting.value).where(SystemSetting.key == key)
        )
        val = result.scalar_one_or_none()
        return val if val is not None else default

    async def set_setting(self, session: AsyncSession, key: str, value: str) -> None:
        result = await session.execute(
            select(SystemSetting).where(SystemSetting.key == key)
        )
        setting = result.scalar_one_or_none()
        if setting is None:
            session.add(SystemSetting(key=key, value=value))
        else:
            setting.value = value

    async def get_access_policy(self, session: AsyncSession) -> str:
        return await self.get_setting(
            session,
            "access_policy",
            get_settings().default_access_policy,
        )

    async def set_access_policy(self, session: AsyncSession, policy: str) -> None:
        if policy not in (self.POLICY_SUBSCRIPTION_ONLY, self.POLICY_SUBSCRIPTION_AND_APPROVAL):
            raise ValueError(f"Unsupported access policy: {policy}")
        await self.set_setting(session, "access_policy", policy)

    async def is_force_sub_enabled(self, session: AsyncSession) -> bool:
        val = await self.get_setting(session, "force_sub_enabled", "true")
        return val.lower() in ("1", "true", "yes", "on")

    async def get_subscription_config(self, session: AsyncSession) -> tuple[int, str]:
        settings = get_settings()
        channel_str = await self.get_setting(
            session, "subscription_channel_id", str(settings.subscription_channel_id)
        )
        invite_link = await self.get_setting(
            session, "subscription_invite_link", settings.subscription_invite_link
        )
        return int(channel_str), invite_link

    async def verify_and_record_subscription(
        self,
        session: AsyncSession,
        bot: Bot,
        user_id: int,
    ) -> tuple[bool, str]:
        if await self.is_admin(session, user_id):
            return True, "administrator"

        if not await self.is_force_sub_enabled(session):
            return True, "disabled"

        channel_id, _ = await self.get_subscription_config(session)
        is_subscribed, status = await self.tg_service.check_channel_membership(
            bot=bot,
            channel_id=channel_id,
            user_id=user_id,
        )

        res = await session.execute(
            select(SubscriptionVerification).where(SubscriptionVerification.user_id == user_id)
        )
        record = res.scalar_one_or_none()
        if record is None:
            record = SubscriptionVerification(
                user_id=user_id,
                channel_id=channel_id,
                status=status,
                is_subscribed=is_subscribed,
            )
            session.add(record)
        else:
            record.channel_id = channel_id
            record.status = status
            record.is_subscribed = is_subscribed
            record.verified_at = datetime.now(timezone.utc)

        return is_subscribed, status

    async def can_access_files(
        self,
        session: AsyncSession,
        bot: Bot,
        user: User,
    ) -> tuple[bool, str]:
        """
        Evaluates ban status, approval policy, and live Telegram channel membership.
        Returns (allowed, reason_code).
        """
        if user.is_banned:
            return False, "banned"

        if await self.is_admin(session, user.id):
            return True, "ok"

        policy = await self.get_access_policy(session)
        if policy == self.POLICY_SUBSCRIPTION_AND_APPROVAL and not user.is_approved:
            return False, "approval_required"

        is_sub, _ = await self.verify_and_record_subscription(session, bot, user.id)
        if not is_sub:
            return False, "subscription_required"

        return True, "ok"

    async def set_user_approval(
        self,
        session: AsyncSession,
        target_user_id: int,
        approved: bool,
    ) -> User | None:
        res = await session.execute(select(User).where(User.id == target_user_id))
        user = res.scalar_one_or_none()
        if user is None:
            return None
        user.is_approved = approved
        return user

    async def list_users(
        self,
        session: AsyncSession,
        offset: int = 0,
        limit: int = 15,
    ) -> tuple[list[User], int]:
        total_res = await session.execute(select(func.count(User.id)))
        total = total_res.scalar_one()

        res = await session.execute(
            select(User)
            .order_by(User.last_active_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(res.scalars().all()), total
      
