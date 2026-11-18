from alembic import op

revision = "0014_amap_regeo"
down_revision = "0013_scoped_replan"
branch_labels = None
depends_on = None


def replace_capabilities(amap_capabilities: str):
    op.drop_constraint("ck_provider_capability", "provider_snapshots", type_="check")
    op.create_check_constraint(
        "ck_provider_capability", "provider_snapshots",
        f"(provider = 'amap' AND capability IN ({amap_capabilities})) "
        "OR (provider = 'qweather' AND capability = 'weather_daily') "
        "OR (provider = 'flyai' AND capability = 'hotel_search')",
    )


def upgrade():
    replace_capabilities("'route', 'poi_search', 'regeo'")


def downgrade():
    replace_capabilities("'route', 'poi_search'")
