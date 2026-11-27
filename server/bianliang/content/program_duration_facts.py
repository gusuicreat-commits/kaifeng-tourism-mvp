from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from bianliang.content import models as m
from bianliang.planning.availability import EVIDENCE_KINDS
from bianliang.planning.facts import Facts, json_value


class ShowDurationFacts(Facts):
    def __init__(self, rows: dict):
        super().__init__(rows)
        self.evidence_by_object: dict[str, list[str]] = defaultdict(list)
        for identity, evidence in rows["evidence"].items():
            self.evidence_by_object[evidence["object_id"]].append(identity)

    def find(self, kind, **filters):
        if kind == "evidence" and filters.keys() == {"object_id"}:
            return [self.get(kind, identity) for identity in self.evidence_by_object.get(filters["object_id"], ())]
        return super().find(kind, **filters)


def fact_rows(session: Session, query, identity: str) -> dict:
    return {str(row[identity]): {key: json_value(value) for key, value in row.items()}
            for row in session.execute(query).mappings()}


def load_show_duration_facts(session: Session) -> ShowDurationFacts:
    evidence = select(m.FactEvidence.evidence_id, m.FactEvidence.object_type, m.FactEvidence.object_id,
                      m.FactEvidence.source_id, m.FactEvidence.publish_status).where(
        m.FactEvidence.object_type.in_(EVIDENCE_KINDS["session"]))
    return ShowDurationFacts({
        "program": fact_rows(session, select(m.Program.program_id, m.Program.name, m.Program.stage_name,
                                           m.Program.description, m.Program.publish_status, m.Program.is_demo,
                                           m.Program.business_status, m.Program.planning_status), "program_id"),
        "place": fact_rows(session, select(m.Place.place_id, m.Place.name, m.Place.place_type,
                                         m.Place.publish_status, m.Place.is_demo, m.Place.business_status,
                                         m.Place.planning_status), "place_id"),
        "session": fact_rows(session, select(m.ShowSession.session_id, m.ShowSession.program_id,
                                           m.ShowSession.stage_place_id, m.ShowSession.business_date,
                                           m.ShowSession.starts_at, m.ShowSession.ends_at, m.ShowSession.admission_deadline,
                                           m.ShowSession.publish_status, m.ShowSession.is_demo, m.ShowSession.business_status,
                                           m.ShowSession.effective_from, m.ShowSession.effective_to,
                                           m.ShowSession.planning_status), "session_id"),
        "evidence": fact_rows(session, evidence, "evidence_id"),
        "source": fact_rows(session, select(m.Source.source_id, m.Source.publish_status, m.Source.is_demo,
                                          m.Source.business_status, m.Source.effective_from, m.Source.effective_to,
                                          m.Source.planning_status)
                            .where(m.Source.source_id.in_(evidence.with_only_columns(m.FactEvidence.source_id)
                                   .union(select(m.RegularShowSession.source_id)))), "source_id"),
    })
