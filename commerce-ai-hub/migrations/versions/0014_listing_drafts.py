"""Listing input snapshots, revisions, decisions and model calls."""

from alembic import op

from commerce_hub.infrastructure.listing_models import ListingCall, ListingDraft, ListingRevision

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    for model in (ListingDraft, ListingRevision, ListingCall):
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    for model in (ListingCall, ListingRevision, ListingDraft):
        model.__table__.drop(op.get_bind(), checkfirst=True)
