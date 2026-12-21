from datetime import datetime

from sqlalchemy import ForeignKey, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from commerce_hub.foundation.clock import utcnow
from commerce_hub.infrastructure.mysql import Base, DT


class ListingDraft(Base):
    __tablename__ = "listing_drafts"
    __table_args__ = (UniqueConstraint("actor_id", "key_hash", name="uq_listing_creation"),)

    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("actor.id"))
    tenant_id: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    store_id: Mapped[str] = mapped_column(String(64))
    auth_epoch: Mapped[int]
    provider_mode: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[str] = mapped_column(String(64))
    input_hash: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(default=0)
    state: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow, index=True)


class ListingRevision(Base):
    __tablename__ = "listing_revisions"
    draft_id: Mapped[str] = mapped_column(ForeignKey("listing_drafts.id"), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("actor.id"))
    content_hash: Mapped[str] = mapped_column(String(64))
    content: Mapped[dict] = mapped_column(JSON)
    locked: Mapped[list] = mapped_column(JSON)
    changes: Mapped[dict] = mapped_column(JSON)
    validation: Mapped[dict] = mapped_column(JSON)
    instructions: Mapped[str] = mapped_column(String(2000))
    review: Mapped[dict | None] = mapped_column(JSON)
    approval: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class ListingCall(Base):
    __tablename__ = "listing_calls"
    __table_args__ = (UniqueConstraint("draft_id", "version", "role", name="uq_listing_call"),)
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    draft_id: Mapped[str] = mapped_column(ForeignKey("listing_drafts.id"))
    version: Mapped[int]
    role: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(24))
    request_hash: Mapped[str] = mapped_column(String(64))
    accounting: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
