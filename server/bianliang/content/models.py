from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from bianliang.db import Base
from bianliang.planner.meals import MealPeriod


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PublishedRevision:
    publish_status: Mapped[str] = mapped_column(
        Text, CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"),
        default="published", server_default="published",
    )
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class FactColumns(Timestamps):
    planning_status: Mapped[str] = mapped_column(Text)
    validation_status: Mapped[str] = mapped_column(Text)
    verification_method: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewer: Mapped[str | None] = mapped_column(Text)
    rights_status: Mapped[str] = mapped_column(Text)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    business_status: Mapped[str] = mapped_column(Text)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    planning_note: Mapped[str | None] = mapped_column(Text)
    publish_status: Mapped[str] = mapped_column(
        Text,
        CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"),
        default="published",
        server_default="published",
    )
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    unresolved_refs: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    legacy_kind: Mapped[str | None] = mapped_column(Text)
    legacy_id: Mapped[str | None] = mapped_column(Text)


class Source(FactColumns, Base):
    __tablename__ = "sources"

    source_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    locator: Mapped[str | None] = mapped_column(Text)
    publisher: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Place(FactColumns, Base):
    __tablename__ = "places"

    place_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    place_type: Mapped[str] = mapped_column(Text)
    parent_place_id: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), index=True)
    address: Mapped[str | None] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    description: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    coordinate_system: Mapped[str] = mapped_column(Text, default="unknown", server_default="unknown")
    external_poi_id: Mapped[str | None] = mapped_column(Text)
    business_hours_text: Mapped[str | None] = mapped_column(Text)
    price_band_text: Mapped[str | None] = mapped_column(Text)
    suggested_stay_min: Mapped[int | None] = mapped_column(Integer)
    suggested_stay_range: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    superseded_by: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), index=True)


class PlaceEntrance(FactColumns, Base):
    __tablename__ = "place_entrances"

    entrance_id: Mapped[str] = mapped_column(Text, primary_key=True)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.place_id"), index=True)
    entrance_place_id: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), index=True)
    direction: Mapped[str | None] = mapped_column(Text)


class PlaceHighlight(FactColumns, Base):
    __tablename__ = "place_highlights"

    highlight_id: Mapped[str] = mapped_column(Text, primary_key=True)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.place_id"), index=True)
    name: Mapped[str] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    sort_order: Mapped[int | None] = mapped_column(Integer)
    media: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )


class PlaceFacility(FactColumns, Base):
    __tablename__ = "place_facilities"

    facility_id: Mapped[str] = mapped_column(Text, primary_key=True)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.place_id"), index=True)
    name: Mapped[str] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)


class Program(FactColumns, Base):
    __tablename__ = "programs"

    program_id: Mapped[str] = mapped_column(Text, primary_key=True)
    place_id: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), index=True)
    name: Mapped[str] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    description: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    stage_name: Mapped[str | None] = mapped_column(Text)
    schedule_text: Mapped[str | None] = mapped_column(Text)


class ShowSession(FactColumns, Base):
    __tablename__ = "show_sessions"
    __table_args__ = (Index("ix_show_sessions_program_date", "program_id", "business_date"),
                      CheckConstraint("starts_at IS NOT NULL OR (business_status = 'cancelled' AND ends_at IS NULL AND admission_deadline IS NULL)", name="ck_show_start_or_cancellation"))

    session_id: Mapped[str] = mapped_column(Text, primary_key=True)
    program_id: Mapped[str] = mapped_column(ForeignKey("programs.program_id"), index=True)
    stage_place_id: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), index=True)
    business_date: Mapped[date] = mapped_column(Date)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    admission_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RegularShowSession(FactColumns, Base):
    __tablename__ = "regular_show_sessions"
    __table_args__ = (
        CheckConstraint("cardinality(weekdays) > 0 AND weekdays <@ ARRAY[1,2,3,4,5,6,7]", name="ck_show_weekdays"),
        CheckConstraint("valid_to IS NULL OR valid_to >= valid_from", name="ck_show_dates"),
        CheckConstraint("(season_start_md IS NULL) = (season_end_md IS NULL)", name="ck_show_season"),
        CheckConstraint("duration_min > 0", name="ck_show_duration"),
        CheckConstraint("admission_time <= starts_time", name="ck_show_admission"),
    )
    regular_rule_id: Mapped[str] = mapped_column(Text, primary_key=True)
    program_id: Mapped[str] = mapped_column(ForeignKey("programs.program_id"), index=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.source_id"), index=True)
    stage_place_id: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), index=True)
    weekdays: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=[1, 2, 3, 4, 5, 6, 7], server_default="{1,2,3,4,5,6,7}")
    starts_time: Mapped[time] = mapped_column(Time)
    duration_min: Mapped[int | None] = mapped_column(Integer)
    admission_time: Mapped[time | None] = mapped_column(Time)
    valid_from: Mapped[date] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    season_start_md: Mapped[str | None] = mapped_column(Text)
    season_end_md: Mapped[str | None] = mapped_column(Text)


