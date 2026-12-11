from unittest.mock import AsyncMock, MagicMock
import pytest
from telegram.constants import ChatMemberStatus
from services.access_service import AccessService
from services.file_service import DuplicateFileError, FileService
from services.telegram_service import ExtractedMediaMetadata


@pytest.mark.asyncio
async def test_file_storage_search_and_duplicate_guard(db_session):
    file_svc = FileService()
    meta = ExtractedMediaMetadata(
        channel_id=-1001234567890,
        message_id=501,
        file_name="Ubuntu-24.04.iso",
        file_type="document",
        file_size=4_800_000_000,
        mime_type="application/octet-stream",
        file_unique_id="uniq_ubuntu",
    )

    rec = await file_svc.add_file_record(
        session=db_session,
        raw_keyword="ubuntu24",
        title="Ubuntu 24.04 LTS Desktop ISO",
        category_name="Software",
        metadata=meta,
        added_by=1001,
    )
    assert rec.id is not None

    with pytest.raises(DuplicateFileError):
        await file_svc.add_file_record(
            session=db_session,
            raw_keyword="ubuntu24",
            title="Ubuntu Duplicate",
            category_name="Software",
            metadata=meta,
            added_by=1001,
        )

    matches, total = await file_svc.search_files(db_session, "ubuntu")
    assert total == 1
    assert matches[0].title == "Ubuntu 24.04 LTS Desktop ISO"


@pytest.mark.asyncio
async def test_subscription_and_approval_policy(db_session):
    access_svc = AccessService()

    tg_user = MagicMock()
    tg_user.id = 55555
    tg_user.username = "regular_user"
    tg_user.first_name = "Regular"
    tg_user.last_name = "User"

    user = await access_svc.sync_user(db_session, tg_user)

    bot = MagicMock()
    member_left = MagicMock()
    member_left.status = ChatMemberStatus.LEFT
    bot.get_chat_member = AsyncMock(return_value=member_left)

    allowed, reason = await access_svc.can_access_files(db_session, bot, user)
    assert allowed is False
    assert reason == "subscription_required"

    member_joined = MagicMock()
    member_joined.status = ChatMemberStatus.MEMBER
    bot.get_chat_member = AsyncMock(return_value=member_joined)

    allowed, reason = await access_svc.can_access_files(db_session, bot, user)
    assert allowed is True
    assert reason == "ok"

    await access_svc.set_access_policy(db_session, AccessService.POLICY_SUBSCRIPTION_AND_APPROVAL)
    allowed, reason = await access_svc.can_access_files(db_session, bot, user)
    assert allowed is False
    assert reason == "approval_required"

    await access_svc.set_user_approval(db_session, user.id, True)
    allowed, reason = await access_svc.can_access_files(db_session, bot, user)
    assert allowed is True
  
