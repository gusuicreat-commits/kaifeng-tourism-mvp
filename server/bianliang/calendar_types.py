import re
from datetime import date
from typing import Annotated, Any

from pydantic import BeforeValidator, Field


def date_only(value: Any) -> date:
    if type(value) is date:
        return value
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Expected an ISO calendar date")
    return date.fromisoformat(value)


CalendarDate = Annotated[date, BeforeValidator(date_only)]
ClockTime = Annotated[str, Field(strict=True, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
EndTime = Annotated[str, Field(strict=True, pattern=r"^(?:(?:[01][0-9]|2[0-3]):[0-5][0-9]|24:00)$")]
