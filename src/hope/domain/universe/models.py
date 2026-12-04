from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class UniverseVersion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    universe_id: UUID
    version: str
    declared_member_count: int = Field(ge=0)
    pit_certified: bool = False

    @field_validator("version")
    @classmethod
    def require_canonical_version(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("UNIVERSE_VERSION_REQUIRED")
        if value != value.strip():
            raise ValueError("UNIVERSE_VERSION_NOT_CANONICAL")
        return value


class UniverseMember(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    instrument_id: UUID
    valid_from: datetime | None = None
    valid_to: datetime | None = None

    @field_validator("valid_from", "valid_to")
    @classmethod
    def require_aware_interval_time(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("UNIVERSE_MEMBER_TIME_MUST_BE_TIMEZONE_AWARE")
        return value

    @model_validator(mode="after")
    def validate_interval(self) -> "UniverseMember":
        if (
            self.valid_from is not None
            and self.valid_to is not None
            and self.valid_to.astimezone(UTC) <= self.valid_from.astimezone(UTC)
        ):
            raise ValueError("valid_to must be after valid_from")
        return self
