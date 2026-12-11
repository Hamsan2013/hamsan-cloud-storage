from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload
from models import (
    Category,
    DEFAULT_CATEGORIES,
    DownloadHistory,
    FileRecord,
    ImportHistory,
    Keyword,
    User,
)
from services.keyword_service import KeywordService
from services.telegram_service import ExtractedMediaMetadata


def format_file_size(size_bytes: int | None) -> str:
    if size_bytes is None or size_bytes <= 0:
        return "Unknown"
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(size_bytes)
    for unit in units:
        if size < 1024.0:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} PB"


class DuplicateFileError(ValueError):
    """Raised when attempting to store a duplicate channel post for a keyword."""


class FileService:
    def __init__(self) -> None:
        self.keyword_service = KeywordService()

    async def seed_categories(self, session: AsyncSession) -> None:
        for name, slug, desc in DEFAULT_CATEGORIES:
            exists = await session.execute(
                select(Category).where(Category.slug == slug)
            )
            if exists.scalar_one_or_none() is None:
                session.add(Category(name=name, slug=slug, description=desc))
        await session.flush()

    async def get_or_resolve_category(
        self,
        session: AsyncSession,
        category_name: str,
    ) -> Category:
        cleaned = category_name.strip()
        res = await session.execute(
            select(Category).where(
                or_(
                    func.lower(Category.name) == cleaned.lower(),
                    func.lower(Category.slug) == cleaned.lower(),
                )
            )
        )
        category = res.scalar_one_or_none()
        if category is not None:
            return category

        # Fallback to "Other"
        fallback_res = await session.execute(
            select(Category).where(Category.slug == "other")
        )
        fallback = fallback_res.scalar_one_or_none()
        if fallback is not None:
            return fallback

        await self.seed_categories(session)
        fallback_res = await session.execute(
            select(Category).where(Category.slug == "other")
        )
        return fallback_res.scalar_one()

    async def list_categories_with_counts(
        self,
        session: AsyncSession,
    ) -> list[tuple[Category, int]]:
        stmt = (
            select(Category, func.count(FileRecord.id).label("cnt"))
            .outerjoin(FileRecord, FileRecord.category_id == Category.id)
            .group_by(Category.id)
            .order_by(Category.id.asc())
        )
        res = await session.execute(stmt)
        return [(row[0], int(row[1])) for row in res.all()]

    async def add_file_record(
        self,
        session: AsyncSession,
        raw_keyword: str,
        title: str,
        category_name: str,
        metadata: ExtractedMediaMetadata,
        added_by: int,
    ) -> FileRecord:
        kw, _ = await self.keyword_service.get_or_create_keyword(
            session=session,
            raw_keyword=raw_keyword,
            created_by=added_by,
        )

        dup_check = await session.execute(
            select(FileRecord.id).where(
                FileRecord.keyword_id == kw.id,
                FileRecord.source_channel_id == metadata.channel_id,
                FileRecord.source_message_id == metadata.message_id,
            )
        )
        if dup_check.scalar_one_or_none() is not None:
            raise DuplicateFileError(
                f"Message #{metadata.message_id} is already registered under keyword '{kw.keyword}'."
            )

        category = await self.get_or_resolve_category(session, category_name)

        record = FileRecord(
            keyword_id=kw.id,
            collection_id=kw.collection.id if kw.collection else None,
            category_id=category.id,
            title=title.strip()[:512],
            file_name=metadata.file_name,
            file_type=metadata.file_type,
            file_size=metadata.file_size,
            mime_type=metadata.mime_type,
            telegram_file_unique_id=metadata.file_unique_id,
            source_channel_id=metadata.channel_id,
            source_message_id=metadata.message_id,
            added_by=added_by,
        )
        session.add(record)
        await session.flush()
        return record

    async def get_file_by_id(self, session: AsyncSession, file_id: int) -> FileRecord | None:
        res = await session.execute(
            select(FileRecord)
            .options(joinedload(FileRecord.category), joinedload(FileRecord.keyword))
            .where(FileRecord.id == file_id)
        )
        return res.scalar_one_or_none()

    async def get_files_by_keyword(
        self,
        session: AsyncSession,
        raw_keyword: str,
        offset: int = 0,
        limit: int = 10,
    ) -> tuple[Keyword | None, list[FileRecord], int]:
        kw = await self.keyword_service.get_by_keyword(session, raw_keyword)
        if kw is None:
            return None, [], 0

        total_res = await session.execute(
            select(func.count(FileRecord.id)).where(FileRecord.keyword_id == kw.id)
        )
        total = total_res.scalar_one()

        res = await session.execute(
            select(FileRecord)
            .options(joinedload(FileRecord.category), joinedload(FileRecord.keyword))
            .where(FileRecord.keyword_id == kw.id)
            .order_by(FileRecord.id.asc())
            .offset(offset)
            .limit(limit)
        )
        return kw, list(res.scalars().all()), total

    async def get_files_by_category(
        self,
        session: AsyncSession,
        category_id: int,
        offset: int = 0,
        limit: int = 10,
    ) -> tuple[Category | None, list[FileRecord], int]:
        cat_res = await session.execute(select(Category).where(Category.id == category_id))
        category = cat_res.scalar_one_or_none()
        if category is None:
            return None, [], 0

        total_res = await session.execute(
            select(func.count(FileRecord.id)).where(FileRecord.category_id == category_id)
        )
        total = total_res.scalar_one()

        res = await session.execute(
            select(FileRecord)
            .options(joinedload(FileRecord.category), joinedload(FileRecord.keyword))
            .where(FileRecord.category_id == category_id)
            .order_by(FileRecord.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return category, list(res.scalars().all()), total

    async def search_files(
        self,
        session: AsyncSession,
        query: str,
        offset: int = 0,
        limit: int = 10,
    ) -> tuple[list[FileRecord], int]:
        cleaned = query.strip().lower()
        if not cleaned:
            return [], 0

        pattern = f"%{cleaned}%"
        condition = or_(
            func.lower(FileRecord.title).like(pattern),
            func.lower(func.coalesce(FileRecord.file_name, "")).like(pattern),
            func.lower(Keyword.keyword).like(pattern),
            func.lower(Category.name).like(pattern),
        )

        count_stmt = (
            select(func.count(FileRecord.id))
            .join(Keyword, FileRecord.keyword_id == Keyword.id)
            .join(Category, FileRecord.category_id == Category.id)
            .where(condition)
        )
        total = (await session.execute(count_stmt)).scalar_one()

        stmt = (
            select(FileRecord)
            .options(joinedload(FileRecord.category), joinedload(FileRecord.keyword))
            .join(Keyword, FileRecord.keyword_id == Keyword.id)
            .join(Category, FileRecord.category_id == Category.id)
            .where(condition)
            .order_by(FileRecord.id.asc())
            .offset(offset)
            .limit(limit)
        )
        files = list((await session.execute(stmt)).scalars().all())
        return files, total

    async def delete_file(self, session: AsyncSession, file_id: int) -> bool:
        record = await self.get_file_by_id(session, file_id)
        if record is None:
            return False
        await session.delete(record)
        await session.flush()
        return True

    async def record_download(
        self,
        session: AsyncSession,
        user_id: int,
        file_record: FileRecord,
    ) -> None:
        file_record.download_count += 1
        session.add(
            DownloadHistory(
                user_id=user_id,
                file_id=file_record.id,
                keyword_id=file_record.keyword_id,
            )
        )
        await session.flush()

    async def get_user_downloads(
        self,
        session: AsyncSession,
        user_id: int,
        limit: int = 15,
    ) -> list[tuple[DownloadHistory, FileRecord]]:
        stmt = (
            select(DownloadHistory, FileRecord)
            .join(FileRecord, DownloadHistory.file_id == FileRecord.id)
            .options(joinedload(FileRecord.category), joinedload(FileRecord.keyword))
            .where(DownloadHistory.user_id == user_id)
            .order_by(DownloadHistory.downloaded_at.desc())
            .limit(limit)
        )
        res = await session.execute(stmt)
        return [(row[0], row[1]) for row in res.all()]

    async def get_system_stats(self, session: AsyncSession) -> dict[str, int]:
        users_count = (await session.execute(select(func.count(User.id)))).scalar_one()
        approved_count = (
            await session.execute(select(func.count(User.id)).where(User.is_approved.is_(True)))
        ).scalar_one()
        files_count = (await session.execute(select(func.count(FileRecord.id)))).scalar_one()
        keywords_count = (await session.execute(select(func.count(Keyword.id)))).scalar_one()
        downloads_count = (await session.execute(select(func.count(DownloadHistory.id)))).scalar_one()
        imports_count = (await session.execute(select(func.count(ImportHistory.id)))).scalar_one()

        return {
            "users": users_count,
            "approved_users": approved_count,
            "files": files_count,
            "keywords": keywords_count,
            "downloads": downloads_count,
            "imports": imports_count,
        }
      
