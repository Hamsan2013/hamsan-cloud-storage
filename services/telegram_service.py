from dataclasses import dataclass
import logging
import re
from telegram import Bot, Message
from telegram.constants import ChatMemberStatus
from telegram.error import BadRequest, Forbidden, TelegramError

logger = logging.getLogger(__name__)

# Matches:
#   https://t.me/c/1234567890/123
#   https://t.me/channel_username/123
#   http://telegram.me/channel_username/123?single
PRIVATE_LINK_RE = re.compile(
    r"^https?://(?:t\.me|telegram\.me)/c/(\d+)/(\d+)(?:\?.*)?$",
    re.IGNORECASE,
)
PUBLIC_LINK_RE = re.compile(
    r"^https?://(?:t\.me|telegram\.me)/([a-zA-Z][a-zA-Z0-9_]{3,31})/(\d+)(?:\?.*)?$",
    re.IGNORECASE,
)


@dataclass(slots=True)
class ParsedTelegramLink:
    channel_ref: int | str
    message_id: int
    is_private_numeric: bool


@dataclass(slots=True)
class ExtractedMediaMetadata:
    channel_id: int
    message_id: int
    file_name: str | None
    file_type: str
    file_size: int | None
    mime_type: str | None
    file_unique_id: str | None


class TelegramLinkError(ValueError):
    """Raised when a Telegram message link is malformed or inaccessible."""


def parse_telegram_message_link(link: str) -> ParsedTelegramLink:
    cleaned = link.strip()
    private_match = PRIVATE_LINK_RE.match(cleaned)
    if private_match:
        raw_channel_id = int(private_match.group(1))
        message_id = int(private_match.group(2))
        if message_id <= 0:
            raise TelegramLinkError("Message ID must be a positive integer.")
        # Telegram internal supergroup/channel IDs are prefixed with -100
        channel_id = int(f"-100{raw_channel_id}")
        return ParsedTelegramLink(
            channel_ref=channel_id,
            message_id=message_id,
            is_private_numeric=True,
        )

    public_match = PUBLIC_LINK_RE.match(cleaned)
    if public_match:
        username = public_match.group(1)
        message_id = int(public_match.group(2))
        if username.lower() in {"c", "s", "joinchat", "addstickers", "proxy"}:
            raise TelegramLinkError("Invalid channel username in Telegram link.")
        if message_id <= 0:
            raise TelegramLinkError("Message ID must be a positive integer.")
        return ParsedTelegramLink(
            channel_ref=f"@{username}",
            message_id=message_id,
            is_private_numeric=False,
        )

    raise TelegramLinkError(
        "Malformed Telegram link. Expected https://t.me/channel/123 or https://t.me/c/1234567890/123"
    )


def extract_metadata_from_message(
    msg: Message,
    channel_id: int,
    message_id: int,
) -> ExtractedMediaMetadata:
    if msg.document:
        doc = msg.document
        return ExtractedMediaMetadata(
            channel_id=channel_id,
            message_id=message_id,
            file_name=doc.file_name,
            file_type="document",
            file_size=doc.file_size,
            mime_type=doc.mime_type,
            file_unique_id=doc.file_unique_id,
        )
    if msg.video:
        vid = msg.video
        return ExtractedMediaMetadata(
            channel_id=channel_id,
            message_id=message_id,
            file_name=vid.file_name or f"video_{message_id}.mp4",
            file_type="video",
            file_size=vid.file_size,
            mime_type=vid.mime_type or "video/mp4",
            file_unique_id=vid.file_unique_id,
        )
    if msg.audio:
        aud = msg.audio
        return ExtractedMediaMetadata(
            channel_id=channel_id,
            message_id=message_id,
            file_name=aud.file_name or aud.title or f"audio_{message_id}.mp3",
            file_type="audio",
            file_size=aud.file_size,
            mime_type=aud.mime_type or "audio/mpeg",
            file_unique_id=aud.file_unique_id,
        )
    if msg.animation:
        anim = msg.animation
        return ExtractedMediaMetadata(
            channel_id=channel_id,
            message_id=message_id,
            file_name=anim.file_name or f"animation_{message_id}.mp4",
            file_type="animation",
            file_size=anim.file_size,
            mime_type=anim.mime_type or "video/mp4",
            file_unique_id=anim.file_unique_id,
        )
    if msg.photo:
        largest = msg.photo[-1]
        return ExtractedMediaMetadata(
            channel_id=channel_id,
            message_id=message_id,
            file_name=f"photo_{message_id}.jpg",
            file_type="image",
            file_size=largest.file_size,
            mime_type="image/jpeg",
            file_unique_id=largest.file_unique_id,
        )
    if msg.voice:
        voice = msg.voice
        return ExtractedMediaMetadata(
            channel_id=channel_id,
            message_id=message_id,
            file_name=f"voice_{message_id}.ogg",
            file_type="voice",
            file_size=voice.file_size,
            mime_type=voice.mime_type or "audio/ogg",
            file_unique_id=voice.file_unique_id,
        )

    # Text/caption-only post inside the storage channel
    return ExtractedMediaMetadata(
        channel_id=channel_id,
        message_id=message_id,
        file_name=None,
        file_type="post",
        file_size=None,
        mime_type="text/plain",
        file_unique_id=None,
    )


