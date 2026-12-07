import json
import os
import secrets
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

SERVER = Path(__file__).resolve().parents[1]
ADMIN_URL = "postgresql://bianliang@127.0.0.1:5433/postgres"
LEGACY_SNAPSHOT = SERVER.parent / "data/tourism.sqlite3"
DATABASE_BASE = "postgresql+psycopg://bianliang@127.0.0.1:5433/"


@pytest.fixture
def legacy_snapshot():
    """本机旧资料快照（data/tourism.sqlite3，不进仓库）。缺文件时跳过，云端检查没有这份文件。"""
    if not LEGACY_SNAPSHOT.is_file():
        pytest.skip("local legacy SQLite snapshot data/tourism.sqlite3 is absent")
    return LEGACY_SNAPSHOT


PLANNER_CLOCK_MODULES = ("solver", "scoring", "pattern_scoring", "money", "pace_trial", "day_patterns")


@pytest.fixture
def unhurried_planner_clock(monkeypatch):
    """规划引擎的墙钟只走十分之一速度。

    引擎按确定性工作量分预算，19 秒墙钟只是兜底；云端检查机器较慢，耗时长的求解会碰到兜底，
    改变停止原因。断言“按工作量求解的结果”的长求解用例用这个夹具，不受机器快慢影响。
    """
    import time
    import bianliang.planner as planner
    real = time.monotonic
    base = real()
    for name in PLANNER_CLOCK_MODULES:
        module = __import__(f"{planner.__name__}.{name}", fromlist=["monotonic"])
        monkeypatch.setattr(module, "monotonic", lambda: base + (real() - base) / 10)


@pytest.fixture(autouse=True)
def confirmation_clock(monkeypatch):
    monkeypatch.setattr("bianliang.itinerary.confirmation.current_time",
                        lambda: datetime.fromisoformat("2026-11-17T09:00:00+08:00"))


@pytest.fixture(autouse=True)
def offline_provider_defaults(monkeypatch):
    monkeypatch.setenv("BL_AUTH_ENV", "test")
    monkeypatch.setenv("BL_MAIL_BACKEND", "outbox")
    monkeypatch.setenv("BL_TEST_OWNER_HEADER", "1")
    for name in ("AMAP_WEB_SERVICE_KEY", "QWEATHER_API_KEY", "FLYAI_API_KEY", "FLYAI_CLI_PATH",
                 "TOURISM_LLM_BASE_URL", "TOURISM_LLM_API_KEY", "TOURISM_LLM_MODEL"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("QWEATHER_ENABLED", "false")
    monkeypatch.setenv("FLYAI_ENABLED", "false")

    def reject_network(*args, **kwargs):
        raise AssertionError("Provider tests require httpx.MockTransport")

    monkeypatch.setattr("httpx.HTTPTransport.handle_request", reject_network)
    monkeypatch.setattr("smtplib.SMTP_SSL", reject_network)
    monkeypatch.setattr("smtplib.SMTP", reject_network)


@pytest.fixture
def smtp_environment(monkeypatch):
    for name, value in {
        "BL_MAIL_BACKEND": "smtp",
        "BL_SMTP_HOST": "smtp.example.test",
        "BL_SMTP_USERNAME": "sender@example.test",
        "BL_SMTP_PASSWORD": "test-only-smtp-credential",
        "BL_MAIL_FROM": "sender@example.test",
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("BL_SMTP_PORT", "BL_SMTP_SECURITY", "BL_MAIL_FROM_NAME", "BL_SMTP_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)


def run_command(args, database_url, **kwargs):
    env = dict(os.environ, BL_DATABASE_URL=database_url, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, *args], cwd=SERVER, env=env,
                          capture_output=True, text=True, check=True, **kwargs)


@pytest.fixture(scope="session")
def database_factory():
    @contextmanager
    def create_database():
        name = "bianliang_test_" + secrets.token_hex(4)
        with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            try:
                yield DATABASE_BASE + name
            finally:
                admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
    return create_database


@pytest.fixture(scope="session")
def test_database(database_factory):
    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "head"], url)
        previous = os.environ.get("BL_DATABASE_URL")
        os.environ["BL_DATABASE_URL"] = url
        from bianliang import db

        db.engine.dispose()
        db.engine = create_engine(url, connect_args={"options": "-c timezone=Asia/Shanghai"})
        db.SessionLocal.configure(bind=db.engine)
        try:
            yield url
        finally:
            db.engine.dispose()
            if previous is None:
                os.environ.pop("BL_DATABASE_URL", None)
            else:
                os.environ["BL_DATABASE_URL"] = previous


