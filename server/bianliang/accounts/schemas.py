from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr, StringConstraints, field_validator

from bianliang.workspace.schemas import RequestBody


class EmailAddress(RequestBody):
    email: Annotated[str, StringConstraints(max_length=254, pattern=r"^[^\s@\x00-\x1f\x7f]+@[^\s@.\x00-\x1f\x7f]+(?:\.[^\s@.\x00-\x1f\x7f]+)+$")]

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value):
        return value.strip().casefold() if isinstance(value, str) else value


Password = Annotated[SecretStr, Field(min_length=8, max_length=128)]
Token = Annotated[SecretStr, Field(min_length=1, max_length=128)]


class Credentials(EmailAddress):
    password: Annotated[SecretStr, Field(min_length=1, max_length=128)]


class Registration(Credentials):
    password: Password
    agreed: Literal[True]
    agreement_version: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class Redeem(RequestBody):
    token: Token


class ResetPassword(Redeem):
    new_password: Password


class ChangePassword(RequestBody):
    current_password: Password
    new_password: Password


class Reauthenticate(RequestBody):
    current_password: Token


class ConfirmDeletion(RequestBody):
    confirmation_token: Token


class AccountView(BaseModel):
    account_id: UUID
    email: str


class Accepted(BaseModel):
    status: Literal["accepted"] = "accepted"
