import uuid
from datetime import datetime, timezone
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import backref, relationship

from app.core.database import Base


class RefreshToken(Base):
    """
    Database-backed rotating refresh token entity.
    Stores only SHA-256 token hashes and tracks token families for replay detection.
    """

    __tablename__ = "refresh_tokens"

    id = sa.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = sa.Column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_family = sa.Column(UUID(as_uuid=True), nullable=False, index=True)
    token_hash = sa.Column(sa.String(64), nullable=False, unique=True, index=True)
    expires_at = sa.Column(sa.DateTime(timezone=True), nullable=False, index=True)
    created_at = sa.Column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    revoked_at = sa.Column(sa.DateTime(timezone=True), nullable=True, index=True)
    replaced_by_id = sa.Column(
        UUID(as_uuid=True),
        sa.ForeignKey("refresh_tokens.id", ondelete="SET NULL"),
        nullable=True,
    )

    user = relationship(
        "User",
        backref=backref("refresh_tokens", cascade="all, delete-orphan", passive_deletes=True),
    )
