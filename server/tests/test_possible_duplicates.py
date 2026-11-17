import json
import sqlite3
import sys

import pytest

from bianliang.content import legacy_import as importer
from bianliang.content import models as m
from tests.test_catalog import get_json


@pytest.fixture
def duplicate_data(legacy_data):
    path, directory, records = legacy_data
    source = next(row for row in records if row["fact_id"] == "src")
    program = next(row for row in records if row["fact_id"] == "pr1")
    food = next(row for row in records if row["fact_id"] == "f1")
    extra = [
        {**source, "fact_id": "src2", "name": "另一个来源"},
        {**program, "fact_id": "duplicate1", "name": "　球幕影院《飞越Ａ》　"},
        {**program, "fact_id": "duplicate2", "name": "球幕影院飞越A", "source_ids": ["src2"]},
        {**program, "fact_id": "other_place", "name": "球幕影院飞越A", "place_id": "p1"},
        {**program, "fact_id": "unknown_place", "name": "球幕影院飞越A", "place_id": None},
        {**program, "fact_id": "different_case", "name": "球幕影院飞越a"},
        {**food, "fact_id": "duplicate_food1", "name": "小笼《灌汤包子》"},
        {**food, "fact_id": "duplicate_food2", "name": "小笼灌汤包子", "source_ids": ["src2"]},
    ]
    with sqlite3.connect(path) as conn:
        conn.executemany("INSERT INTO city_facts VALUES (?,?,?,?)", [
            (row["kind"], row["fact_id"], row["version"], json.dumps(row, ensure_ascii=False)) for row in extra
        ])
    return path, directory


def test_duplicate_report_keeps_sources_locations_and_all_catalog_items(client, db_session, duplicate_data):
    report = importer.import_legacy(*duplicate_data, apply=True, session=db_session)
    assert report["possible_duplicates"] == [
        {"item_type": "food", "normalized_title": "小笼灌汤包子", "place_id": None, "items": [
            {"item_id": "food:duplicate_food1", "source_ids": ["src"]},
            {"item_id": "food:duplicate_food2", "source_ids": ["src2"]},
        ]},
        {"item_type": "program", "normalized_title": "球幕影院飞越A", "place_id": "stage", "items": [
            {"item_id": "program:duplicate1", "source_ids": ["src"]},
            {"item_id": "program:duplicate2", "source_ids": ["src2"]},
        ]},
    ]
    page = get_json(client, "/api/v2/catalog", type="program", q="球幕影院")
    assert page["total"] == 5
    assert {item["item_id"] for item in page["items"]} == {
        "program:duplicate1", "program:duplicate2", "program:other_place",
        "program:unknown_place", "program:different_case",
    }
    assert db_session.get(m.CatalogItem, "program:duplicate1").title == "　球幕影院《飞越Ａ》　"
    assert db_session.get(m.CatalogItem, "program:duplicate2").title == "球幕影院飞越A"
    assert get_json(client, "/api/v2/catalog", type="food", q="小笼")["total"] == 2


def test_cli_prints_possible_duplicate_group_counts(duplicate_data, monkeypatch, capsys):
    path, directory = duplicate_data
    monkeypatch.setattr(sys, "argv", ["legacy_import", "--sqlite", str(path), "--frontend-data", str(directory)])
    importer.main()
    assert "possible_duplicates: 2 groups; by_type: {'food': 1, 'program': 1}" in capsys.readouterr().out
