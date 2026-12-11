from unittest.mock import AsyncMock, MagicMock
import pytest
from services.bulk_import import BulkImportService, parse_bulk_text
from services.telegram_service import ExtractedMediaMetadata


def test_parse_bulk_text_valid_and_invalid():
    raw = """
    # Comment line
    onepiece | One Piece Episode 001 | Anime | https://t.me/c/1234567890/1
    onepiece | One Piece Episode 002 | Anime | https://t.me/c/1234567890/2
    bad line without pipes
    INVALID KEYWORD!! | Title | Movies | https://t.me/c/1234567890/3
    """
    valid, errors = parse_bulk_text(raw)
    assert len(valid) == 2
    assert valid[0].keyword == "onepiece"
    assert valid[1].title == "One Piece Episode 002"
    assert len(errors) == 2


@pytest.mark.asyncio
async def test_bulk_import_service_deduplicates_and_generates_link(db_session):
    service = BulkImportService()
    service.tg_service.resolve_and_inspect_post = AsyncMock(
        side_effect=[
            ExtractedMediaMetadata(-1001234567890, 10, "ep1.mkv", "video", 524288000, "video/x-matroska", "uid1"),
            ExtractedMediaMetadata(-1001234567890, 10, "ep1.mkv", "video", 524288000, "video/x-matroska", "uid1"),
            ExtractedMediaMetadata(-1001234567890, 11, "ep2.mkv", "video", 530000000, "video/x-matroska", "uid2"),
        ]
    )

    raw_txt = "\n".join(
        [
            "onepiece | One Piece Episode 001 | Anime | https://t.me/c/1234567890/10",
            "onepiece | One Piece Episode 001 Dup | Anime | https://t.me/c/1234567890/10",
            "onepiece | One Piece Episode 002 | Anime | https://t.me/c/1234567890/11",
        ]
    )

    result = await service.process_bulk_content(
        session=db_session,
        bot=MagicMock(),
        admin_id=1001,
        source_file_name="onepiece_batch.txt",
        raw_text=raw_txt,
    )

    assert result.imported_count == 2
    assert result.duplicate_count == 1
    assert result.failed_count == 0
    assert result.share_links == {"onepiece": "https://t.me/HamsanCloudTestBot?start=onepiece"}
  
