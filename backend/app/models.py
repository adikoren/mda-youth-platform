"""Import every model so metadata is complete (Alembic, tests)."""
from app.accounts.models import (  # noqa: F401
    AuthorityRole,
    AuthSession,
    DayMembership,
    ManagerDayScope,
    User,
    VolunteerLevel,
    VolunteerParticipation,
)
from app.agent.models import ScheduleProposal  # noqa: F401
from app.audit.models import AuditEvent  # noqa: F401
from app.cards.models import CardNote, CardNoteShare  # noqa: F401
from app.core.db import Base  # noqa: F401
from app.days.models import ActivityDay, RegistrationTemplate, Shift, Station  # noqa: F401
from app.notifications.models import OutboxMessage  # noqa: F401
from app.registration.models import (  # noqa: F401
    AvailabilityAttention,
    Invitation,
    ManagerAddedParticipant,
    QueueOrder,
    Registration,
    RegistrationChoice,
)
from app.scheduling.models import (  # noqa: F401
    AmbulanceSlot,
    Assignment,
    ScheduleVersion,
    ShiftAttendance,
    ShiftPairException,
)
from app.mentoring.models import (  # noqa: F401
    MentorAccessExtension,
    MentoringSummary,
    PersonalNote,
    ProgressCorrection,
    Ride,
    RideAssessment,
    RideContributor,
)
