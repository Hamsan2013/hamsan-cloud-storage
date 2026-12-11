import re
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from config import get_settings
from models import Collection, FileRecord, Keyword

KEYWORD_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")


class KeywordValidationError(ValueError):
    """Raised when a keyword is invalid or already exists."""


def normalize_keyword(raw: str) -> str:
    cleaned = raw.strip().lower().replace(" ", "_")
    if not KEYWORD_RE.match(cleaned):
        raise KeywordValidationError(
            "Keyword must be 2-63 characters using lowercase letters, numbers, underscores, or hyphens."
        )
    return cleaned


def build_share_link(keyword: str, bot_username: str | None = None) -> str:
    username = (bot_username or get_settings().bot_username).lstrip("@")
    return f"https://t.me/{username}?start={keyword}"


class KeywordService:
    async def get_by_keyword(self, session: AsyncSession, raw_keyword: str) -> Keyword | None:
        cleaned = raw_keyword.strip().lower()
        result = await session.execute(
            select(Keyword).where(Keyword.keyword == cleaned)
        )
        return result.scalar_one_or_none()

    async def get_by_id(self, session: AsyncSession, keyword_id: int) -> Keyword | None:
        result = await session.execute(
            select(Keyword).where(Keyword.id == keyword_id)
        )
        return result.scalar_one_or_none()

    async def get_or_create_keyword(
        self,
        session: AsyncSession,
        raw_keyword: str,
        created_by: int,
        title: str | None = None,
        description: str | None = None,
    ) -> tuple[Keyword, bool]:
        """Returns (Keyword, created_flag). Ensures a matching Collection exists."""
        normalized = normalize_keyword(raw_keyword)
        existing = await self.get_by_keyword(session, normalized)
        if existing is not None:
            return existing, False

        display_title = (title or normalized.replace("_", " ").replace("-", " ").title()).strip()
        kw = Keyword(
            keyword=normalized,
            title=display_title[:255],
            description=description,
            created_by=created_by,
        )
        session.add(kw)
        await session.flush()

        collection = Collection(
            keyword_id=kw.id,
            name=kw.title,
            is_public=True,
        )
        session.add(collection)
        await session.flush()
        return kw, True

    async def list_keywords(
        self,
        session: AsyncSession,
        offset: int = 0,
        limit: int = 10,
        query: str | None = None,
    ) -> tuple[list[tuple[Keyword, int]], int]:
        stmt = (
            select(Keyword, func.count(FileRecord.id).label("file_count"))
            .outerjoin(FileRecord, FileRecord.keyword_id == Keyword.id)
            .group_by(Keyword.id)
            .order_by(Keyword.created_at.desc())
        )
        count_stmt = select(func.count(Keyword.id))

        if query:
            pattern = f"%{query.strip().lower()}%"
            stmt = stmt.where(
                func.lower(Keyword.keyword).like(pattern)
                | func.lower(Keyword.title).like(pattern)
            )
            count_stmt = count_stmt.where(
                func.lower(Keyword.keyword).like(pattern)
                | func.lower(Keyword.title).like(pattern)
            )

        total_res = await session.execute(count_stmt)
        total = total_res.scalar_one()

        res = await session.execute(stmt.offset(offset).limit(limit))
        rows = [(row[0], int(row[1])) for row in res.all()]
        return rows, total

    async def delete_keyword(self, session: AsyncSession, raw_keyword: str) -> bool:
        kw = await self.get_by_keyword(session, raw_keyword)
        if kw is None:
            return False
        await session.delete(kw)
        await session.flush()
        return True
      
