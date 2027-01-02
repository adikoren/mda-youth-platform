import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, CheckConstraint, Date, ForeignKey, Index, SmallInteger, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.types import AUTHORITY_ROLES, LEVELS, USER_STATUSES, check_in, tstz, uuid_pk


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint(check_in("status", USER_STATUSES), name="status"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    email: Mapped[str] = mapped_column(String(320), unique=True)  # stored normalized (lower/stripped)
    full_name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(32))
    # NULL for an SSO-registered account: it has no password and signs in only with its provider.
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    requested_weekday: Mapped[int | None] = mapped_column(SmallInteger)  # signup hint only, grants nothing
    # Set when the account switched to Google-only sign-in. A self-service reset is refused while it is set; an admin
    # can send a reset, and a completed reset clears it again.
    password_disabled_at: Mapped[datetime | None] = tstz(nullable=True)
    approved_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = tstz(nullable=True)
    created_at: Mapped[datetime] = tstz()


class AuthSession(Base):
    """Server-side session. Only a SHA-256 hash of the cookie token is stored."""

    __tablename__ = "sessions"

    id: Mapped[uuid.UUID] = uuid_pk()
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = tstz()
    last_activity_at: Mapped[datetime] = tstz()
    revoked_at: Mapped[datetime | None] = tstz(nullable=True)
    # Remember Me: True = up to 30 days from sign-in; False = a short session (see config). expires_at is the absolute end.
    remember: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime | None] = tstz(nullable=True)


