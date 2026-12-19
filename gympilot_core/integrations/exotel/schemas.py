from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator


class ExotelCredentialsInput(BaseModel):
    """Blank secret fields mean "keep the saved value"."""

    exotel_sid: str = Field(default="", max_length=64, pattern=r"^[A-Za-z0-9_-]*$")
    api_key: str = Field(default="", max_length=200)
    api_token: str = Field(default="", max_length=200)
    region: Literal["in", "sg"] = "in"


class ExotelSettingsInput(ExotelCredentialsInput):
    is_enabled: bool = False
    caller_id: str = Field(default="", max_length=20, pattern=r"^\+?[0-9]*$")   # "079-485-02630" is accepted and cleaned to digits
    flow_apps: dict[Literal["en", "hi", "gu"], str] = Field(default_factory=dict)
    default_language: Literal["en", "hi", "gu"] = "hi"
    # Restricted to 9 AM - 9 PM so reminder calls never ring at unsocial hours.
    call_start_hour: int = Field(default=10, ge=9, le=20)
    call_end_hour: int = Field(default=19, ge=10, le=21)
    timezone: str = Field(default="Asia/Kolkata", max_length=64)
    max_calls_per_member_per_day: int = Field(default=1, ge=1, le=3)
    max_retries: int = Field(default=2, ge=0, le=3)

    @field_validator("caller_id", mode="before")
    @classmethod
    def tidy_caller_id(cls, value):
        return "".join(ch for ch in str(value or "") if ch not in " -().") if value is not None else ""

    @field_validator("flow_apps", mode="before")
    @classmethod
    def flow_url_to_id(cls, value):
        """Accept the whole flow URL (.../exoml/start_voice/1414274) as well as the bare number."""
        if isinstance(value, dict):
            return {k: (str(v).strip().rstrip("/").rsplit("/", 1)[-1] if "/" in str(v) else v) for k, v in value.items()}
        return value

    @field_validator("flow_apps")
    @classmethod
    def numeric_app_ids(cls, value):
        cleaned = {lang: app_id.strip() for lang, app_id in value.items() if app_id.strip()}
        if any(not app_id.isdigit() or len(app_id) > 20 for app_id in cleaned.values()):
            raise ValueError("Flow app IDs are the numbers shown in Exotel App Bazaar")
        return cleaned

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value):
        try:
            ZoneInfo(value)
        except Exception:
            raise ValueError("Unknown time zone") from None
        return value

    @model_validator(mode="after")
    def hours_in_order(self):
        if self.call_start_hour >= self.call_end_hour:
            raise ValueError("Calling start hour must be before the end hour")
        return self