class TelegramStorageService:
    """Interfaces with Telegram Bot API without downloading binary payloads to disk."""

    def __init__(self, expected_storage_channel_id: int) -> None:
        self.expected_storage_channel_id = expected_storage_channel_id

    async def resolve_and_inspect_post(
        self,
        bot: Bot,
        link: str,
        probe_chat_id: int,
        enforce_storage_channel: bool = True,
    ) -> ExtractedMediaMetadata:
        """
        Validates a channel message link and extracts native Telegram file metadata.
        Uses a lightweight forward + immediate delete to verify the post exists and
        inspect file size/type/name without downloading file content.
        """
        parsed = parse_telegram_message_link(link)

        try:
            chat = await bot.get_chat(chat_id=parsed.channel_ref)
        except (BadRequest, Forbidden) as exc:
            raise TelegramLinkError(
                f"Cannot access channel '{parsed.channel_ref}'. Ensure the bot is an admin in the channel."
            ) from exc

        if enforce_storage_channel and chat.id != self.expected_storage_channel_id:
            raise TelegramLinkError(
                f"Channel mismatch: link points to {chat.id}, expected storage channel {self.expected_storage_channel_id}."
            )

        try:
            probed_msg = await bot.forward_message(
                chat_id=probe_chat_id,
                from_chat_id=chat.id,
                message_id=parsed.message_id,
                disable_notification=True,
            )
        except BadRequest as exc:
            raise TelegramLinkError(
                f"Message #{parsed.message_id} not found or inaccessible in channel {chat.id}."
            ) from exc
        except Forbidden as exc:
            raise TelegramLinkError(
                "Bot lacks permission to read/forward messages from the storage channel."
            ) from exc

        try:
            metadata = extract_metadata_from_message(
                msg=probed_msg,
                channel_id=chat.id,
                message_id=parsed.message_id,
            )
        finally:
            try:
                await bot.delete_message(chat_id=probe_chat_id, message_id=probed_msg.message_id)
            except TelegramError:
                logger.debug("Could not delete temporary probe message %s", probed_msg.message_id)

        return metadata

    async def deliver_stored_file(
        self,
        bot: Bot,
        recipient_chat_id: int,
        source_channel_id: int,
        source_message_id: int,
        caption: str | None = None,
        protect_content: bool = True,
    ) -> int:
        """Copies a stored channel post directly to the user without exposing the source channel."""
        kwargs: dict = {
            "chat_id": recipient_chat_id,
            "from_chat_id": source_channel_id,
            "message_id": source_message_id,
            "protect_content": protect_content,
        }
        if caption:
            kwargs["caption"] = caption
            kwargs["parse_mode"] = "HTML"

        copied = await bot.copy_message(**kwargs)
        return copied.message_id

    async def check_channel_membership(
        self,
        bot: Bot,
        channel_id: int,
        user_id: int,
    ) -> tuple[bool, str]:
        """Queries Telegram getChatMember directly to verify live subscription status."""
        try:
            member = await bot.get_chat_member(chat_id=channel_id, user_id=user_id)
        except BadRequest as exc:
            logger.warning("getChatMember BadRequest for user=%s channel=%s: %s", user_id, channel_id, exc)
            return False, "not_found"
        except Forbidden as exc:
            logger.error("Bot lacks admin rights in subscription channel %s: %s", channel_id, exc)
            return False, "bot_forbidden"

        status_str = str(member.status)
        if member.status in (
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.OWNER,
        ):
            return True, status_str

        if member.status == ChatMemberStatus.RESTRICTED and getattr(member, "is_member", False):
            return True, status_str

        return False, status_str
      
