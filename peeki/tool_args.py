"""Validate model-supplied arguments before they touch the camera or database."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Search(Arguments):
    query: str = Field(default="", max_length=500)
    start: str | None = None
    end: str | None = None
    before: str | None = None
    limit: int = Field(default=50, ge=1, le=100)


class Identify(Arguments):
    question: str = Field(min_length=1, max_length=2000)


class CreateWatch(Arguments):
    flash_light: StrictBool = False
    call_me: StrictBool = False
    instruction: str = Field(min_length=1, max_length=2000)
    keywords: list[Annotated[str, Field(max_length=120)]] = Field(
        default_factory=list, max_length=20
    )


class SetWatch(Arguments):
    watch_id: str = Field(max_length=36)
    enabled: StrictBool


class Save(Arguments):
    observation_id: str = Field(max_length=36)


class Forget(Arguments):
    start: str
    end: str


class Camera(Arguments):
    enabled: StrictBool


class Flash(Arguments):
    duration_ms: int = Field(default=300, ge=50, le=500)


class CallOwner(Arguments):
    reason: str = Field(default="", max_length=500)


class RfidTag(Arguments):
    uid: str = Field(pattern=r"^[0-9A-Fa-f]{2,20}$")
    action: Literal["camera", "away", "none"]


MODELS = {
    "search_observations": Search,
    "get_current_view": Identify,
    "create_watch": CreateWatch,
    "list_watches": Arguments,
    "set_watch": SetWatch,
    "save_observation": Save,
    "forget_observations": Forget,
    "set_camera": Camera,
    "get_status": Arguments,
    "flash_light": Flash,
    "set_snapshots": Camera,
    "call_owner": CallOwner,
    "send_digest": Arguments,
    "send_photo": Arguments,
    "set_rfid_tag": RfidTag,
}


def validate(name, arguments):
    if name not in MODELS:
        raise ValueError(f"Unknown tool: {name}")
    try:
        return MODELS[name].model_validate(arguments).model_dump()
    except ValidationError as exc:
        errors = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
        raise ValueError("Invalid tool arguments: " + "; ".join(errors)) from exc