@pytest.fixture
def db_session(test_database):
    from bianliang import db

    with db.engine.connect() as connection:
        outer = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False) as session:
            yield session
        outer.rollback()


@pytest.fixture
def client(db_session):
    from bianliang.db import get_session
    from bianliang.main import app

    app.dependency_overrides[get_session] = lambda: db_session
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def s3_trip(client):
    from tests.test_workspace import create_trip

    return create_trip(client)


@pytest.fixture
def legacy_data(tmp_path):
    sqlite_path = tmp_path / "legacy.sqlite3"
    media_path = tmp_path / "media"
    media_path.mkdir()
    common = {"planning_status": "reference", "validation_status": "unverified", "verification_method": "None",
              "verified_at": None, "reviewer": "", "rights_status": "internal_only", "is_demo": False,
              "business_status": "active", "source_ids": ["src"], "effective_from": None,
              "effective_to": None, "observed_at": None, "planning_note": "仅供参考", "version": 2}
    records = []

    def add(kind, fact_id, **fields):
        record = {**common, "kind": kind, "fact_id": fact_id, **fields}
        records.append(record)
        return record

    source = add("source", "src", name="测试来源", source_type="other", url="None", source_ids=[], version=3)
    add("place", "p1", name="测试园", place_type="scenic", aliases=["Garden", "百分%园", "under_score"],
        latitude=0, longitude=0, description="景" * 130, business_hours="每日 09:00–18:00，节假日以公告为准",
        price_band="unknown", extra_legacy_field={"retain": "None"})
    add("place", "child", name="园内区", place_type="poi", parent_place_id="p1")
    add("place", "stage", name="测试舞台", place_type="stage", parent_place_id="child")
    add("place", "gate", name="测试入口", place_type="entrance", parent_place_id="p1")
    add("place", "restaurant", name="测试店", place_type="restaurant", aliases=["EatHub"])
    add("place", "orphan", name="缺关联景点", place_type="scenic", parent_place_id="missing_parent", source_ids=["src", "missing_source"])
    add("place", "retired", name="旧景点", place_type="scenic", superseded_by="p1", planning_status="candidate", business_status="cancelled")
    add("place", "night", name="测试夜游", place_type="night_visit")
    add("entrance", "ent", place_id="p1", entrance_place_id="gate", direction="both")
    add("highlight", "hi", place_id="p1", name="测试看点", category="建筑", description="看点原文", sort_order=1)
    add("facility", "fac", place_id="p1", name="休息处", category="rest")
    add("program", "pr1", place_id="stage", name="测试节目", aliases=["StageMagic"], business_status="cancelled", schedule_text="09:00;14:00")
    add("program", "pr2", place_id="missing_program_place", name="地点未知的节目", schedule_text="10:00")
    add("show_session", "s_late", program_id="pr1", stage_place_id="missing_stage", business_date="2026-11-17", starts_at="2026-11-17T06:00:00+00:00")
    add("show_session", "s_early", program_id="pr1", stage_place_id="stage", business_date="2026-11-17", starts_at="2026-11-17T09:00:00+08:00")
    add("show_session", "s_next", program_id="pr1", business_date="2026-11-18", starts_at="2026-11-18T10:00:00+08:00")
    add("show_session", "s_missing_program", program_id="missing_program", business_date="2026-11-17", starts_at="2026-11-17T09:00:00+08:00")
    add("show_session", "s_missing_start", program_id="pr1", business_date="2026-11-17", starts_at=None)
    add("food", "f1", name="糖糕", aliases=["SweetCake"], description=None)
    add("vendor", "v1", place_id="restaurant", spiciness="None", business_hours="10:00–20:00", price_band="unknown", meal_periods=["午餐"], taste_tags=["咸鲜"])
    add("supply", "supply", food_id="f1", vendor_id="v1", evidence_note="参考供应关系，不保证当天供应")
    add("supply", "supply_missing_vendor", food_id="f1", vendor_id="missing_vendor")
    add("supply", "supply_missing_food", food_id="missing_food", vendor_id="v1")
    add("open_rule", "r1", place_id="p1", business_date="2026-11-17", opens_at="2026-11-17T09:00:00+08:00",
        closes_at="2026-11-17T18:00:00+08:00", reentry="unknown", reservation=None, ticket_required="None")
    add("open_rule", "r_undated", place_id="p1", business_date=None, raw_text="普通描述，不代表每天有效")
    with sqlite3.connect(sqlite_path) as conn:
        conn.executescript("""
            CREATE TABLE city_facts (kind TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
                record_json TEXT NOT NULL, PRIMARY KEY(kind,id));
            CREATE TABLE city_fact_revisions (kind TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
                record_json TEXT NOT NULL, imported_at TEXT NOT NULL, PRIMARY KEY(kind,id,version));
            CREATE TABLE city_object_bindings (kind TEXT NOT NULL, object_id TEXT NOT NULL, fact_kind TEXT NOT NULL,
                fact_id TEXT NOT NULL, PRIMARY KEY(kind,object_id));
            CREATE TABLE scenic (id TEXT PRIMARY KEY, content TEXT NOT NULL);
            CREATE TABLE networks (scenic_id TEXT PRIMARY KEY REFERENCES scenic(id), geojson TEXT NOT NULL);
        """)
        for record in records:
            conn.execute("INSERT INTO city_facts VALUES (?,?,?,?)", (record["kind"], record["fact_id"], record["version"], json.dumps(record, ensure_ascii=False)))
        for version in (1, 2):
            snapshot = {**source, "version": version, "name": f"历史来源{version}"}
            conn.execute("INSERT INTO city_fact_revisions VALUES (?,?,?,?,?)", ("source", "src", version, json.dumps(snapshot), "2026-10-01T08:00:00+08:00"))
        conn.executemany("INSERT INTO city_object_bindings VALUES (?,?,?,?)", [
            ("scenic", "legacy_park", "place", "p1"), ("amap_poi", "legacy_poi", "place", "p1"),
            ("food", "legacy_food", "food", "f1"),
        ])
        for scenic_id, content in (("legacy_park", {"name": "旧园名"}), ("unnamed", {})):
            conn.execute("INSERT INTO scenic VALUES (?,?)", (scenic_id, json.dumps(content)))
            conn.execute("INSERT INTO networks VALUES (?,?)", (scenic_id, json.dumps({"type": "FeatureCollection", "features": [], "custom": "retained"})))
    (media_path / "scenicMedia.generated.json").write_text(json.dumps({"records": [
        {"mediaId": "m1", "placeId": "p1", "path": "/missing-image.jpg", "title": "封面", "source": "测试来源"},
        {"mediaId": "m2", "placeId": "unmatched_legacy_id", "scenicId": "legacy_park", "url": "/another-missing.jpg"},
        {"mediaId": "m3", "placeId": "no_target", "url": "/unmatched.jpg"},
    ]}), encoding="utf-8")
    (media_path / "scenicVideoAssets.generated.json").write_text(json.dumps({"records": [
        {"mediaId": "m4", "programId": "pr1", "url": "/missing-video.mp4"},
    ]}), encoding="utf-8")
    return sqlite_path, media_path, records


@pytest.fixture
def imported_data(db_session, legacy_data):
    from bianliang.content.legacy_import import import_legacy

    path, media, records = legacy_data
    report = import_legacy(path, media, apply=True, session=db_session)
    return report


@pytest.fixture
def planning_catalog(db_session):
    from tests.planning_helpers import PlanningCatalog

    return PlanningCatalog(db_session).seed()


@pytest.fixture
def planning_sessions(db_session, planning_catalog):
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=db_session.get_bind(), expire_on_commit=False, join_transaction_mode="create_savepoint")


@pytest.fixture
def planning_database(database_factory):
    from sqlalchemy.orm import sessionmaker
    from tests.planning_helpers import PlanningCatalog

    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "head"], url)
        engine = create_engine(url, connect_args={"options": "-c timezone=Asia/Shanghai"})
        sessions = sessionmaker(engine, expire_on_commit=False)
        try:
            with sessions.begin() as session:
                PlanningCatalog(session).seed()
            yield sessions
        finally:
            engine.dispose()