class Food(FactColumns, Base):
    __tablename__ = "foods"

    diet_labels: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    food_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    description: Mapped[str | None] = mapped_column(Text)


class Vendor(FactColumns, Base):
    __tablename__ = "vendors"

    vendor_id: Mapped[str] = mapped_column(Text, primary_key=True)
    place_id: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), index=True)
    cuisine: Mapped[str | None] = mapped_column(Text)
    business_hours_text: Mapped[str | None] = mapped_column(Text)
    meal_periods: Mapped[list[MealPeriod]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    meal_periods_raw: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    signature_dishes: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    taste_tags: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    spiciness: Mapped[str | None] = mapped_column(
        Text, CheckConstraint("spiciness IN ('none', 'mild', 'hot')")
    )
    price_band_text: Mapped[str | None] = mapped_column(Text)
    external_poi_id: Mapped[str | None] = mapped_column(Text)


class FoodSupply(FactColumns, Base):
    __tablename__ = "food_supplies"

    supply_id: Mapped[str] = mapped_column(Text, primary_key=True)
    food_id: Mapped[str] = mapped_column(ForeignKey("foods.food_id"), index=True)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.vendor_id"), index=True)
    evidence_note: Mapped[str | None] = mapped_column(Text)


class OpeningRule(FactColumns, Base):
    __tablename__ = "opening_rules"
    __table_args__ = (Index("ix_opening_rules_place_date", "place_id", "business_date"),)

    rule_id: Mapped[str] = mapped_column(Text, primary_key=True)
    place_id: Mapped[str] = mapped_column(ForeignKey("places.place_id"), index=True)
    business_date: Mapped[date | None] = mapped_column(Date)
    opens_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closes_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_entry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reentry: Mapped[str] = mapped_column(Text, default="unknown", server_default="unknown")
    reservation: Mapped[str] = mapped_column(Text, default="unknown", server_default="unknown")
    ticket_required: Mapped[bool | None] = mapped_column(Boolean)
    ticket_scope: Mapped[str | None] = mapped_column(Text)
    raw_text: Mapped[str | None] = mapped_column(Text)


class RegularOpeningRule(FactColumns, Base):
    __tablename__ = "regular_opening_rules"
    __table_args__ = (
        CheckConstraint("segment >= 1", name="ck_regular_segment_positive"),
        CheckConstraint("cardinality(weekdays) > 0 AND weekdays <@ ARRAY[1,2,3,4,5,6,7]", name="ck_regular_weekdays"),
        CheckConstraint("valid_to IS NULL OR valid_to >= valid_from", name="ck_regular_valid_dates"),
        CheckConstraint("(season_start_md IS NULL) = (season_end_md IS NULL)", name="ck_regular_season_pair"),
    )

    regular_rule_id: Mapped[str] = mapped_column(Text, primary_key=True)
    segment: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    place_id: Mapped[str] = mapped_column(ForeignKey("places.place_id"), index=True)
    weekdays: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=[1, 2, 3, 4, 5, 6, 7], server_default="{1,2,3,4,5,6,7}")
    opens_time: Mapped[time | None] = mapped_column(Time)
    closes_time: Mapped[time | None] = mapped_column(Time)
    last_entry_time: Mapped[time | None] = mapped_column(Time)
    closes_next_day: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    last_entry_next_day: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    closed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    valid_from: Mapped[date] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    season_start_md: Mapped[str | None] = mapped_column(Text)
    season_end_md: Mapped[str | None] = mapped_column(Text)
    reentry: Mapped[str] = mapped_column(Text, default="unknown", server_default="unknown")
    reservation: Mapped[str] = mapped_column(Text, default="unknown", server_default="unknown")
    ticket_required: Mapped[bool | None] = mapped_column(Boolean)
    ticket_scope: Mapped[str | None] = mapped_column(Text)
    raw_text: Mapped[str | None] = mapped_column(Text)


class TicketProduct(FactColumns, Base):
    __tablename__ = "ticket_products"
    __table_args__ = (CheckConstraint("validity_days >= 1", name="ticket_products_validity_days_positive"),)

    ticket_product_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    place_id: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), index=True)
    description: Mapped[str | None] = mapped_column(Text)
    validity_days: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class TicketCoverage(PublishedRevision, Base):
    __tablename__ = "ticket_coverages"
    __table_args__ = (CheckConstraint("covered_type IN ('place', 'program', 'session')"),)

    ticket_product_id: Mapped[str] = mapped_column(
        ForeignKey("ticket_products.ticket_product_id"), primary_key=True, index=True
    )
    covered_type: Mapped[str] = mapped_column(Text, primary_key=True)
    covered_id: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProgramTicketInclusion(FactColumns, Base):
    __tablename__ = "program_ticket_inclusions"
    __table_args__ = (
        CheckConstraint(
            "inclusion_status IN ('included_in_park_ticket', 'separate_ticket')",
            name="ck_program_ticket_inclusion_status",
        ),
    )

    inclusion_id: Mapped[str] = mapped_column(Text, primary_key=True)
    program_id: Mapped[str] = mapped_column(ForeignKey("programs.program_id"), index=True)
    inclusion_status: Mapped[str] = mapped_column(Text)
    ticket_product_id: Mapped[str | None] = mapped_column(ForeignKey("ticket_products.ticket_product_id"), index=True)
    evidence_note: Mapped[str | None] = mapped_column(Text)


