import json
import sqlite3

import pytest
from sqlalchemy import select

from bianliang.content import legacy_import as importer
from bianliang.content import models as m
from tests.test_catalog import get_json


@pytest.fixture
def media_data(legacy_data):
    path, directory, records = legacy_data
    place = next(row for row in records if row["fact_id"] == "p1")
    highlight = next(row for row in records if row["fact_id"] == "hi")
    extra = [
        {**place, "fact_id": "pl_wb_000001", "name": "模板景区", "parent_place_id": "p1"},
        {**place, "fact_id": "pl_wb_000002", "place_type": "poi", "parent_place_id": "stage"},
        {**place, "fact_id": "pl_wb_000003", "name": "内层景区", "parent_place_id": "p1"},
        {**place, "fact_id": "pl_wb_000004", "place_type": "poi", "parent_place_id": "pl_wb_000003"},
        {**highlight, "fact_id": "hl_wb_000001", "place_id": "pl_wb_000001"},
    ]
    with sqlite3.connect(path) as conn:
        conn.executemany("INSERT INTO city_facts VALUES (?,?,?,?)", [
            (row["kind"], row["fact_id"], row["version"], json.dumps(row, ensure_ascii=False)) for row in extra
        ])
    images = [
        {"mediaId": "image-a", "targetTable": "10_places", "placeId": "pl_000001", "url": "/main.jpg",
         "title": "受限封面", "description": "图片说明", "source": "图片来源", "sourcePageUrl": "/source-page",
         "publisher": "发布单位", "author": "拍摄者", "rightsStatus": "public_view_only",
         "publicationStatus": "restricted", "validationStatus": "candidate",
         "usageScope": "仅校内课程演示，不公开传播、不商业使用", "notes": "公开使用前需另行授权", "order": "2"},
        {"mediaId": "image-z", "targetTable": "10_places", "placeId": "pl_000001", "url": "/empty.jpg",
         "title": "None", "description": "", "source": "None", "sourcePageUrl": "None", "publisher": "",
         "author": "None", "rightsStatus": "None", "publicationStatus": "", "validationStatus": "None",
         "usageScope": "None", "notes": "", "order": 2},
        {"mediaId": "null-b", "placeId": "pl_000001", "url": "/b.jpg", "order": "invalid"},
        {"mediaId": "null-a", "placeId": "pl_000001", "url": "/a.jpg", "order": "None"},
        {"mediaId": "null-c", "placeId": "pl_000001", "url": "/c.jpg", "order": ""},
        {"mediaId": "highlight-b", "targetTable": "24_highlights", "placeId": "hl_000001",
         "url": "/highlight.jpg", "rightsStatus": "internal_only", "usageScope": "仅供校内演示", "order": "2"},
        {"mediaId": "highlight-a", "targetTable": "24_highlights", "placeId": "hl_wb_000001",
         "url": "/highlight-first.jpg", "order": "1"},
        {"mediaId": "child", "targetTable": "10_places", "placeId": "pl_000002", "url": "/child.jpg"},
        {"mediaId": "nearest", "targetTable": "10_places", "placeId": "pl_000004", "url": "/nearest.jpg"},
        {"mediaId": "missing-path", "targetTable": "10_places", "placeId": "pl_000001", "url": "None", "path": ""},
        {"mediaId": "unknown-place", "targetTable": "10_places", "placeId": "pl_009999",
         "scenicId": "legacy_park", "url": "/unknown-place.jpg"},
        {"mediaId": "unknown-highlight", "targetTable": "24_highlights", "placeId": "hl_009999",
         "scenicId": "legacy_park", "url": "/unknown-highlight.jpg"},
        {"mediaId": "no-parent", "targetTable": "10_places", "placeId": "restaurant", "url": "/no-parent.jpg"},
        {"mediaId": "wrong-prefix", "targetTable": "10_places", "placeId": "pL_000001", "url": "/wrong-prefix.jpg"},
        {"mediaId": "wrong-kind", "targetTable": "24_highlights", "placeId": "pl_000001", "url": "/wrong-kind.jpg"},
    ]
    videos = [{"mediaId": "video", "placeId": "pl_000001", "url": "/video.mp4", "title": "节目视频",
               "description": "视频说明", "sourcePageUrl": "/video-source", "publisher": "视频发布者",
               "rightsStatus": "public_view_only", "validationStatus": "candidate", "order": "1"}]
    for filename, entries in (("scenicMedia.generated.json", images), ("scenicVideoAssets.generated.json", videos)):
        (directory / filename).write_text(json.dumps({"records": entries}, ensure_ascii=False), encoding="utf-8")
    return path, directory, records


@pytest.fixture
def media_imported(db_session, media_data):
    return importer.import_legacy(*media_data[:2], apply=True, session=db_session)


def test_template_media_targets_nearest_catalog_parent_and_highlight(db_session, media_imported):
    place = db_session.get(m.CatalogItem, "place:pl_wb_000001")
    assert [media["media_id"] for media in place.media] == ["video", "image-a", "image-z", "null-a", "null-b", "null-c"]
    assert [media["order"] for media in place.media] == [1, 2, 2, None, None, None]
    assert all("attached_via" not in media and "original_target" not in media for media in place.media)
    for item_id, media_id, original in (("place:p1", "child", "pl_000002"),
                                       ("place:pl_wb_000003", "nearest", "pl_000004")):
        media = db_session.get(m.CatalogItem, item_id).media
        assert len(media) == 1 and media[0]["media_id"] == media_id
        assert (media[0]["attached_via"], media[0]["original_target"]) == ("parent_place", original)
    assert db_session.get(m.CatalogItem, "place:pl_wb_000002") is None
    highlight = db_session.get(m.PlaceHighlight, "hl_wb_000001")
    assert [media["media_id"] for media in highlight.media] == ["highlight-a", "highlight-b"]
    assert (media_imported["media"]["read"], media_imported["media"]["attached"], media_imported["media"]["unattached"]) == (16, 10, 6)