class VolunteerLevel(Base):
    """Exactly one current level per user (valid_to IS NULL); history kept for transition dates."""

    __tablename__ = "volunteer_level_history"
    __table_args__ = (
        CheckConstraint(check_in("level", LEVELS), name="level"),
        Index("uq_level_current", "user_id", unique=True, postgresql_where=text("valid_to IS NULL")),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    level: Mapped[str] = mapped_column(String(16))
    valid_from: Mapped[datetime] = tstz()
    valid_to: Mapped[datetime | None] = tstz(nullable=True)
    changed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class AuthorityRole(Base):
    """Stacking authority roles: admin, youth_manager. Day-manager authority is the set of
    current manager_day_scopes rows (see DECISIONS.md D-03)."""

    __tablename__ = "authority_roles"
    __table_args__ = (
        CheckConstraint(check_in("role", AUTHORITY_ROLES), name="role"),
        Index("uq_role_current", "user_id", "role", unique=True, postgresql_where=text("valid_to IS NULL")),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(32))
    valid_from: Mapped[datetime] = tstz()
    valid_to: Mapped[datetime | None] = tstz(nullable=True)
    granted_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    revoked_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class DayMembership(Base):
    """Home day. One current membership per user; history preserved on transfer."""

    __tablename__ = "day_memberships"
    __table_args__ = (
        CheckConstraint("weekday BETWEEN 0 AND 6", name="weekday"),
        Index("uq_membership_current", "user_id", unique=True, postgresql_where=text("valid_to IS NULL")),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    weekday: Mapped[int] = mapped_column(SmallInteger)
    valid_from: Mapped[datetime] = tstz()
    valid_to: Mapped[datetime | None] = tstz(nullable=True)
    changed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class ManagerDayScope(Base):
    __tablename__ = "manager_day_scopes"
    __table_args__ = (
        CheckConstraint("weekday BETWEEN 0 AND 6", name="weekday"),
        Index("uq_scope_current", "user_id", "weekday", unique=True, postgresql_where=text("valid_to IS NULL")),
        # One permanent weekday per person, and one permanent Day Manager per weekday (decision 2026-10-17).
        Index("uq_one_permanent_scope_per_user", "user_id", unique=True, postgresql_where=text("valid_to IS NULL")),
        Index("uq_one_permanent_manager_per_weekday", "weekday", unique=True, postgresql_where=text("valid_to IS NULL")),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    weekday: Mapped[int] = mapped_column(SmallInteger)
    valid_from: Mapped[datetime] = tstz()
    valid_to: Mapped[datetime | None] = tstz(nullable=True)
    granted_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    revoked_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class TemporaryDayManagerAppointment(Base):
    """A manual, time-limited appointment of a mentor to manage one weekday (decision of 2026-10-17). Separate from
    the permanent Day Manager scope and from the volunteer's base role, home day and permanent appointment.
    Valid only while starts_at <= now < ends_at and not revoked. Rows are kept as history (never deleted).
    Overlaps for the same weekday are refused by the service (per-weekday lock), not by a uniqueness constraint."""

    __tablename__ = "temporary_day_manager_appointments"
    __table_args__ = (
        CheckConstraint("weekday BETWEEN 0 AND 6", name="weekday"),
        CheckConstraint("ends_at > starts_at", name="interval"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    weekday: Mapped[int] = mapped_column(SmallInteger)
    starts_at: Mapped[datetime] = tstz()
    ends_at: Mapped[datetime] = tstz()
    created_at: Mapped[datetime] = tstz()
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime | None] = tstz(nullable=True)
    updated_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    revoked_at: Mapped[datetime | None] = tstz(nullable=True)
    revoked_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class PasswordReset(Base):
    """A single-use password-reset token. Only its SHA-256 hash is stored; the token itself is sent by email."""

    __tablename__ = "password_resets"

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = tstz()
    expires_at: Mapped[datetime] = tstz()
    used_at: Mapped[datetime | None] = tstz(nullable=True)


class SsoSignup(Base):
    """A pending SSO registration: the Google identity is verified, the person still has to choose a weekday.
    One row per identity at most (a resume rotates the token and replaces the row's contents). Only a SHA-256 hash
    of the cookie token is stored. The row is deleted when the registration is completed or when it expires."""

    __tablename__ = "sso_signups"
    __table_args__ = (
        UniqueConstraint("provider", "subject", name="uq_sso_signups_identity"),
        Index("ix_sso_signups_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    provider: Mapped[str] = mapped_column(String(16))
    subject: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(320))
    full_name: Mapped[str] = mapped_column(String(120))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = tstz()
    expires_at: Mapped[datetime] = tstz()


class ExternalIdentity(Base):
    """A linked sign-in provider identity. Keyed by the provider's stable subject id, never by email."""

    __tablename__ = "external_identities"
    __table_args__ = (Index("uq_external_identity", "provider", "subject", unique=True),)

    id: Mapped[uuid.UUID] = uuid_pk()
    provider: Mapped[str] = mapped_column(String(16))
    subject: Mapped[str] = mapped_column(String(255))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = tstz()


class OAuthState(Base):
    """One sign-in attempt: state and nonce are stored hashed and are single-use (CSRF and replay protection)."""

    __tablename__ = "oauth_states"

    id: Mapped[uuid.UUID] = uuid_pk()
    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    nonce_hash: Mapped[str] = mapped_column(String(64))
    purpose: Mapped[str] = mapped_column(String(16))  # "login" or "link"
    remember: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # carried to the session on login
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = tstz()
    expires_at: Mapped[datetime] = tstz()
    used_at: Mapped[datetime | None] = tstz(nullable=True)


class GoogleSwitchOffer(Base):
    """An offer, made during a Google sign-in, to turn an existing password account into a Google-only account. Only a
    SHA-256 hash of the cookie token is stored. The offer is single use and expires quickly; it is deleted on decline."""

    __tablename__ = "google_switch_offers"
    __table_args__ = (Index("ix_google_switch_offers_expires_at", "expires_at"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    provider: Mapped[str] = mapped_column(String(16))
    subject: Mapped[str] = mapped_column(String(255))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = tstz()
    expires_at: Mapped[datetime] = tstz()
    used_at: Mapped[datetime | None] = tstz(nullable=True)


class VolunteerParticipation(Base):
    """Long-term professional statistic of a volunteer (D-97): the last confirmed participation that is no longer
    backed by retained attendance rows. One row per volunteer, created when the purge folds a confirmed date in or
    when a manager corrects it. Holds no schedule detail (no shift, crew or ambulance).

    carried_date   = latest attended date folded in from purged attendance, or the corrected value.
    corrected_*    = the latest manual correction (reason required, audited). Attendance confirmed before it never
                     moves the value again, so neither a recalculation nor the purge undoes a correction.
    The effective value is computed in app.scheduling.participation.last_confirmed (the one reader)."""

    __tablename__ = "volunteer_participation"
    __table_args__ = (CheckConstraint("(corrected_at IS NULL) = (correction_reason IS NULL)",
                                      name="correction_has_reason"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    carried_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    corrected_at: Mapped[datetime | None] = tstz(nullable=True)
    corrected_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    correction_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    updated_at: Mapped[datetime] = tstz()
