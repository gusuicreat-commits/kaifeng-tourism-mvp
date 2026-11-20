import csv
from io import StringIO
import json
from pathlib import Path

from sqlalchemy import Text

from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.maintenance.models import ContentChange, ContentChangeSet
from bianliang.content.maintenance.records import MODELS, identity


def reject_nonfinite(value):
    raise ValueError("invalid_json_number")


def object_type_for_file(filename):
    stem = Path(filename).stem
    return next((kind for kind, model in MODELS.items() if stem in (kind, model.__tablename__)), None)


def csv_rows(data, kind):
    table = MODELS[kind].__table__
    rows = []
    for row in csv.DictReader(StringIO(data)):
        parsed = {}
        blank_fields = []
        for field, value in row.items():
            if field is None or value is None:
                raise MaintenanceError(422, "invalid_csv")
            if not value.strip():
                blank_fields.append(field)
                parsed[field] = None
            elif value.strip() == "null":
                parsed[field] = None
            elif field in table.c and isinstance(table.c[field].type, Text):
                parsed[field] = value
            else:
                try:
                    parsed[field] = json.loads(value, parse_constant=reject_nonfinite)
                except ValueError:
                    parsed[field] = value
        if parsed.get("operation") == "update":
            for field in blank_fields:
                del parsed[field]
        rows.append(parsed)
    return rows


def parse_file(data, kind, *, csv_format=False):
    if kind not in MODELS:
        raise MaintenanceError(422, "object_type_required")
    try:
        content = data.decode("utf-8-sig")
        document = csv_rows(content, kind) if csv_format else json.loads(content, parse_constant=reject_nonfinite)
    except (ValueError, UnicodeError, csv.Error):
        raise MaintenanceError(422, "invalid_import_file") from None
    if isinstance(document, dict):
        document = document.get("records", document.get("changes"))
    if not isinstance(document, list) or not document or any(not isinstance(row, dict) for row in document):
        raise MaintenanceError(422, "import_records_required")
    return [(kind, row) for row in document]


def create_change_set(session, records, *, title, source_note, created_by="development-maintainer"):
    if not isinstance(title, str) or not title.strip() or not isinstance(source_note, str):
        raise MaintenanceError(422, "invalid_change_set_metadata")
    change_set = ContentChangeSet(title=title, source_note=source_note, created_by=created_by)
    session.add(change_set)
    session.flush()
    for kind, record in records:
        envelope = dict(record)
        operation = envelope.pop("operation", "create")
        base_revision = envelope.pop("base_revision", None)
        if kind not in MODELS or operation not in ("create", "update", "withdraw"):
            raise MaintenanceError(422, "invalid_change_operation")
        if base_revision is not None and (type(base_revision) is not int or base_revision < 1):
            raise MaintenanceError(422, "invalid_base_revision")
        if "payload" in envelope:
            payload = envelope["payload"]
            object_id = envelope.get("object_id")
        else:
            payload, object_id = envelope, None
        if not isinstance(payload, dict):
            raise MaintenanceError(422, "invalid_payload")
        object_id = object_id or identity(kind, payload) or ""
        session.add(ContentChange(change_set_id=change_set.change_set_id, object_type=kind,
                                  object_id=str(object_id), operation=operation, payload=payload,
                                  base_revision=base_revision))
    session.flush()
    return change_set