class PriceRule(FactColumns, Base):
    __tablename__ = "price_rules"

    price_rule_id: Mapped[str] = mapped_column(Text, primary_key=True)
    object_type: Mapped[str] = mapped_column(Text)
    object_id: Mapped[str] = mapped_column(Text)
    audience: Mapped[str | None] = mapped_column(Text)
    amount_minor: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(Text, default="CNY", server_default="CNY")
    unit: Mapped[str | None] = mapped_column(Text)
    raw_text: Mapped[str | None] = mapped_column(Text)


class RouteGraph(FactColumns, Base):
    __tablename__ = "route_graphs"

    graph_id: Mapped[str] = mapped_column(Text, primary_key=True)
    place_id: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), index=True)
    name: Mapped[str] = mapped_column(Text)
    is_simulated: Mapped[bool] = mapped_column(Boolean)
    geojson: Mapped[dict[str, Any]] = mapped_column(JSONB)


class RouteNode(Base):
    __tablename__ = "route_nodes"

    graph_id: Mapped[str] = mapped_column(ForeignKey("route_graphs.graph_id"), primary_key=True, index=True)
    node_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    place_id: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), index=True)
    lon: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    lat: Mapped[Decimal] = mapped_column(Numeric(9, 6))


class RouteEdge(Base):
    __tablename__ = "route_edges"
    __table_args__ = (
        ForeignKeyConstraint(["graph_id", "from_node"], ["route_nodes.graph_id", "route_nodes.node_id"]),
        ForeignKeyConstraint(["graph_id", "to_node"], ["route_nodes.graph_id", "route_nodes.node_id"]),
        Index("ix_route_edges_from_node", "graph_id", "from_node"),
        Index("ix_route_edges_to_node", "graph_id", "to_node"),
    )

    graph_id: Mapped[str] = mapped_column(ForeignKey("route_graphs.graph_id"), primary_key=True, index=True)
    edge_id: Mapped[str] = mapped_column(Text, primary_key=True)
    from_node: Mapped[str] = mapped_column(Text)
    to_node: Mapped[str] = mapped_column(Text)
    distance_m: Mapped[Decimal | None] = mapped_column(Numeric)
    attrs: Mapped[dict[str, Any]] = mapped_column(JSONB)


class FactEvidence(PublishedRevision, Base):
    __tablename__ = "fact_evidence"
    __table_args__ = (
        Index("uq_fact_evidence_reference", "object_type", "object_id", "source_id", func.coalesce(text("field"), ""), unique=True),
    )

    evidence_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    object_type: Mapped[str] = mapped_column(Text)
    object_id: Mapped[str] = mapped_column(Text)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.source_id"), index=True)
    field: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)


class ContentRevision(Base):
    __tablename__ = "content_revisions"
    __table_args__ = (UniqueConstraint("object_type", "object_id", "revision", name="uq_content_revision"),)

    revision_pk: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    object_type: Mapped[str] = mapped_column(Text)
    object_id: Mapped[str] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    before_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    change_set_id: Mapped[UUID | None] = mapped_column(ForeignKey("content_change_sets.change_set_id"), index=True)
    origin: Mapped[str] = mapped_column(Text, CheckConstraint("origin IN ('legacy_import', 'legacy_revision', 'maintenance')"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CatalogItem(Timestamps, Base):
    __tablename__ = "catalog_items"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(place_id, program_id, food_id, vendor_id) = 1 AND ("
            "(item_type = 'place' AND place_id IS NOT NULL) OR "
            "(item_type = 'program' AND program_id IS NOT NULL) OR "
            "(item_type = 'food' AND food_id IS NOT NULL) OR "
            "(item_type = 'vendor' AND vendor_id IS NOT NULL))",
            name="ck_catalog_target",
        ),
    )

    item_id: Mapped[str] = mapped_column(Text, primary_key=True)
    item_type: Mapped[str] = mapped_column(Text, index=True)
    place_id: Mapped[str | None] = mapped_column(ForeignKey("places.place_id"), index=True)
    program_id: Mapped[str | None] = mapped_column(ForeignKey("programs.program_id"), index=True)
    food_id: Mapped[str | None] = mapped_column(ForeignKey("foods.food_id"), index=True)
    vendor_id: Mapped[str | None] = mapped_column(ForeignKey("vendors.vendor_id"), index=True)
    title: Mapped[str] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    media: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    sort_order: Mapped[int | None] = mapped_column(Integer)
    publish_status: Mapped[str] = mapped_column(
        Text,
        CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"),
        default="published",
        server_default="published",
    )
    legacy_object_kind: Mapped[str | None] = mapped_column(Text)
    legacy_object_id: Mapped[str | None] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


# Standalone workers use content mappers without importing the maintenance API.
from bianliang.content.maintenance import models as maintenance_models  # noqa: E402,F401