def test_complete_media_metadata_survives_cover_and_detail_responses(client, db_session, media_imported):
    expected = {
        "media_id": "image-a", "kind": "image", "path": "/main.jpg", "caption": "受限封面",
        "description": "图片说明", "source": "图片来源", "source_page_url": "/source-page", "publisher": "发布单位",
        "author": "拍摄者", "rights_status": "public_view_only", "publication_status": "restricted",
        "validation_status": "candidate", "usage_scope": "仅校内课程演示，不公开传播、不商业使用",
        "notes": "公开使用前需另行授权", "order": 2,
    }
    assert db_session.get(m.CatalogItem, "place:pl_wb_000001").media[1] == expected
    page = get_json(client, "/api/v2/catalog", type="place")
    cover = next(item["cover"] for item in page["items"] if item["item_id"] == "place:pl_wb_000001")
    assert {key: cover[key] for key in expected} == expected
    detail = get_json(client, "/api/v2/catalog/place:pl_wb_000001")
    assert {key: detail["media"][1][key] for key in expected} == expected
    video = detail["media"][0]
    assert video["kind"] == "video" and video["publisher"] == "视频发布者"
    assert video["description"] == "视频说明" and video["source_page_url"] == "/video-source"
    assert video["source"] is None
    highlight_media = detail["highlights"][0]["media"]
    assert [media["media_id"] for media in highlight_media] == ["highlight-a", "highlight-b"]
    assert highlight_media[1]["usage_scope"] == "仅供校内演示"
    assert highlight_media[1]["rights_status"] == "internal_only"
    parent_detail = get_json(client, "/api/v2/catalog/place:p1")
    assert (parent_detail["media"][0]["attached_via"], parent_detail["media"][0]["original_target"]) == ("parent_place", "pl_000002")


def test_null_media_fields_and_each_unattached_reason(db_session, media_imported):
    media = db_session.get(m.CatalogItem, "place:pl_wb_000001").media[2]
    assert all(media[key] is None for key in (
        "caption", "description", "source", "source_page_url", "publisher", "author", "rights_status",
        "publication_status", "validation_status", "usage_scope", "notes",
    ))
    assert {issue["media_id"]: issue["reason"] for issue in media_imported["media"]["issues"]} == {
        "missing-path": "missing_path", "unknown-place": "unmatched_target", "unknown-highlight": "unmatched_target",
        "no-parent": "unmatched_target", "wrong-prefix": "unmatched_target", "wrong-kind": "unmatched_target",
    }


def test_original_media_ids_take_precedence_over_template_conversion(db_session, media_data):
    path, directory, records = media_data
    original = [
        {**next(row for row in records if row["fact_id"] == "p1"), "fact_id": "pl_000001"},
        {**next(row for row in records if row["fact_id"] == "hi"), "fact_id": "hl_000001", "place_id": "pl_000001"},
    ]
    with sqlite3.connect(path) as conn:
        conn.executemany("INSERT INTO city_facts VALUES (?,?,?,?)", [
            (row["kind"], row["fact_id"], row["version"], json.dumps(row)) for row in original
        ])
    importer.import_legacy(path, directory, apply=True, session=db_session)
    assert db_session.get(m.CatalogItem, "place:pl_000001").media[1]["media_id"] == "image-a"
    assert db_session.get(m.CatalogItem, "place:pl_wb_000001").media == []
    assert db_session.get(m.PlaceHighlight, "hl_000001").media[0]["media_id"] == "highlight-b"
    assert db_session.get(m.PlaceHighlight, "hl_wb_000001").media[0]["media_id"] == "highlight-a"


def test_parent_cycles_are_reported_without_attaching_elsewhere(db_session, media_data):
    path, directory, records = media_data
    child = {**next(row for row in records if row["fact_id"] == "child"), "parent_place_id": "stage"}
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE city_facts SET record_json=? WHERE kind='place' AND id='child'", (json.dumps(child),))
    report = importer.import_legacy(path, directory, apply=True, session=db_session)
    assert {"file": "scenicMedia.generated.json", "media_id": "child", "reason": "unmatched_target"} in report["media"]["issues"]


def test_media_reimport_is_idempotent_for_catalog_and_highlights(db_session, media_data, media_imported):
    before = {(model.__tablename__, row.legacy_id if model is m.PlaceHighlight else row.item_id): row.media
              for model in (m.CatalogItem, m.PlaceHighlight) for row in db_session.scalars(select(model))}
    report = importer.import_legacy(*media_data[:2], apply=True, session=db_session)
    db_session.expire_all()
    after = {(model.__tablename__, row.legacy_id if model is m.PlaceHighlight else row.item_id): row.media
             for model in (m.CatalogItem, m.PlaceHighlight) for row in db_session.scalars(select(model))}
    assert report == media_imported and after == before
