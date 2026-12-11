import pytest
from services.telegram_service import TelegramLinkError, parse_telegram_message_link


def test_parse_private_channel_link():
    parsed = parse_telegram_message_link("https://t.me/c/1234567890/42")
    assert parsed.channel_ref == -1001234567890
    assert parsed.message_id == 42
    assert parsed.is_private_numeric is True


def test_parse_public_channel_link_with_query():
    parsed = parse_telegram_message_link("https://t.me/hamsan_archive/108?single")
    assert parsed.channel_ref == "@hamsan_archive"
    assert parsed.message_id == 108
    assert parsed.is_private_numeric is False


@pytest.mark.parametrize(
    "bad_link",
    [
        "not-a-url",
        "https://t.me/c/123456/0",
        "https://t.me/joinchat/abcdef",
        "https://example.com/c/123456/10",
    ],
)
def test_parse_malformed_links(bad_link: str):
    with pytest.raises(TelegramLinkError):
        parse_telegram_message_link(bad_link)
      
