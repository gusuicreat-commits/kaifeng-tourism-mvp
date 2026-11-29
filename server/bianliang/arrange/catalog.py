import json
from pathlib import Path
from typing import Literal

from pydantic import Field, TypeAdapter

from bianliang.workspace.schemas import InterestGroup, RequestBody


class StarterItem(RequestBody):
    item_id: str
    group: InterestGroup


class Starter(RequestBody):
    set_id: str
    title: str
    area: str
    duration_class: Literal["2h", "half_day", "day"]
    time_of_day: Literal["daytime", "evening", "any"]
    tags: list[str]
    items: list[StarterItem] = Field(min_length=1)
    reason: str = Field(max_length=40)


def starter_sets():
    return STARTERS


STARTERS = TypeAdapter(list[Starter]).validate_python(json.loads(Path(__file__).with_name("starter_sets.json").read_text()))
