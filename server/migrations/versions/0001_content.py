"""content"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0001_content'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('content_revisions',
    sa.Column('revision_pk', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('object_type', sa.Text(), nullable=False),
    sa.Column('object_id', sa.Text(), nullable=False),
    sa.Column('revision', sa.Integer(), nullable=False),
    sa.Column('snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('origin', sa.Text(), sa.CheckConstraint("origin IN ('legacy_import', 'legacy_revision')"), nullable=False),
    sa.Column('recorded_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('revision_pk'),
    sa.UniqueConstraint('object_type', 'object_id', 'revision', name='uq_content_revision')
    )
    op.create_table('foods',
    sa.Column('food_id', sa.Text(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('aliases', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('food_id')
    )
    op.create_table('places',
    sa.Column('place_id', sa.Text(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('place_type', sa.Text(), nullable=False),
    sa.Column('parent_place_id', sa.Text(), nullable=True),
    sa.Column('address', sa.Text(), nullable=True),
    sa.Column('aliases', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('latitude', sa.Numeric(precision=9, scale=6), nullable=True),
    sa.Column('longitude', sa.Numeric(precision=9, scale=6), nullable=True),
    sa.Column('coordinate_system', sa.Text(), server_default='unknown', nullable=False),
    sa.Column('external_poi_id', sa.Text(), nullable=True),
    sa.Column('business_hours_text', sa.Text(), nullable=True),
    sa.Column('price_band_text', sa.Text(), nullable=True),
    sa.Column('suggested_stay_min', sa.Integer(), nullable=True),
    sa.Column('superseded_by', sa.Text(), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['parent_place_id'], ['places.place_id'], ),
    sa.ForeignKeyConstraint(['superseded_by'], ['places.place_id'], ),
    sa.PrimaryKeyConstraint('place_id')
    )
    op.create_index(op.f('ix_places_parent_place_id'), 'places', ['parent_place_id'], unique=False)
    op.create_index(op.f('ix_places_superseded_by'), 'places', ['superseded_by'], unique=False)
    op.create_table('price_rules',
    sa.Column('price_rule_id', sa.Text(), nullable=False),
    sa.Column('object_type', sa.Text(), nullable=False),
    sa.Column('object_id', sa.Text(), nullable=False),
    sa.Column('audience', sa.Text(), nullable=True),
    sa.Column('amount_minor', sa.Integer(), nullable=True),
    sa.Column('currency', sa.Text(), server_default='CNY', nullable=False),
    sa.Column('unit', sa.Text(), nullable=True),
    sa.Column('raw_text', sa.Text(), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('price_rule_id')
    )
    op.create_table('sources',
    sa.Column('source_id', sa.Text(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('source_type', sa.Text(), nullable=False),
    sa.Column('url', sa.Text(), nullable=True),
    sa.Column('locator', sa.Text(), nullable=True),
    sa.Column('publisher', sa.Text(), nullable=True),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('collected_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('source_id')
    )
    op.create_table('fact_evidence',
    sa.Column('evidence_id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('object_type', sa.Text(), nullable=False),
    sa.Column('object_id', sa.Text(), nullable=False),
    sa.Column('source_id', sa.Text(), nullable=False),
    sa.Column('field', sa.Text(), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['source_id'], ['sources.source_id'], ),
    sa.PrimaryKeyConstraint('evidence_id')
    )
    op.create_index(op.f('ix_fact_evidence_source_id'), 'fact_evidence', ['source_id'], unique=False)
    op.create_index('uq_fact_evidence_reference', 'fact_evidence', ['object_type', 'object_id', 'source_id', sa.literal_column("coalesce(field, '')")], unique=True)
    op.create_table('opening_rules',
    sa.Column('rule_id', sa.Text(), nullable=False),
    sa.Column('place_id', sa.Text(), nullable=False),
    sa.Column('business_date', sa.Date(), nullable=True),
    sa.Column('opens_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('closes_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_entry_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reentry', sa.Text(), server_default='unknown', nullable=False),
    sa.Column('reservation', sa.Text(), server_default='unknown', nullable=False),
    sa.Column('ticket_required', sa.Boolean(), nullable=True),
    sa.Column('ticket_scope', sa.Text(), nullable=True),
    sa.Column('raw_text', sa.Text(), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['place_id'], ['places.place_id'], ),
    sa.PrimaryKeyConstraint('rule_id')
    )
    op.create_index('ix_opening_rules_place_date', 'opening_rules', ['place_id', 'business_date'], unique=False)
    op.create_index(op.f('ix_opening_rules_place_id'), 'opening_rules', ['place_id'], unique=False)
    op.create_table('place_entrances',
    sa.Column('entrance_id', sa.Text(), nullable=False),
    sa.Column('place_id', sa.Text(), nullable=False),
    sa.Column('entrance_place_id', sa.Text(), nullable=True),
    sa.Column('direction', sa.Text(), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['entrance_place_id'], ['places.place_id'], ),
    sa.ForeignKeyConstraint(['place_id'], ['places.place_id'], ),
    sa.PrimaryKeyConstraint('entrance_id')
    )
    op.create_index(op.f('ix_place_entrances_entrance_place_id'), 'place_entrances', ['entrance_place_id'], unique=False)
    op.create_index(op.f('ix_place_entrances_place_id'), 'place_entrances', ['place_id'], unique=False)
    op.create_table('place_facilities',
    sa.Column('facility_id', sa.Text(), nullable=False),
    sa.Column('place_id', sa.Text(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('category', sa.Text(), nullable=True),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['place_id'], ['places.place_id'], ),
    sa.PrimaryKeyConstraint('facility_id')
    )
    op.create_index(op.f('ix_place_facilities_place_id'), 'place_facilities', ['place_id'], unique=False)
    op.create_table('place_highlights',
    sa.Column('highlight_id', sa.Text(), nullable=False),
    sa.Column('place_id', sa.Text(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('category', sa.Text(), nullable=True),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('sort_order', sa.Integer(), nullable=True),
    sa.Column('media', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['place_id'], ['places.place_id'], ),
    sa.PrimaryKeyConstraint('highlight_id')
    )
    op.create_index(op.f('ix_place_highlights_place_id'), 'place_highlights', ['place_id'], unique=False)
    op.create_table('programs',
    sa.Column('program_id', sa.Text(), nullable=False),
    sa.Column('place_id', sa.Text(), nullable=True),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('aliases', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('stage_name', sa.Text(), nullable=True),
    sa.Column('schedule_text', sa.Text(), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['place_id'], ['places.place_id'], ),
    sa.PrimaryKeyConstraint('program_id')
    )
    op.create_index(op.f('ix_programs_place_id'), 'programs', ['place_id'], unique=False)
    op.create_table('route_graphs',
    sa.Column('graph_id', sa.Text(), nullable=False),
    sa.Column('place_id', sa.Text(), nullable=True),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('is_simulated', sa.Boolean(), nullable=False),
    sa.Column('geojson', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['place_id'], ['places.place_id'], ),
    sa.PrimaryKeyConstraint('graph_id')
    )
    op.create_index(op.f('ix_route_graphs_place_id'), 'route_graphs', ['place_id'], unique=False)
    op.create_table('ticket_products',
    sa.Column('ticket_product_id', sa.Text(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('place_id', sa.Text(), nullable=True),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['place_id'], ['places.place_id'], ),
    sa.PrimaryKeyConstraint('ticket_product_id')
    )
    op.create_index(op.f('ix_ticket_products_place_id'), 'ticket_products', ['place_id'], unique=False)
    op.create_table('vendors',
    sa.Column('vendor_id', sa.Text(), nullable=False),
    sa.Column('place_id', sa.Text(), nullable=True),
    sa.Column('cuisine', sa.Text(), nullable=True),
    sa.Column('business_hours_text', sa.Text(), nullable=True),
    sa.Column('meal_periods', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False),
    sa.Column('signature_dishes', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False),
    sa.Column('taste_tags', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False),
    sa.Column('spiciness', sa.Text(), sa.CheckConstraint("spiciness IN ('none', 'mild', 'hot')"), nullable=True),
    sa.Column('price_band_text', sa.Text(), nullable=True),
    sa.Column('external_poi_id', sa.Text(), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['place_id'], ['places.place_id'], ),
    sa.PrimaryKeyConstraint('vendor_id')
    )
    op.create_index(op.f('ix_vendors_place_id'), 'vendors', ['place_id'], unique=False)
    op.create_table('catalog_items',
    sa.Column('item_id', sa.Text(), nullable=False),
    sa.Column('item_type', sa.Text(), nullable=False),
    sa.Column('place_id', sa.Text(), nullable=True),
    sa.Column('program_id', sa.Text(), nullable=True),
    sa.Column('food_id', sa.Text(), nullable=True),
    sa.Column('vendor_id', sa.Text(), nullable=True),
    sa.Column('title', sa.Text(), nullable=False),
    sa.Column('category', sa.Text(), nullable=True),
    sa.Column('summary', sa.Text(), nullable=True),
    sa.Column('media', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('sort_order', sa.Integer(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('legacy_object_kind', sa.Text(), nullable=True),
    sa.Column('legacy_object_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("num_nonnulls(place_id, program_id, food_id, vendor_id) = 1 AND ((item_type = 'place' AND place_id IS NOT NULL) OR (item_type = 'program' AND program_id IS NOT NULL) OR (item_type = 'food' AND food_id IS NOT NULL) OR (item_type = 'vendor' AND vendor_id IS NOT NULL))", name='ck_catalog_target'),
    sa.ForeignKeyConstraint(['food_id'], ['foods.food_id'], ),
    sa.ForeignKeyConstraint(['place_id'], ['places.place_id'], ),
    sa.ForeignKeyConstraint(['program_id'], ['programs.program_id'], ),
    sa.ForeignKeyConstraint(['vendor_id'], ['vendors.vendor_id'], ),
    sa.PrimaryKeyConstraint('item_id')
    )
    op.create_index(op.f('ix_catalog_items_food_id'), 'catalog_items', ['food_id'], unique=False)
    op.create_index(op.f('ix_catalog_items_item_type'), 'catalog_items', ['item_type'], unique=False)
    op.create_index(op.f('ix_catalog_items_place_id'), 'catalog_items', ['place_id'], unique=False)
    op.create_index(op.f('ix_catalog_items_program_id'), 'catalog_items', ['program_id'], unique=False)
    op.create_index(op.f('ix_catalog_items_vendor_id'), 'catalog_items', ['vendor_id'], unique=False)
    op.create_table('food_supplies',
    sa.Column('supply_id', sa.Text(), nullable=False),
    sa.Column('food_id', sa.Text(), nullable=False),
    sa.Column('vendor_id', sa.Text(), nullable=False),
    sa.Column('evidence_note', sa.Text(), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['food_id'], ['foods.food_id'], ),
    sa.ForeignKeyConstraint(['vendor_id'], ['vendors.vendor_id'], ),
    sa.PrimaryKeyConstraint('supply_id')
    )
    op.create_index(op.f('ix_food_supplies_food_id'), 'food_supplies', ['food_id'], unique=False)
    op.create_index(op.f('ix_food_supplies_vendor_id'), 'food_supplies', ['vendor_id'], unique=False)
    op.create_table('route_nodes',
    sa.Column('graph_id', sa.Text(), nullable=False),
    sa.Column('node_id', sa.Text(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('place_id', sa.Text(), nullable=True),
    sa.Column('lon', sa.Numeric(precision=9, scale=6), nullable=False),
    sa.Column('lat', sa.Numeric(precision=9, scale=6), nullable=False),
    sa.ForeignKeyConstraint(['graph_id'], ['route_graphs.graph_id'], ),
    sa.ForeignKeyConstraint(['place_id'], ['places.place_id'], ),
    sa.PrimaryKeyConstraint('graph_id', 'node_id')
    )
    op.create_index(op.f('ix_route_nodes_graph_id'), 'route_nodes', ['graph_id'], unique=False)
    op.create_index(op.f('ix_route_nodes_place_id'), 'route_nodes', ['place_id'], unique=False)
    op.create_table('show_sessions',
    sa.Column('session_id', sa.Text(), nullable=False),
    sa.Column('program_id', sa.Text(), nullable=False),
    sa.Column('stage_place_id', sa.Text(), nullable=True),
    sa.Column('business_date', sa.Date(), nullable=False),
    sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('ends_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('admission_deadline', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_status', sa.Text(), nullable=False),
    sa.Column('validation_status', sa.Text(), nullable=False),
    sa.Column('verification_method', sa.Text(), nullable=True),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reviewer', sa.Text(), nullable=True),
    sa.Column('rights_status', sa.Text(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('business_status', sa.Text(), nullable=False),
    sa.Column('effective_from', sa.DateTime(timezone=True), nullable=True),
    sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('planning_note', sa.Text(), nullable=True),
    sa.Column('publish_status', sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"), server_default='published', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('unresolved_refs', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('legacy_kind', sa.Text(), nullable=True),
    sa.Column('legacy_id', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['program_id'], ['programs.program_id'], ),
    sa.ForeignKeyConstraint(['stage_place_id'], ['places.place_id'], ),
    sa.PrimaryKeyConstraint('session_id')
    )
    op.create_index('ix_show_sessions_program_date', 'show_sessions', ['program_id', 'business_date'], unique=False)
    op.create_index(op.f('ix_show_sessions_program_id'), 'show_sessions', ['program_id'], unique=False)
    op.create_index(op.f('ix_show_sessions_stage_place_id'), 'show_sessions', ['stage_place_id'], unique=False)
    op.create_table('ticket_coverages',
    sa.Column('ticket_product_id', sa.Text(), nullable=False),
    sa.Column('covered_type', sa.Text(), nullable=False),
    sa.Column('covered_id', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("covered_type IN ('place', 'program', 'session')"),
    sa.ForeignKeyConstraint(['ticket_product_id'], ['ticket_products.ticket_product_id'], ),
    sa.PrimaryKeyConstraint('ticket_product_id', 'covered_type', 'covered_id')
    )
    op.create_index(op.f('ix_ticket_coverages_ticket_product_id'), 'ticket_coverages', ['ticket_product_id'], unique=False)
    op.create_table('route_edges',
    sa.Column('graph_id', sa.Text(), nullable=False),
    sa.Column('edge_id', sa.Text(), nullable=False),
    sa.Column('from_node', sa.Text(), nullable=False),
    sa.Column('to_node', sa.Text(), nullable=False),
    sa.Column('distance_m', sa.Numeric(), nullable=True),
    sa.Column('attrs', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.ForeignKeyConstraint(['graph_id', 'from_node'], ['route_nodes.graph_id', 'route_nodes.node_id'], ),
    sa.ForeignKeyConstraint(['graph_id', 'to_node'], ['route_nodes.graph_id', 'route_nodes.node_id'], ),
    sa.ForeignKeyConstraint(['graph_id'], ['route_graphs.graph_id'], ),
    sa.PrimaryKeyConstraint('graph_id', 'edge_id')
    )
    op.create_index('ix_route_edges_from_node', 'route_edges', ['graph_id', 'from_node'], unique=False)
    op.create_index(op.f('ix_route_edges_graph_id'), 'route_edges', ['graph_id'], unique=False)
    op.create_index('ix_route_edges_to_node', 'route_edges', ['graph_id', 'to_node'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_route_edges_to_node', table_name='route_edges')
    op.drop_index(op.f('ix_route_edges_graph_id'), table_name='route_edges')
    op.drop_index('ix_route_edges_from_node', table_name='route_edges')
    op.drop_table('route_edges')
    op.drop_index(op.f('ix_ticket_coverages_ticket_product_id'), table_name='ticket_coverages')
    op.drop_table('ticket_coverages')
    op.drop_index(op.f('ix_show_sessions_stage_place_id'), table_name='show_sessions')
    op.drop_index(op.f('ix_show_sessions_program_id'), table_name='show_sessions')
    op.drop_index('ix_show_sessions_program_date', table_name='show_sessions')
    op.drop_table('show_sessions')
    op.drop_index(op.f('ix_route_nodes_place_id'), table_name='route_nodes')
    op.drop_index(op.f('ix_route_nodes_graph_id'), table_name='route_nodes')
    op.drop_table('route_nodes')
    op.drop_index(op.f('ix_food_supplies_vendor_id'), table_name='food_supplies')
    op.drop_index(op.f('ix_food_supplies_food_id'), table_name='food_supplies')
    op.drop_table('food_supplies')
    op.drop_index(op.f('ix_catalog_items_vendor_id'), table_name='catalog_items')
    op.drop_index(op.f('ix_catalog_items_program_id'), table_name='catalog_items')
    op.drop_index(op.f('ix_catalog_items_place_id'), table_name='catalog_items')
    op.drop_index(op.f('ix_catalog_items_item_type'), table_name='catalog_items')
    op.drop_index(op.f('ix_catalog_items_food_id'), table_name='catalog_items')
    op.drop_table('catalog_items')
    op.drop_index(op.f('ix_vendors_place_id'), table_name='vendors')
    op.drop_table('vendors')
    op.drop_index(op.f('ix_ticket_products_place_id'), table_name='ticket_products')
    op.drop_table('ticket_products')
    op.drop_index(op.f('ix_route_graphs_place_id'), table_name='route_graphs')
    op.drop_table('route_graphs')
    op.drop_index(op.f('ix_programs_place_id'), table_name='programs')
    op.drop_table('programs')
    op.drop_index(op.f('ix_place_highlights_place_id'), table_name='place_highlights')
    op.drop_table('place_highlights')
    op.drop_index(op.f('ix_place_facilities_place_id'), table_name='place_facilities')
    op.drop_table('place_facilities')
    op.drop_index(op.f('ix_place_entrances_place_id'), table_name='place_entrances')
    op.drop_index(op.f('ix_place_entrances_entrance_place_id'), table_name='place_entrances')
    op.drop_table('place_entrances')
    op.drop_index(op.f('ix_opening_rules_place_id'), table_name='opening_rules')
    op.drop_index('ix_opening_rules_place_date', table_name='opening_rules')
    op.drop_table('opening_rules')
    op.drop_index('uq_fact_evidence_reference', table_name='fact_evidence')
    op.drop_index(op.f('ix_fact_evidence_source_id'), table_name='fact_evidence')
    op.drop_table('fact_evidence')
    op.drop_table('sources')
    op.drop_table('price_rules')
    op.drop_index(op.f('ix_places_superseded_by'), table_name='places')
    op.drop_index(op.f('ix_places_parent_place_id'), table_name='places')
    op.drop_table('places')
    op.drop_table('foods')
    op.drop_table('content_revisions')
