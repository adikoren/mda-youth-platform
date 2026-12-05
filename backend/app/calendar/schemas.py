"""Response contracts for the personal calendar (GET /api/me/calendar, GET /api/me/shifts).

The service returns plain dictionaries; these models document the contract and are used as response models.
Every field is about the viewer's own data. No crew, names, phone numbers or drafts appear here.
"""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Lifecycle = Literal["published", "published_archived", "not_open", "open", "closed_awaiting", "ended_unpublished", "none"]
Personal = Literal["assigned", "registered_pending", "registered_not_assigned", "none", "outcome_unavailable"]
UpcomingStatus = Literal["assigned", "in_progress", "registration_open", "awaiting_assignment"]


class RegistrationOut(BaseModel):
    available: bool
    cancelled_at: datetime | None
    arrival_time: str | None
    is_late: bool


class AssignmentOut(BaseModel):
    ambulance: int


class ShiftOut(BaseModel):
    shift_id: str
    kind: str
    state: Literal["before", "started", "ended"]
    starts_at: datetime
    ends_at: datetime
    arrival_at: datetime
    self_selectable: bool
    can_answer: bool
    can_request: bool
    registration: RegistrationOut | None
    assignment: AssignmentOut | None
    boarding: bool
    can_cancel: bool


class PublicationOut(BaseModel):
    published: bool
    purged: bool
    revision: int | None


class LinksOut(BaseModel):
    register: bool
    schedule: bool
    manage: bool


class DayOut(BaseModel):
    activity_day_id: str
    date: str
    weekday: int
    weekday_name: str
    kind: str
    lifecycle: Lifecycle
    personal: Personal
    publication: PublicationOut
    window: str
    opens_at: datetime
    closes_at: datetime
    links: LinksOut
    shifts: list[ShiftOut]


class CalendarOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    scope: Literal["personal", "all_dates"]
    server_now: datetime
    from_: str = Field(alias="from")
    to: str
    days: list[DayOut]


class UpcomingLinksOut(BaseModel):
    schedule: bool
    register: bool


class UpcomingItemOut(BaseModel):
    shift_id: str
    activity_day_id: str
    date: str
    weekday: int
    weekday_name: str
    shift_kind: str
    status: UpcomingStatus
    starts_at: datetime
    ends_at: datetime
    arrival_at: datetime
    ambulance: int | None
    arrival_time: str | None
    cancellable: bool
    links: UpcomingLinksOut


class UpcomingOut(BaseModel):
    server_now: datetime
    items: list[UpcomingItemOut]
