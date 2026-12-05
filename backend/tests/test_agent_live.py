"""Optional real-Claude integration check with entirely synthetic data (D-95). Skipped unless both ANTHROPIC_API_KEY
and MDA_AGENT_LIVE=1 are set; never part of the normal suite, never reads the database, never changes MDA_AGENT_MODE.

Run:  MDA_AGENT_LIVE=1 ANTHROPIC_API_KEY=... python -m pytest tests/test_agent_live.py -p no:warnings

Everything below is invented: short ids, facts, guidance and circumstances. No real volunteer is involved. Note that in
real use, short ids are not anonymization of free text: guidance and circumstances written by managers can still
contain identifying words, which is why the real-data decision is still open."""
import os

import pytest

from app.agent.llm import ClaudeLLM
from app.agent.selection import outcome_of, run_selection, validate_answer
from app.core.config import get_settings

pytestmark = pytest.mark.skipif(not (os.environ.get("ANTHROPIC_API_KEY") and os.environ.get("MDA_AGENT_LIVE") == "1"),
                                reason="live Claude check: set ANTHROPIC_API_KEY and MDA_AGENT_LIVE=1")

SYNTHETIC = {
    "date": "2030-01-10", "saturday": False,
    "circumstances": "Ambulance a2 leaves the station at 21:00.",
    "shifts": [{
        "kind": "evening", "trainees_go_to_boarding_order": True,
        "ambulances": [{"key": "a1", "capacity": 3, "free": 3, "operator": None, "operator_from": None, "seated": []},
                       {"key": "a2", "capacity": 2, "free": 2, "operator": None, "operator_from": None, "seated": []}],
        "candidates": ["m1", "m2", "y1", "y2", "y3", "t1", "t2"],
        "boarding_order_existing": [], "trainee_ambulance_order": ["a1", "a2"]}],
    "people": {
        "m1": {"level": "mentor", "last_participation_days_ago": 30, "boarding_only": [], "late_cancellations": [],
               "alerts": [], "registered": {"evening": "self"}, "arrival": {}, "guidance": []},
        "m2": {"level": "mentor", "last_participation_days_ago": 4, "boarding_only": [], "late_cancellations": [],
               "alerts": [], "registered": {"evening": "self"}, "arrival": {}, "guidance": []},
        "y1": {"level": "youth", "last_participation_days_ago": 21, "boarding_only": [], "late_cancellations": [],
               "alerts": [], "registered": {"evening": "self"}, "arrival": {}, "guidance": []},
        "y2": {"level": "youth", "last_participation_days_ago": "unknown", "boarding_only": [],
               "late_cancellations": [], "alerts": ["first_shift"], "registered": {"evening": "self"}, "arrival": {},
               "guidance": []},
        "y3": {"level": "youth", "last_participation_days_ago": 2, "boarding_only": [], "late_cancellations": [],
               "alerts": [], "registered": {"evening": "manager_added"}, "arrival": {"evening": "17:30"},
               "guidance": []},
        "t1": {"level": "trainee", "last_participation_days_ago": 14, "ride_count": 3, "days_since_last_ride": 14,
               "boarding_only": [{"days_ago": 7, "shift": "evening"}], "late_cancellations": [], "alerts": [],
               "registered": {"evening": "self"}, "arrival": {},
               "guidance": [{"ref": "g1", "text": "Prefer an experienced mentor in the same ambulance."}]},
        "t2": {"level": "trainee", "last_participation_days_ago": 6, "ride_count": 9, "days_since_last_ride": 6,
               "boarding_only": [], "late_cancellations": [], "alerts": [], "registered": {"evening": "self"},
               "arrival": {}, "guidance": []},
    },
    "approved_both_shifts": [],
}


def test_real_claude_builds_a_checked_proposal_from_synthetic_data():
    s = get_settings()
    llm = ClaudeLLM(s.agent_model, s.agent_effort)
    result = run_selection(llm, SYNTHETIC)
    assert result.ok, result.errors
    assert validate_answer(SYNTHETIC, result.answer) == []
    out = outcome_of(SYNTHETIC, result.answer)
    seated = out["seated"]["evening"]
    assert len(seated) == 5                                  # 5 places, 7 candidates: every place filled
    print("attempts:", result.attempts, "seated:", seated, "boarding:", out["boarding"])
