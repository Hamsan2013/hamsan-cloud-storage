import asyncio
from dataclasses import dataclass, field
from sqlalchemy.ext.asyncio import AsyncSession
from telegram import Bot
from config import get_settings
from models import ImportHistory
from services.file_service import DuplicateFileError, FileService
from services.keyword_service import KeywordValidationError, build_share_link, normalize_keyword
from services.telegram_service import TelegramLinkError, TelegramStorageService


@dataclass(slots=True)
class ParsedBulkLine:
    line_number: int
    keyword: str
    title: str
    category: str
    link: str


@dataclass(slots=True)
class BulkImportResult:
    total_lines: int = 0
    imported_count: int = 0
    duplicate_count: int = 0
    failed_count: int = 0
    keywords_touched: set[str] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)

    @property
    def share_links(self) -> dict[str, str]:
        return {kw: build_share_link(kw) for kw in sorted(self.keywords_touched)}


def parse_bulk_text(raw_text: str) -> tuple[list[ParsedBulkLine], list[str]]:
    """
    Parses TXT lines in the format:
        keyword | title | category | telegram_message_link
    Blank lines and lines starting with '#' are ignored.
    """
    valid_lines: list[ParsedBulkLine] = []
    parse_errors: list[str] = []

    for idx, raw_line in enumerate(raw_text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        parts = [p.strip() for p in stripped.split("|")]
        if len(parts) != 4:
            parse_errors.append(
                f"Line {idx}: Expected 4 pipe-separated columns (keyword | title | category | link), got {len(parts)}."
            )
            continue

        raw_kw, title, category, link = parts
        if not raw_kw or not title or not category or not link:
            parse_errors.append(f"Line {idx}: One or more fields are empty.")
            continue

        try:
            normalized_kw = normalize_keyword(raw_kw)
        except KeywordValidationError as exc:
            parse_errors.append(f"Line {idx}: Invalid keyword '{raw_kw}' ({exc})")
            continue

        valid_lines.append(
            ParsedBulkLine(
                line_number=idx,
                keyword=normalized_kw,
                title=title,
                category=category,
                link=link,
            )
        )

    return valid_lines, parse_errors


class BulkImportService:
    def __init__(self) -> None:
        settings = get_settings()
        self.tg_service = TelegramStorageService(settings.storage_channel_id)
        self.file_service = FileService()

    async def process_bulk_content(
        self,
        session: AsyncSession,
        bot: Bot,
        admin_id: int,
        source_file_name: str,
        raw_text: str,
    ) -> BulkImportResult:
        parsed_lines, parse_errors = parse_bulk_text(raw_text)
        result = BulkImportResult(
            total_lines=len(parsed_lines) + len(parse_errors),
            failed_count=len(parse_errors),
            errors=list(parse_errors),
        )

        for entry in parsed_lines:
            try:
                metadata = await self.tg_service.resolve_and_inspect_post(
                    bot=bot,
                    link=entry.link,
                    probe_chat_id=admin_id,
                    enforce_storage_channel=True,
                )
                await self.file_service.add_file_record(
                    session=session,
                    raw_keyword=entry.keyword,
                    title=entry.title,
                    category_name=entry.category,
                    metadata=metadata,
                    added_by=admin_id,
                )
                result.imported_count += 1
                result.keywords_touched.add(entry.keyword)
            except DuplicateFileError as exc:
                result.duplicate_count += 1
                result.errors.append(f"Line {entry.line_number}: {exc}")
            except TelegramLinkError as exc:
                result.failed_count += 1
                result.errors.append(f"Line {entry.line_number}: {exc}")
            except Exception as exc:
                result.failed_count += 1
                result.errors.append(f"Line {entry.line_number}: Unexpected error ({exc})")

            # Gentle pacing to stay well within Telegram API flood limits during large imports
            await asyncio.sleep(0.15)

        summary_text = "\n".join(result.errors[:30]) if result.errors else None
        history = ImportHistory(
            admin_id=admin_id,
            file_name=source_file_name[:255],
            total_lines=result.total_lines,
            imported_count=result.imported_count,
            duplicate_count=result.duplicate_count,
            failed_count=result.failed_count,
            error_summary=summary_text,
        )
        session.add(history)
        await session.flush()

        return result
  
