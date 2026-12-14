"""
Tests for workflows/job_application_workflow.py.

Two layers:

* Unit tests for nodes/routers/persistence with stub agents.
* ``TestRealGraphIntegration`` — runs the actual compiled LangGraph graph
  (InMemorySaver / real AsyncSqliteSaver) with stub agents to cover edge
  wiring, the gate interrupt pause/resume, deferred-document generation,
  parallel fan-out + join, failure clearing, and legacy checkpoint seeding.
  (Previously every ``ainvoke`` was mocked, so graph wiring had no coverage.)
"""

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select

from models.database import AuthMethod, JobApplication, User, WorkflowSession
from tests.test_api.conftest import _NullSessionLocal
from workflows.job_application_workflow import JobApplicationWorkflow, DEFAULT_WORKFLOW_PREFERENCES
from workflows.state_schema import (
    Agent,
    AgentStatus,
    WorkflowContext,
    WorkflowPhase,
    WorkflowStatus,
    create_initial_state,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

LONG_JOB = (
    "Senior Platform Engineer role requiring Python, distributed systems, "
    "and collaboration across teams. " * 3
)


async def _ensure_user(uid: uuid.UUID) -> None:
    async with _NullSessionLocal() as db:
        existing = await db.execute(select(User).where(User.id == uid))
        if existing.scalar_one_or_none() is None:
            db.add(
                User(
                    id=uid,
                    email=f"wf-unit-{uid.hex[:8]}@example.com",
                    password_hash="$2b$12$placeholder",
                    auth_method=AuthMethod.LOCAL.value,
                    full_name="Unit Test User",
                    profile_completed=True,
                )
            )
            await db.commit()


def _base_state(**overrides) -> Dict[str, Any]:
    state = create_initial_state(
        user_id=str(uuid.uuid4()),
        session_id=str(uuid.uuid4()),
        user_profile={
            "full_name": "Test User",
            "email": "t@example.com",
            "professional_title": "Engineer",
            "years_experience": 5,
            "skills": ["Python"],
            "work_experience": [],
        },
        job_input_data={"input_method": "manual", "job_content": LONG_JOB},
        workflow_preferences=dict(DEFAULT_WORKFLOW_PREFERENCES),
    )
    state.update(overrides)
    return state


def _runtime(user_api_key="test-key"):
    return SimpleNamespace(context=WorkflowContext(user_api_key=user_api_key))


def _good_matching(score=0.85, recommendation="GOOD_MATCH"):
    return {
        "executive_summary": {"recommendation": recommendation},
        "final_scores": {"overall_fit": score},
    }


class _MockAgent:
    """Stub agent: async process() returning a partial update dict."""

    def __init__(self, result_key: str, payload: Dict[str, Any], *, fail: bool = False):
        self.result_key = result_key
        self.payload = payload
        self.fail = fail
        self.seen_ctx_keys = []
        self.calls = 0

    async def process(self, state: Dict[str, Any], ctx=None) -> Dict[str, Any]:
        self.calls += 1
        self.seen_ctx_keys.append(ctx.user_api_key if ctx is not None else None)
        if self.fail:
            raise RuntimeError("agent failed")
        return {self.result_key: self.payload}


def _stub_agents(*, matching=None, fail_key=None):
    payloads = {
        "job_analyzer": ("job_analysis", {"job_title": "Engineer", "company_name": "Acme Corp"}),
        "profile_matching": ("profile_matching", matching if matching is not None else _good_matching()),
        "company_research": ("company_research", {"industry": "Tech"}),
        "resume_advisor": ("resume_recommendations", {"comprehensive_advice": {}}),
        "cover_letter_writer": ("cover_letter", {"content": "Dear team,"}),
    }
    return {
        name: _MockAgent(key, payload, fail=(name == fail_key))
        for name, (key, payload) in payloads.items()
    }


def _wire_stub_agents(wf, agents):
    wf.job_analyzer = agents["job_analyzer"]
    wf.profile_matching = agents["profile_matching"]
    wf.company_research = agents["company_research"]
    wf.resume_advisor = agents["resume_advisor"]
    wf.cover_letter_writer = agents["cover_letter_writer"]
    wf._builder = wf._build_graph_builder()
    return wf


@pytest.fixture
def mock_ws():
    with patch("workflows.job_application_workflow.broadcast_agent_update", AsyncMock()), \
         patch("workflows.job_application_workflow.broadcast_phase_change", AsyncMock()), \
         patch("workflows.job_application_workflow.broadcast_workflow_complete", AsyncMock()), \
         patch("workflows.job_application_workflow.broadcast_workflow_error", AsyncMock()), \
         patch("workflows.job_application_workflow.broadcast_gate_decision", AsyncMock()):
        yield


@pytest.fixture
async def workflow_with_db():
    async with _NullSessionLocal() as db:
        wf = JobApplicationWorkflow(db, checkpointer=InMemorySaver())
        _wire_stub_agents(wf, _stub_agents())
        yield wf, db


@pytest.fixture
def stub_wf():
    """Workflow with stub agents + in-memory checkpointer, no DB."""
    wf = JobApplicationWorkflow(db=None, checkpointer=InMemorySaver())
    _wire_stub_agents(wf, _stub_agents())
    return wf


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------


class TestRoutingFunctions:
    def test_route_after_job_analysis(self):
        wf = JobApplicationWorkflow()
        ok = _base_state(agent_status={"job_analyzer": AgentStatus.COMPLETED})
        bad = _base_state(agent_status={"job_analyzer": AgentStatus.FAILED})
        assert wf._route_after_job_analysis(ok) == [
            "pair_profile_matching",
            "pair_company_research",
        ]
        assert wf._route_after_job_analysis(bad) == "error"

    def test_route_after_profile_matching(self):
        wf = JobApplicationWorkflow()
        ok = _base_state(agent_status={Agent.PROFILE_MATCHING.value: AgentStatus.COMPLETED})
        assert wf._route_after_profile_matching(ok) == "success"
        assert wf._route_after_profile_matching(_base_state()) == "error"

    def test_route_gate_decision(self):
        wf = JobApplicationWorkflow()
        gated = _base_state(workflow_status=WorkflowStatus.AWAITING_CONFIRMATION)
        assert wf._route_gate_decision(gated) == "await_confirmation"
        # Legacy seeded pauses (research not yet run) route to research first.
        assert wf._route_gate_decision(_base_state()) == "research"
        ready = _base_state(
            agent_status={Agent.COMPANY_RESEARCH.value: AgentStatus.COMPLETED}
        )
        assert wf._route_gate_decision(ready) == "offer_documents"

    def test_route_after_company_research(self):
        wf = JobApplicationWorkflow()
        completed = {Agent.COMPANY_RESEARCH.value: AgentStatus.COMPLETED}
        deferred = _base_state(agent_status=completed, workflow_preferences={"auto_generate_documents": False})
        auto = _base_state(agent_status=completed, workflow_preferences={"auto_generate_documents": True})
        fail = _base_state(agent_status={Agent.COMPANY_RESEARCH.value: AgentStatus.FAILED})
        assert wf._route_after_company_research(deferred) == "offer_documents"
        assert wf._route_after_company_research(auto) == ["documents_resume", "documents_cover"]
        assert wf._route_after_company_research(fail) == "error"

    def test_route_after_documents(self):
        wf = JobApplicationWorkflow()
        both = {
            Agent.RESUME_ADVISOR.value: AgentStatus.COMPLETED,
            Agent.COVER_LETTER_WRITER.value: AgentStatus.COMPLETED,
        }
        assert wf._route_after_documents(_base_state(agent_status=both)) == "complete"
        one_failed = dict(both, **{Agent.COVER_LETTER_WRITER.value: AgentStatus.FAILED})
        assert wf._route_after_documents(_base_state(agent_status=one_failed)) == "error"
        assert wf._route_after_documents(_base_state(agent_status={})) == "error"


# ---------------------------------------------------------------------------
# Gate pause node (side effects + status; interrupt itself is in gate_wait)
# ---------------------------------------------------------------------------


class TestGatePauseNode:
    @pytest.mark.asyncio
    async def test_gate_passes_high_match(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        state = _base_state(profile_matching=_good_matching(0.85))
        update = await wf._gate_pause_node(state)
        assert update == {}

    @pytest.mark.asyncio
    async def test_gate_triggers_low_match(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        state = _base_state(profile_matching=_good_matching(0.1, "WEAK_MATCH"))
        update = await wf._gate_pause_node(state)
        assert update == {
            "workflow_status": WorkflowStatus.AWAITING_CONFIRMATION,
            "gate_decision_made": True,
        }

    @pytest.mark.asyncio
    async def test_gate_triggers_on_recommendation_despite_score(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        state = _base_state(profile_matching=_good_matching(0.95, "NOT_RECOMMENDED"))
        update = await wf._gate_pause_node(state)
        assert update["workflow_status"] == WorkflowStatus.AWAITING_CONFIRMATION

    @pytest.mark.asyncio
    async def test_gate_triggers_on_unknown_recommendation(self, workflow_with_db, mock_ws):
        """UNKNOWN (degraded fallback) must pause, never auto-pass the gate."""
        wf, _db = workflow_with_db
        state = _base_state(profile_matching=_good_matching(0.95, "UNKNOWN"))
        update = await wf._gate_pause_node(state)
        assert update["workflow_status"] == WorkflowStatus.AWAITING_CONFIRMATION

    @pytest.mark.asyncio
    async def test_gate_skips_when_no_profile_matching(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        update = await wf._gate_pause_node(_base_state())
        assert update == {}

    @pytest.mark.asyncio
    async def test_gate_non_numeric_fit_defaults_zero(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        state = _base_state(profile_matching=_good_matching("not-a-number"))
        update = await wf._gate_pause_node(state)
        assert update["workflow_status"] == WorkflowStatus.AWAITING_CONFIRMATION


# ---------------------------------------------------------------------------
# Agent node wrapper (partial updates)
# ---------------------------------------------------------------------------


class TestExecuteAgentNode:
    @pytest.mark.asyncio
    async def test_agent_success_returns_partial_update(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        update = await wf._execute_agent_node(
            _base_state(), _runtime(), Agent.JOB_ANALYZER.value, wf.job_analyzer,
            {"phase": WorkflowPhase.JOB_ANALYSIS, "display_name": "Job analysis"},
            result_key="job_analysis",
        )
        assert update["job_analysis"]["job_title"] == "Engineer"
        assert update["agent_status"][Agent.JOB_ANALYZER.value] == AgentStatus.COMPLETED
        assert Agent.JOB_ANALYZER in update["completed_agents"]
        assert update["agent_durations"][Agent.JOB_ANALYZER.value] >= 0
        assert wf.job_analyzer.seen_ctx_keys == ["test-key"]

    @pytest.mark.asyncio
    async def test_agent_failure_returns_failed_update(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        failing = _MockAgent("profile_matching", {}, fail=True)
        update = await wf._execute_agent_node(
            _base_state(), _runtime(), Agent.PROFILE_MATCHING.value, failing,
            {"phase": WorkflowPhase.PROFILE_MATCHING, "display_name": "Profile matching"},
            result_key="profile_matching",
        )
        assert update["agent_status"][Agent.PROFILE_MATCHING.value] == AgentStatus.FAILED
        assert Agent.PROFILE_MATCHING in update["failed_agents"]
        assert update["error_messages"]
        assert "profile_matching" not in update

    @pytest.mark.asyncio
    async def test_uninitialized_agent_returns_failed_update(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        update = await wf._execute_agent_node(
            _base_state(), _runtime(), Agent.JOB_ANALYZER.value, None,
            {"phase": WorkflowPhase.JOB_ANALYSIS, "display_name": "Job analysis"},
            result_key="job_analysis",
        )
        assert update["agent_status"][Agent.JOB_ANALYZER.value] == AgentStatus.FAILED
        assert update["error_messages"]


# ---------------------------------------------------------------------------
# Error handler / documents join / documents offer nodes
# ---------------------------------------------------------------------------


class TestTerminalNodes:
    @pytest.mark.asyncio
    async def test_error_handler_clears_outputs(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        state = _base_state(
            job_analysis={"job_title": "X"},
            company_research={"industry": "Y"},
            profile_matching=_good_matching(),
            resume_recommendations={"comprehensive_advice": {}},
            cover_letter={"content": "hi"},
            error_messages=["boom"],
            completed_agents=[Agent.JOB_ANALYZER],
        )
        update = await wf._error_handler_node(state)
        assert update["workflow_status"] == WorkflowStatus.FAILED
        for key in ("job_analysis", "company_research", "profile_matching", "resume_recommendations", "cover_letter"):
            assert update[key] is None

    @pytest.mark.asyncio
    async def test_documents_join_completes_when_both_done(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        state = _base_state(
            agent_status={
                Agent.RESUME_ADVISOR.value: AgentStatus.COMPLETED,
                Agent.COVER_LETTER_WRITER.value: AgentStatus.COMPLETED,
            },
            profile_matching=_good_matching(),
            resume_recommendations={"comprehensive_advice": {}},
            cover_letter={"content": "hi"},
        )
        update = await wf._documents_join_node(state)
        assert update["workflow_status"] == WorkflowStatus.COMPLETED

    @pytest.mark.asyncio
    async def test_documents_join_defers_to_error_handler_on_failure(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        state = _base_state(
            agent_status={
                Agent.RESUME_ADVISOR.value: AgentStatus.COMPLETED,
                Agent.COVER_LETTER_WRITER.value: AgentStatus.FAILED,
            }
        )
        assert await wf._documents_join_node(state) == {}

    @pytest.mark.asyncio
    async def test_documents_offer_sets_analysis_complete(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        update = await wf._documents_offer_node(_base_state(profile_matching=_good_matching()))
        assert update["workflow_status"] == WorkflowStatus.ANALYSIS_COMPLETE
        assert update["current_phase"] == WorkflowPhase.ANALYSIS_COMPLETE


# ---------------------------------------------------------------------------
# _apply_update (local mirror of the channel reducers, used for DB saves)
# ---------------------------------------------------------------------------


class TestApplyUpdate:
    def test_merges_dict_channels(self):
        state = _base_state(agent_status={"a": AgentStatus.PENDING}, agent_durations={"a": 1.0})
        merged = JobApplicationWorkflow._apply_update(
            state,
            {
                "agent_status": {"b": AgentStatus.COMPLETED},
                "agent_durations": {"b": 2.0},
            },
        )
        assert merged["agent_status"] == {"a": AgentStatus.PENDING, "b": AgentStatus.COMPLETED}
        assert merged["agent_durations"] == {"a": 1.0, "b": 2.0}

    def test_extends_lists_without_duplicates(self):
        state = _base_state(completed_agents=[Agent.JOB_ANALYZER], error_messages=["e1"])
        merged = JobApplicationWorkflow._apply_update(
            state,
            {
                "completed_agents": [Agent.JOB_ANALYZER, Agent.PROFILE_MATCHING],
                "error_messages": ["e2"],
            },
        )
        assert merged["completed_agents"] == [Agent.JOB_ANALYZER, Agent.PROFILE_MATCHING]
        assert merged["error_messages"] == ["e1", "e2"]

    def test_scalar_overwrite(self):
        merged = JobApplicationWorkflow._apply_update(
            _base_state(), {"workflow_status": WorkflowStatus.FAILED}
        )
        assert merged["workflow_status"] == WorkflowStatus.FAILED


# ---------------------------------------------------------------------------
# Duplicate-after-analyzer check + job analyzer node conversion
# ---------------------------------------------------------------------------


def _analyzer_state(uid, session_id, **overrides):
    defaults = {
        "user_id": str(uid),
        "session_id": session_id,
        "agent_status": {Agent.JOB_ANALYZER.value: AgentStatus.COMPLETED},
        "job_analysis": {"job_title": "Engineer", "company_name": "Acme Corp"},
    }
    defaults.update(overrides)
    return _base_state(**defaults)


async def _seed_conflicting_application(db, uid):
    other_session = str(uuid.uuid4())
    db.add(
        WorkflowSession(
            session_id=other_session,
            user_id=uid,
            workflow_status=WorkflowStatus.COMPLETED.value,
            job_input_data={"input_method": "manual"},
            user_data={"full_name": "U"},
        )
    )
    db.add(
        JobApplication(
            id=uuid.uuid4(),
            user_id=uid,
            session_id=other_session,
            job_title="Engineer",
            company_name="Acme Corp",
            status="completed",
        )
    )
    await db.commit()
    return other_session


class TestDuplicateAfterAnalyzer:
    @pytest.mark.asyncio
    async def test_conflict_detected(self, mock_ws):
        uid = uuid.uuid4()
        await _ensure_user(uid)
        async with _NullSessionLocal() as db:
            await _seed_conflicting_application(db, uid)
            wf = JobApplicationWorkflow(db)
            assert await wf._is_duplicate_after_analyzer(_analyzer_state(uid, str(uuid.uuid4()))) is True

    @pytest.mark.asyncio
    async def test_no_conflict_for_new_title(self, mock_ws):
        uid = uuid.uuid4()
        await _ensure_user(uid)
        async with _NullSessionLocal() as db:
            await _seed_conflicting_application(db, uid)
            wf = JobApplicationWorkflow(db)
            state = _analyzer_state(
                uid, str(uuid.uuid4()),
                job_analysis={"job_title": "Brand New Role", "company_name": "Other Co"},
            )
            assert await wf._is_duplicate_after_analyzer(state) is False

    async def test_early_returns(self, mock_ws):
        # No DB session at all.
        assert await JobApplicationWorkflow()._is_duplicate_after_analyzer(_analyzer_state(uuid.uuid4(), "s")) is False

        wf = JobApplicationWorkflow()
        # Analyzer did not complete.
        state = _analyzer_state(uuid.uuid4(), "s", agent_status={})
        assert await wf._is_duplicate_after_analyzer(state) is False
        # Missing job analysis.
        state = _analyzer_state(uuid.uuid4(), "s", job_analysis=None)
        assert await wf._is_duplicate_after_analyzer(state) is False
        # Non-string title/company.
        state = _analyzer_state(uuid.uuid4(), "s", job_analysis={"job_title": 42, "company_name": "Acme"})
        assert await wf._is_duplicate_after_analyzer(state) is False
        # Invalid user id.
        state = _analyzer_state("not-a-uuid", "s")
        assert await wf._is_duplicate_after_analyzer(state) is False

    @pytest.mark.asyncio
    async def test_lookup_exception_is_non_fatal(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        state = _analyzer_state(uuid.uuid4(), str(uuid.uuid4()))
        with patch(
            "workflows.job_application_workflow.find_conflicting_job_application",
            AsyncMock(side_effect=RuntimeError("db down")),
        ):
            assert await wf._is_duplicate_after_analyzer(state) is False

    @pytest.mark.asyncio
    async def test_job_analyzer_node_converts_conflict_to_failure(self, mock_ws):
        uid = uuid.uuid4()
        session_id = str(uuid.uuid4())
        await _ensure_user(uid)
        async with _NullSessionLocal() as db:
            await _seed_conflicting_application(db, uid)
            db.add(
                WorkflowSession(
                    session_id=session_id,
                    user_id=uid,
                    workflow_status=WorkflowStatus.IN_PROGRESS.value,
                    job_input_data={"input_method": "manual"},
                    user_data={"full_name": "U"},
                )
            )
            await db.commit()

            wf = JobApplicationWorkflow(db, checkpointer=InMemorySaver())
            _wire_stub_agents(wf, _stub_agents())
            state = _analyzer_state(uid, session_id)
            update = await wf._job_analyzer_node(state, _runtime())
            assert update["agent_status"][Agent.JOB_ANALYZER.value] == AgentStatus.FAILED
            assert update["job_analysis"] is None
            assert update["analyzer_dedupe_checked"] is True
            assert any("already have an application" in m for m in update["error_messages"])

    @pytest.mark.asyncio
    async def test_job_analyzer_node_success_sets_checked_flag(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        state = _base_state(user_id=str(uuid.uuid4()))
        update = await wf._job_analyzer_node(state, _runtime())
        assert update["agent_status"][Agent.JOB_ANALYZER.value] == AgentStatus.COMPLETED
        assert update["workflow_status"] == WorkflowStatus.IN_PROGRESS
        assert update["analyzer_dedupe_checked"] is True


# ---------------------------------------------------------------------------
# _save_workflow_state / _load_workflow_state
# ---------------------------------------------------------------------------


class TestSaveAndLoadState:
    @pytest.mark.asyncio
    async def test_save_persists_success(self, mock_ws):
        uid = uuid.uuid4()
        session_id = str(uuid.uuid4())
        await _ensure_user(uid)
        async with _NullSessionLocal() as db:
            db.add(WorkflowSession(
                session_id=session_id, user_id=uid,
                workflow_status=WorkflowStatus.IN_PROGRESS.value,
                job_input_data={"input_method": "manual"},
                user_data={"full_name": "U"},
            ))
            db.add(JobApplication(id=uuid.uuid4(), user_id=uid, session_id=session_id, status="processing"))
            await db.commit()

            wf = JobApplicationWorkflow(db)
            state = _base_state(
                user_id=str(uid), session_id=session_id,
                workflow_status=WorkflowStatus.IN_PROGRESS,
                current_phase=WorkflowPhase.JOB_ANALYSIS,
                agent_status={Agent.JOB_ANALYZER.value: AgentStatus.COMPLETED},
                completed_agents=[Agent.JOB_ANALYZER],
                job_analysis={"job_title": "New Role", "company_name": "Fresh Inc"},
            )
            await wf._save_workflow_state(state)
            row = (await db.execute(select(WorkflowSession).where(WorkflowSession.session_id == session_id))).scalar_one()
            assert row.job_analysis["job_title"] == "New Role"

    @pytest.mark.asyncio
    async def test_save_strips_outputs_on_failed(self, mock_ws):
        uid = uuid.uuid4()
        session_id = str(uuid.uuid4())
        await _ensure_user(uid)
        async with _NullSessionLocal() as db:
            db.add(WorkflowSession(
                session_id=session_id, user_id=uid,
                workflow_status=WorkflowStatus.IN_PROGRESS.value,
                job_analysis={"job_title": "Old"},
                job_input_data={"input_method": "manual"},
                user_data={"full_name": "U"},
            ))
            await db.commit()

            wf = JobApplicationWorkflow(db)
            state = _base_state(
                user_id=str(uid), session_id=session_id,
                workflow_status=WorkflowStatus.FAILED,
                current_phase=WorkflowPhase.ERROR,
                job_analysis={"job_title": "Should not persist"},
            )
            await wf._save_workflow_state(state)
            row = (await db.execute(select(WorkflowSession).where(WorkflowSession.session_id == session_id))).scalar_one()
            assert row.job_analysis is None

    @pytest.mark.asyncio
    async def test_save_without_db_is_noop(self, mock_ws):
        await JobApplicationWorkflow()._save_workflow_state(_base_state())

    @pytest.mark.asyncio
    async def test_save_missing_session_row_is_noop(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        await wf._save_workflow_state(_base_state())  # no row → debug log only

    @pytest.mark.asyncio
    async def test_save_tolerates_invalid_processing_end_time(self, mock_ws):
        uid = uuid.uuid4()
        session_id = str(uuid.uuid4())
        await _ensure_user(uid)
        async with _NullSessionLocal() as db:
            db.add(WorkflowSession(
                session_id=session_id, user_id=uid,
                workflow_status=WorkflowStatus.IN_PROGRESS.value,
                job_input_data={"input_method": "manual"},
                user_data={"full_name": "U"},
            ))
            await db.commit()
            wf = JobApplicationWorkflow(db)
            state = _base_state(
                user_id=str(uid), session_id=session_id,
                workflow_status=WorkflowStatus.IN_PROGRESS,
                processing_end_time="not-a-date",
            )
            await wf._save_workflow_state(state)
            db.expire_all()
            row = (await db.execute(select(WorkflowSession).where(WorkflowSession.session_id == session_id))).scalar_one()
            # Save must not crash on an unparseable end time (no longer a
            # stored column — times derive from created_at/updated_at).
            assert row.workflow_status == WorkflowStatus.IN_PROGRESS.value

    @pytest.mark.asyncio
    async def test_save_failure_rolls_back(self, mock_ws):
        wf = JobApplicationWorkflow()
        wf.db = MagicMock()
        wf.db.execute = AsyncMock(side_effect=RuntimeError("db down"))
        wf.db.rollback = AsyncMock()
        await wf._save_workflow_state(_base_state())
        wf.db.rollback.assert_awaited()

    @pytest.mark.asyncio
    async def test_load_from_db(self, mock_ws):
        uid = uuid.uuid4()
        session_id = str(uuid.uuid4())
        await _ensure_user(uid)
        async with _NullSessionLocal() as db:
            db.add(WorkflowSession(
                session_id=session_id, user_id=uid,
                workflow_status=WorkflowStatus.ANALYSIS_COMPLETE.value,
                current_phase=WorkflowPhase.ANALYSIS_COMPLETE.value,
                job_input_data={"input_method": "manual"},
                user_data={"full_name": "U", "application_preferences": {}},
                job_analysis={"job_title": "Loaded"},
            ))
            await db.commit()

            wf = JobApplicationWorkflow(db)
            loaded = await wf._load_workflow_state(session_id)
            assert loaded is not None
            assert loaded["job_analysis"]["job_title"] == "Loaded"
            # The BYOK key is never restored into (checkpointed) state.
            assert "user_api_key" not in loaded

    async def test_load_no_db_or_missing_row(self):
        assert await JobApplicationWorkflow()._load_workflow_state("x") is None
        async with _NullSessionLocal() as db:
            wf = JobApplicationWorkflow(db)
            assert await wf._load_workflow_state(str(uuid.uuid4())) is None


# ---------------------------------------------------------------------------
# Initialize + mocked-graph public methods
# ---------------------------------------------------------------------------


def _fake_graph(final_state=None, *, side_effect=None):
    graph = MagicMock()
    graph.ainvoke = AsyncMock(return_value=final_state, side_effect=side_effect)
    graph.aget_state = AsyncMock(return_value=SimpleNamespace(values={"user_id": "u1"}, next=("gate_wait",)))
    return graph


class TestInitialize:
    @pytest.mark.asyncio
    async def test_initialize_short_circuits_when_built(self):
        wf = JobApplicationWorkflow()
        wf._builder = MagicMock()
        with patch("workflows.job_application_workflow.get_gemini_client", AsyncMock()) as gem:
            await wf.initialize()
            gem.assert_not_called()

    @pytest.mark.asyncio
    async def test_initialize_builds_graph_and_agents(self, mock_ws):
        wf = JobApplicationWorkflow()
        with patch("workflows.job_application_workflow.get_gemini_client", AsyncMock(return_value=MagicMock())), \
             patch("workflows.job_application_workflow.get_redis_client", AsyncMock(return_value=None)):
            await wf.initialize()
        assert wf._builder is not None
        assert wf.job_analyzer is not None
        assert wf.cover_letter_writer is not None

    @pytest.mark.asyncio
    async def test_initialize_gemini_failure_raises(self):
        wf = JobApplicationWorkflow()
        with patch(
            "workflows.job_application_workflow.get_gemini_client",
            AsyncMock(side_effect=RuntimeError("no gemini")),
        ):
            with pytest.raises(RuntimeError, match="Gemini"):
                await wf.initialize()

    @pytest.mark.asyncio
    async def test_initialize_redis_failure_non_critical(self, mock_ws):
        wf = JobApplicationWorkflow()
        with patch("workflows.job_application_workflow.get_gemini_client", AsyncMock(return_value=MagicMock())), \
             patch("workflows.job_application_workflow.get_redis_client", AsyncMock(side_effect=RuntimeError("cache down"))):
            await wf.initialize()
        assert wf._builder is not None


class TestPublicMethodsMockedGraph:
    @pytest.mark.asyncio
    async def test_run_initial_invokes_graph_with_thread_config(self, stub_wf, mock_ws):
        final = _base_state(workflow_status=WorkflowStatus.COMPLETED)
        fake = _fake_graph(final)
        session_id = final["session_id"]
        with patch.object(stub_wf, "initialize", AsyncMock()), \
             patch.object(stub_wf, "_compile_graph", return_value=fake):
            result = await stub_wf.run_initial_workflow(
                session_id=session_id, user_id=final["user_id"], input_method="manual",
                job_input=LONG_JOB, user_data={"full_name": "U", "application_preferences": {}},
                user_api_key="KEY",
            )
        assert result["workflow_status"] == "completed"
        (input_arg, config_arg), kwargs = fake.ainvoke.call_args
        assert config_arg["configurable"]["thread_id"] == session_id
        assert kwargs["context"].user_api_key == "KEY"
        assert "user_api_key" not in input_arg

    @pytest.mark.asyncio
    async def test_run_initial_timeout_raises(self, stub_wf, mock_ws):
        fake = _fake_graph(side_effect=asyncio.TimeoutError())
        with patch.object(stub_wf, "initialize", AsyncMock()), \
             patch.object(stub_wf, "_compile_graph", return_value=fake):
            with pytest.raises(TimeoutError):
                await stub_wf.run_initial_workflow(
                    session_id=str(uuid.uuid4()), user_id=str(uuid.uuid4()), input_method="manual",
                    job_input=LONG_JOB, user_data={"full_name": "U"},
                )

    @pytest.mark.asyncio
    async def test_run_initial_failure_raises(self, stub_wf, mock_ws):
        fake = _fake_graph(side_effect=RuntimeError("graph failed"))
        with patch.object(stub_wf, "initialize", AsyncMock()), \
             patch.object(stub_wf, "_compile_graph", return_value=fake):
            with pytest.raises(RuntimeError, match="graph failed"):
                await stub_wf.run_initial_workflow(
                    session_id=str(uuid.uuid4()), user_id=str(uuid.uuid4()), input_method="manual",
                    job_input=LONG_JOB, user_data={"full_name": "U"},
                )

    @pytest.mark.asyncio
    async def test_run_initial_not_initialized(self, mock_ws):
        wf = JobApplicationWorkflow(checkpointer=InMemorySaver())
        with patch.object(wf, "initialize", AsyncMock()):
            with pytest.raises(ValueError, match="not initialized"):
                await wf.run_initial_workflow(
                    session_id=str(uuid.uuid4()), user_id=str(uuid.uuid4()), input_method="manual",
                    job_input=LONG_JOB, user_data={"full_name": "U"},
                )

    @pytest.mark.asyncio
    async def test_continue_resumes_with_command(self, stub_wf, mock_ws):
        final = _base_state(workflow_status=WorkflowStatus.COMPLETED)
        fake = _fake_graph(final)
        with patch.object(stub_wf, "initialize", AsyncMock()), \
             patch.object(stub_wf, "_compile_graph", return_value=fake):
            result = await stub_wf.continue_workflow_after_gate(final["session_id"], user_api_key="KEY")
        assert result["workflow_status"] == "completed"
        command = fake.ainvoke.call_args[0][0]
        assert isinstance(command, Command)
        assert command.resume is True

    @pytest.mark.asyncio
    async def test_continue_timeout_raises(self, stub_wf, mock_ws):
        fake = _fake_graph(side_effect=asyncio.TimeoutError())
        with patch.object(stub_wf, "initialize", AsyncMock()), \
             patch.object(stub_wf, "_compile_graph", return_value=fake):
            with pytest.raises(TimeoutError):
                await stub_wf.continue_workflow_after_gate(str(uuid.uuid4()))

    @pytest.mark.asyncio
    async def test_resume_failed_skips_failed_snapshot_and_timeout_reraises(self, stub_wf, mock_ws):
        """History scan skips a FAILED-status snapshot; ainvoke timeout re-raises
        (thread retained for a later retry)."""
        sid = str(uuid.uuid4())

        def _snap(status, cp_id):
            return SimpleNamespace(
                values={"agent_status": {}, "workflow_status": status, "user_id": "u1"},
                next=("some_node",),
                config={"configurable": {"thread_id": sid, "checkpoint_id": cp_id}},
            )

        async def _history(_config):
            yield _snap(WorkflowStatus.FAILED, "bad-cp")
            yield _snap(WorkflowStatus.IN_PROGRESS, "good-cp")

        fake = MagicMock()
        fake.aget_state_history = _history
        fake.ainvoke = AsyncMock(side_effect=asyncio.TimeoutError())
        with patch.object(stub_wf, "initialize", AsyncMock()), \
             patch.object(stub_wf, "_compile_graph", return_value=fake):
            with pytest.raises(TimeoutError):
                await stub_wf.resume_failed_workflow(sid)
        called_config = fake.ainvoke.call_args[0][1]
        assert called_config["configurable"]["checkpoint_id"] == "good-cp"

    @pytest.mark.asyncio
    async def test_run_document_generation_timeout_reraises(self, stub_wf, mock_ws):
        fake = _fake_graph(side_effect=asyncio.TimeoutError())
        fake.aget_state = AsyncMock(
            return_value=SimpleNamespace(values={"user_id": "u"}, next=("documents_wait",))
        )
        with patch.object(stub_wf, "initialize", AsyncMock()), \
             patch.object(stub_wf, "_compile_graph", return_value=fake):
            with pytest.raises(TimeoutError):
                await stub_wf.run_document_generation(str(uuid.uuid4()))

    @pytest.mark.asyncio
    async def test_run_document_generation_wrong_pause_raises(self, stub_wf, mock_ws):
        fake = _fake_graph(_base_state())
        fake.aget_state = AsyncMock(return_value=SimpleNamespace(values={"user_id": "u"}, next=("gate_wait",)))
        with patch.object(stub_wf, "initialize", AsyncMock()), \
             patch.object(stub_wf, "_compile_graph", return_value=fake):
            with pytest.raises(ValueError, match="not paused"):
                await stub_wf.run_document_generation(str(uuid.uuid4()))


class TestStateToDict:
    def test_serializes_enums(self, mock_ws):
        wf = JobApplicationWorkflow()
        state = _base_state(
            workflow_status=WorkflowStatus.COMPLETED,
            current_phase=WorkflowPhase.COMPLETED,
            current_agent=Agent.JOB_ANALYZER,
            agent_status={Agent.JOB_ANALYZER.value: AgentStatus.COMPLETED},
            completed_agents=[Agent.JOB_ANALYZER],
            job_analysis={"job_title": "Dev"},
            company_research={"industry": "Tech"},
            cover_letter={"content": "Hello"},
            resume_recommendations={"comprehensive_advice": {}},
        )
        d = wf._state_to_dict(state)
        assert d["workflow_status"] == "completed"
        assert d["job_analysis"]["job_title"] == "Dev"


class TestGetInitializedWorkflow:
    @pytest.mark.asyncio
    async def test_fresh_instance_per_call(self, mock_ws):
        """No shared singleton: each call returns its own initialized
        instance so concurrent background tasks never share ``.db``."""
        from workflows import job_application_workflow as jaw

        with patch.object(JobApplicationWorkflow, "initialize", AsyncMock()):
            w1 = await jaw.get_initialized_workflow()
            w2 = await jaw.get_initialized_workflow()
            assert w1 is not w2

    @pytest.mark.asyncio
    async def test_db_passed_through(self, mock_ws):
        from workflows import job_application_workflow as jaw

        sentinel_db = MagicMock()
        with patch.object(JobApplicationWorkflow, "initialize", AsyncMock()):
            result = await jaw.get_initialized_workflow(sentinel_db)
            assert result.db is sentinel_db


# ---------------------------------------------------------------------------
# Real-graph integration (compiled graph + checkpointer + stub agents)
# ---------------------------------------------------------------------------


def _auto_user_data():
    return {"full_name": "U", "application_preferences": {"auto_generate_documents": True}}


def _deferred_user_data():
    return {"full_name": "U", "application_preferences": {"auto_generate_documents": False}}


class TestRealGraphIntegration:
    @pytest.mark.asyncio
    async def test_happy_path_completes_with_all_outputs(self, stub_wf, mock_ws):
        session_id = str(uuid.uuid4())
        result = await stub_wf.run_initial_workflow(
            session_id, str(uuid.uuid4()), "manual", LONG_JOB, _auto_user_data(), user_api_key="KEY"
        )
        assert result["workflow_status"] == "completed"
        for key in ("job_analysis", "profile_matching", "company_research", "resume_recommendations", "cover_letter"):
            assert result[key], key
        # Parallel branches merged via reducers: all five agents completed.
        assert set(result["completed_agents"]) == {a.value for a in Agent}
        assert all(result["agent_status"][a.value] == "completed" for a in Agent)

    @pytest.mark.asyncio
    async def test_gate_pauses_then_resume_completes(self, mock_ws):
        wf = JobApplicationWorkflow(checkpointer=InMemorySaver())
        agents = _stub_agents(matching=_good_matching(0.1, "WEAK_MATCH"))
        _wire_stub_agents(wf, agents)
        session_id = str(uuid.uuid4())

        paused = await wf.run_initial_workflow(
            session_id, str(uuid.uuid4()), "manual", LONG_JOB, _auto_user_data(), user_api_key="KEY"
        )
        assert paused["workflow_status"] == "awaiting_confirmation"
        assert paused["job_analysis"] and paused["profile_matching"]
        # Research runs in parallel with matching, before the gate pauses.
        assert paused["company_research"]
        assert agents["company_research"].calls == 1

        resumed = await wf.continue_workflow_after_gate(session_id, user_api_key="KEY")
        assert resumed["workflow_status"] == "completed"
        assert resumed["company_research"] and resumed["cover_letter"]
        assert agents["company_research"].calls == 1

    @pytest.mark.asyncio
    async def test_gate_approved_deferred_pauses_at_documents_offer(self, mock_ws):
        """Weak match + auto_generate_documents=False: approving the gate
        routes to documents_offer (analysis_complete pause), then deferred
        document generation completes the run."""
        wf = JobApplicationWorkflow(checkpointer=InMemorySaver())
        agents = _stub_agents(matching=_good_matching(0.1, "WEAK_MATCH"))
        _wire_stub_agents(wf, agents)
        session_id = str(uuid.uuid4())

        paused = await wf.run_initial_workflow(
            session_id, str(uuid.uuid4()), "manual", LONG_JOB, _deferred_user_data(), user_api_key="KEY"
        )
        assert paused["workflow_status"] == "awaiting_confirmation"
        assert agents["company_research"].calls == 1

        resumed = await wf.continue_workflow_after_gate(session_id, user_api_key="KEY")
        assert resumed["workflow_status"] == "analysis_complete"
        assert resumed["company_research"]
        assert resumed["resume_recommendations"] is None and resumed["cover_letter"] is None

        done = await wf.run_document_generation(session_id, user_api_key="KEY")
        assert done["workflow_status"] == "completed"
        assert done["resume_recommendations"] and done["cover_letter"]

    @pytest.mark.asyncio
    async def test_gate_resume_false_stays_awaiting(self, mock_ws):
        wf = JobApplicationWorkflow(checkpointer=InMemorySaver())
        agents = _stub_agents(matching=_good_matching(0.1, "WEAK_MATCH"))
        _wire_stub_agents(wf, agents)
        session_id = str(uuid.uuid4())
        config = {"configurable": {"thread_id": session_id}}
        graph = wf._compile_graph(wf._checkpointer)

        state = _base_state(session_id=session_id, workflow_preferences=dict(DEFAULT_WORKFLOW_PREFERENCES))
        first = await graph.ainvoke(state, config, context=WorkflowContext(user_api_key="K"))
        assert "__interrupt__" in first

        second = await graph.ainvoke(Command(resume=False), config, context=WorkflowContext(user_api_key="K"))
        assert second["workflow_status"] == WorkflowStatus.AWAITING_CONFIRMATION
        # Research already ran in parallel before the pause; resume=False adds no calls.
        assert agents["company_research"].calls == 1

    @pytest.mark.asyncio
    async def test_deferred_documents_pause_then_generate(self, stub_wf, mock_ws):
        session_id = str(uuid.uuid4())
        paused = await stub_wf.run_initial_workflow(
            session_id, str(uuid.uuid4()), "manual", LONG_JOB, _deferred_user_data(), user_api_key="KEY"
        )
        assert paused["workflow_status"] == "analysis_complete"
        assert paused["company_research"]
        assert paused["resume_recommendations"] is None and paused["cover_letter"] is None

        done = await stub_wf.run_document_generation(session_id, user_api_key="KEY")
        assert done["workflow_status"] == "completed"
        assert done["resume_recommendations"] and done["cover_letter"]

    @pytest.mark.asyncio
    async def test_matcher_failure_clears_all_outputs(self, mock_ws):
        wf = JobApplicationWorkflow(checkpointer=InMemorySaver())
        _wire_stub_agents(wf, _stub_agents(fail_key="profile_matching"))
        result = await wf.run_initial_workflow(
            str(uuid.uuid4()), str(uuid.uuid4()), "manual", LONG_JOB, _auto_user_data()
        )
        assert result["workflow_status"] == "failed"
        for key in ("job_analysis", "profile_matching", "company_research", "resume_recommendations", "cover_letter"):
            assert result[key] is None, key
        assert result["error_messages"]

    @pytest.mark.asyncio
    async def test_parallel_failure_clears_both_documents(self, mock_ws):
        wf = JobApplicationWorkflow(checkpointer=InMemorySaver())
        _wire_stub_agents(wf, _stub_agents(fail_key="cover_letter_writer"))
        result = await wf.run_initial_workflow(
            str(uuid.uuid4()), str(uuid.uuid4()), "manual", LONG_JOB, _auto_user_data()
        )
        assert result["workflow_status"] == "failed"
        # Resume advisor succeeded but its output must not survive a failed run.
        assert result["resume_recommendations"] is None
        assert result["cover_letter"] is None
        assert result["failed_agents"] == [Agent.COVER_LETTER_WRITER.value]

    @pytest.mark.asyncio
    async def test_byok_key_in_context_never_in_checkpointed_state(self, mock_ws):
        saver = InMemorySaver()
        wf = JobApplicationWorkflow(checkpointer=saver)
        agents = _stub_agents(matching=_good_matching(0.1, "WEAK_MATCH"))
        _wire_stub_agents(wf, agents)
        session_id = str(uuid.uuid4())

        await wf.run_initial_workflow(
            session_id, str(uuid.uuid4()), "manual", LONG_JOB, _auto_user_data(), user_api_key="SUPERSECRET"
        )
        assert agents["job_analyzer"].seen_ctx_keys == ["SUPERSECRET"]

        graph = wf._compile_graph(saver)
        snapshot = await graph.aget_state({"configurable": {"thread_id": session_id}})
        assert "user_api_key" not in snapshot.values
        assert "SUPERSECRET" not in repr(snapshot.values)

    @pytest.mark.asyncio
    async def test_sqlite_checkpointer_survives_new_instance(self, mock_ws, tmp_path):
        data_dir = tmp_path / "data"

        def make_wf():
            wf = JobApplicationWorkflow()  # production saver path
            _wire_stub_agents(wf, _stub_agents(matching=_good_matching(0.1, "WEAK_MATCH")))
            return wf

        session_id = str(uuid.uuid4())
        with patch("workflows.job_application_workflow.get_data_dir", return_value=data_dir):
            wf1 = make_wf()
            paused = await wf1.run_initial_workflow(
                session_id, str(uuid.uuid4()), "manual", LONG_JOB, _auto_user_data()
            )
            assert paused["workflow_status"] == "awaiting_confirmation"
            assert (data_dir / "checkpoints.db").exists()

            # Fresh instance (e.g. after process restart) resumes from disk.
            wf2 = make_wf()
            done = await wf2.continue_workflow_after_gate(session_id)
            assert done["workflow_status"] == "completed"

    @pytest.mark.asyncio
    async def test_terminal_thread_pruned_but_paused_thread_kept(self, mock_ws):
        saver = InMemorySaver()
        wf = JobApplicationWorkflow(checkpointer=saver)
        _wire_stub_agents(wf, _stub_agents(matching=_good_matching(0.1, "WEAK_MATCH")))
        graph = wf._compile_graph(saver)

        gated_id = str(uuid.uuid4())
        await wf.run_initial_workflow(
            gated_id, str(uuid.uuid4()), "manual", LONG_JOB, _auto_user_data()
        )
        snap = await graph.aget_state({"configurable": {"thread_id": gated_id}})
        assert snap.values  # paused at gate → resumable, not pruned

        await wf.continue_workflow_after_gate(gated_id)
        snap = await graph.aget_state({"configurable": {"thread_id": gated_id}})
        assert not snap.values  # terminal → checkpoint thread deleted

    @pytest.mark.asyncio
    async def test_continue_unknown_session_raises(self, stub_wf, mock_ws):
        with pytest.raises(ValueError, match="not found"):
            await stub_wf.continue_workflow_after_gate(str(uuid.uuid4()))

    @pytest.mark.asyncio
    async def test_resume_failed_after_research_failure_completes(self, mock_ws):
        wf = JobApplicationWorkflow(checkpointer=InMemorySaver())
        agents = _stub_agents(fail_key="company_research")
        _wire_stub_agents(wf, agents)
        session_id = str(uuid.uuid4())

        failed = await wf.run_initial_workflow(
            session_id, str(uuid.uuid4()), "manual", LONG_JOB, _auto_user_data(), user_api_key="KEY"
        )
        assert failed["workflow_status"] == "failed"
        for key in ("job_analysis", "profile_matching", "company_research", "resume_recommendations", "cover_letter"):
            assert failed[key] is None, key
        assert agents["job_analyzer"].calls == 1
        assert agents["company_research"].calls == 1

        # Flip the failing agent back on and resume from the checkpoint
        # taken before the profile_matching/company_research super-step.
        agents["company_research"].fail = False
        resumed = await wf.resume_failed_workflow(session_id, user_api_key="KEY")
        assert resumed["workflow_status"] == "completed"
        # Analyzer completed in an earlier super-step: not re-run.
        assert agents["job_analyzer"].calls == 1
        # Research failed in the parallel super-step, so it (and its
        # sibling matcher) re-run on resume.
        assert agents["company_research"].calls == 2
        for key in ("job_analysis", "profile_matching", "company_research", "resume_recommendations", "cover_letter"):
            assert resumed[key], key

    @pytest.mark.asyncio
    async def test_resume_failed_still_failing_returns_failed(self, mock_ws):
        wf = JobApplicationWorkflow(checkpointer=InMemorySaver())
        agents = _stub_agents(fail_key="company_research")
        _wire_stub_agents(wf, agents)
        session_id = str(uuid.uuid4())

        failed = await wf.run_initial_workflow(
            session_id, str(uuid.uuid4()), "manual", LONG_JOB, _auto_user_data(), user_api_key="KEY"
        )
        assert failed["workflow_status"] == "failed"

        resumed = await wf.resume_failed_workflow(session_id, user_api_key="KEY")
        assert resumed["workflow_status"] == "failed"
        for key in ("job_analysis", "profile_matching", "company_research", "resume_recommendations", "cover_letter"):
            assert resumed[key] is None, key
        assert agents["job_analyzer"].calls == 1
        assert agents["company_research"].calls == 2

    @pytest.mark.asyncio
    async def test_resume_failed_no_checkpoint_raises(self, mock_ws):
        wf = JobApplicationWorkflow(checkpointer=InMemorySaver())
        _wire_stub_agents(wf, _stub_agents())
        with pytest.raises(ValueError, match="No resumable checkpoint"):
            await wf.resume_failed_workflow(str(uuid.uuid4()))

    @pytest.mark.asyncio
    async def test_legacy_gate_session_seeded_from_db(self, mock_ws):
        uid = uuid.uuid4()
        session_id = str(uuid.uuid4())
        await _ensure_user(uid)
        async with _NullSessionLocal() as db:
            db.add(WorkflowSession(
                session_id=session_id, user_id=uid,
                workflow_status=WorkflowStatus.AWAITING_CONFIRMATION.value,
                current_phase=WorkflowPhase.PROFILE_MATCHING.value,
                job_input_data={"input_method": "manual", "job_content": LONG_JOB},
                user_data={"full_name": "U", "application_preferences": {"auto_generate_documents": True}},
                job_analysis={"job_title": "Engineer", "company_name": "Acme Corp"},
                profile_matching=_good_matching(0.1, "WEAK_MATCH"),
                agent_status={
                    Agent.JOB_ANALYZER.value: AgentStatus.COMPLETED.value,
                    Agent.PROFILE_MATCHING.value: AgentStatus.COMPLETED.value,
                },
            ))
            await db.commit()

            wf = JobApplicationWorkflow(db, checkpointer=InMemorySaver())
            _wire_stub_agents(wf, _stub_agents())
            result = await wf.continue_workflow_after_gate(session_id, user_api_key="KEY")
            assert result["workflow_status"] == "completed"
            assert result["company_research"] and result["cover_letter"]
            # Analyzer/matcher were not re-run for the seeded session.
            assert wf.job_analyzer.calls == 0 and wf.profile_matching.calls == 0

    @pytest.mark.asyncio
    async def test_legacy_gate_research_failed_routes_to_error(self, mock_ws):
        """Seeded gate pause with company_research FAILED: approving routes
        to the error handler instead of the documents fan-out."""
        uid = uuid.uuid4()
        session_id = str(uuid.uuid4())
        await _ensure_user(uid)
        async with _NullSessionLocal() as db:
            db.add(WorkflowSession(
                session_id=session_id, user_id=uid,
                workflow_status=WorkflowStatus.AWAITING_CONFIRMATION.value,
                current_phase=WorkflowPhase.PROFILE_MATCHING.value,
                job_input_data={"input_method": "manual", "job_content": LONG_JOB},
                user_data={"full_name": "U", "application_preferences": {"auto_generate_documents": True}},
                job_analysis={"job_title": "Engineer", "company_name": "Acme Corp"},
                profile_matching=_good_matching(0.1, "WEAK_MATCH"),
                agent_status={
                    Agent.JOB_ANALYZER.value: AgentStatus.COMPLETED.value,
                    Agent.PROFILE_MATCHING.value: AgentStatus.COMPLETED.value,
                    Agent.COMPANY_RESEARCH.value: AgentStatus.FAILED.value,
                },
            ))
            await db.commit()

            wf = JobApplicationWorkflow(db, checkpointer=InMemorySaver())
            _wire_stub_agents(wf, _stub_agents())
            result = await wf.continue_workflow_after_gate(session_id, user_api_key="KEY")
            assert result["workflow_status"] == "failed"

    @pytest.mark.asyncio
    async def test_legacy_documents_session_seeded_from_db(self, mock_ws):
        uid = uuid.uuid4()
        session_id = str(uuid.uuid4())
        await _ensure_user(uid)
        async with _NullSessionLocal() as db:
            db.add(WorkflowSession(
                session_id=session_id, user_id=uid,
                workflow_status=WorkflowStatus.ANALYSIS_COMPLETE.value,
                current_phase=WorkflowPhase.ANALYSIS_COMPLETE.value,
                job_input_data={"input_method": "manual", "job_content": LONG_JOB},
                user_data={"full_name": "U", "application_preferences": {}},
                job_analysis={"job_title": "Engineer", "company_name": "Acme Corp"},
                profile_matching=_good_matching(0.9),
                company_research={"industry": "Tech"},
                agent_status={
                    Agent.JOB_ANALYZER.value: AgentStatus.COMPLETED.value,
                    Agent.PROFILE_MATCHING.value: AgentStatus.COMPLETED.value,
                    Agent.COMPANY_RESEARCH.value: AgentStatus.COMPLETED.value,
                },
            ))
            await db.commit()

            wf = JobApplicationWorkflow(db, checkpointer=InMemorySaver())
            _wire_stub_agents(wf, _stub_agents())
            result = await wf.run_document_generation(session_id, user_api_key="KEY")
            assert result["workflow_status"] == "completed"
            assert result["resume_recommendations"] and result["cover_letter"]
            assert wf.company_research.calls == 0

    @pytest.mark.asyncio
    async def test_legacy_continue_wrong_status_raises(self, mock_ws):
        uid = uuid.uuid4()
        session_id = str(uuid.uuid4())
        await _ensure_user(uid)
        async with _NullSessionLocal() as db:
            db.add(WorkflowSession(
                session_id=session_id, user_id=uid,
                workflow_status=WorkflowStatus.COMPLETED.value,
                current_phase=WorkflowPhase.COMPLETED.value,
                job_input_data={"input_method": "manual"},
                user_data={"full_name": "U"},
            ))
            await db.commit()
            wf = JobApplicationWorkflow(db, checkpointer=InMemorySaver())
            _wire_stub_agents(wf, _stub_agents())
            with pytest.raises(ValueError, match="cannot be resumed"):
                await wf.continue_workflow_after_gate(session_id)


# ---------------------------------------------------------------------------
# Branch coverage: cleanup, flush failure, duplicate guards, save/load tails
# ---------------------------------------------------------------------------


class TestWorkflowBranchCoverage:
    @pytest.mark.asyncio
    async def test_cleanup_thread_failure_is_swallowed(self):
        wf = JobApplicationWorkflow()
        saver = AsyncMock()
        saver.adelete_thread = AsyncMock(side_effect=RuntimeError("saver down"))
        # Must not raise.
        await wf._cleanup_thread_if_terminal(
            saver, "sess-1", {"workflow_status": WorkflowStatus.COMPLETED}
        )
        saver.adelete_thread.assert_awaited_once()

        saver2 = AsyncMock()
        await wf._cleanup_thread_if_terminal(
            saver2, "sess-2", {"workflow_status": WorkflowStatus.IN_PROGRESS}
        )
        saver2.adelete_thread.assert_not_awaited()

        # FAILED threads are retained so resume_failed_workflow can replay
        # from the last pre-failure checkpoint.
        saver3 = AsyncMock()
        await wf._cleanup_thread_if_terminal(
            saver3, "sess-3", {"workflow_status": WorkflowStatus.FAILED}
        )
        saver3.adelete_thread.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_execute_agent_node_flush_failure_non_fatal(
        self, workflow_with_db, mock_ws
    ):
        wf, _db = workflow_with_db
        with patch.object(
            wf.db, "execute", AsyncMock(side_effect=RuntimeError("flush boom"))
        ):
            update = await wf._execute_agent_node(
                _base_state(),
                _runtime(),
                Agent.JOB_ANALYZER.value,
                wf.job_analyzer,
                {"phase": WorkflowPhase.JOB_ANALYSIS, "display_name": "Job analysis"},
                result_key="job_analysis",
            )
        assert update["agent_status"][Agent.JOB_ANALYZER.value] == AgentStatus.COMPLETED

    @pytest.mark.asyncio
    async def test_resume_advisor_node_delegates(self, workflow_with_db):
        wf, _db = workflow_with_db
        with patch.object(
            wf, "_execute_agent_node", AsyncMock(return_value={"ok": True})
        ) as exec_mock:
            out = await wf._resume_advisor_node(_base_state(), _runtime())
        assert out == {"ok": True}
        kwargs = exec_mock.await_args.kwargs
        assert kwargs["result_key"] == "resume_recommendations"
        assert kwargs["save_state"] is False

    @pytest.mark.asyncio
    async def test_error_handler_no_completed_agents(self, workflow_with_db, mock_ws):
        wf, _db = workflow_with_db
        update = await wf._error_handler_node(_base_state(completed_agents=[]))
        assert update["workflow_status"] == WorkflowStatus.FAILED

    @pytest.mark.asyncio
    async def test_maybe_fail_duplicate_guards(self):
        # No DB at all.
        assert await JobApplicationWorkflow()._is_duplicate_after_analyzer(
            _base_state()
        ) is False

        wf = JobApplicationWorkflow(db=AsyncMock())
        completed_status = {Agent.JOB_ANALYZER.value: AgentStatus.COMPLETED}
        # Analyzer not completed.
        assert await wf._is_duplicate_after_analyzer(_base_state()) is False
        # job_analysis missing.
        state = _base_state(agent_status=completed_status, job_analysis=None)
        assert await wf._is_duplicate_after_analyzer(state) is False
        # Non-string title.
        state = _base_state(
            agent_status=completed_status,
            job_analysis={"job_title": 123, "company_name": "Acme"},
        )
        assert await wf._is_duplicate_after_analyzer(state) is False
        # Malformed user id.
        state = _base_state(
            agent_status=completed_status,
            job_analysis={"job_title": "Eng", "company_name": "Acme"},
            user_id="not-a-uuid",
        )
        assert await wf._is_duplicate_after_analyzer(state) is False

    @pytest.mark.asyncio
    async def test_save_state_early_update_failure_swallowed(self):
        mock_db = AsyncMock()
        result = MagicMock()
        workflow_session = MagicMock()
        result.scalar_one_or_none = MagicMock(return_value=workflow_session)
        mock_db.execute = AsyncMock(return_value=result)
        mock_db.begin_nested = MagicMock(side_effect=RuntimeError("nested boom"))
        mock_db.commit = AsyncMock()
        wf = JobApplicationWorkflow(db=mock_db)
        state = _base_state(
            job_analysis={"job_title": "Engineer", "company_name": "Acme"},
            company_research={"industry": "Tech"},
        )
        await wf._save_workflow_state(state)  # must not raise
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_save_state_rollback_failure_swallowed(self):
        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(side_effect=RuntimeError("select boom"))
        mock_db.rollback = AsyncMock(side_effect=RuntimeError("rollback boom"))
        wf = JobApplicationWorkflow(db=mock_db)
        await wf._save_workflow_state(_base_state())  # must not raise
        mock_db.rollback.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_load_workflow_state_db_error_returns_none(self):
        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(side_effect=RuntimeError("select boom"))
        wf = JobApplicationWorkflow(db=mock_db)
        assert await wf._load_workflow_state("sess-err") is None


class TestDocumentsWaitNode:
    @pytest.mark.asyncio
    async def test_documents_wait_without_generate_goes_to_end(self, workflow_with_db):
        from langgraph.types import Command

        wf, _db = workflow_with_db
        with patch(
            "workflows.job_application_workflow.interrupt", return_value=None
        ):
            result = await wf._documents_wait_node(_base_state())
        assert isinstance(result, Command)
        assert result.goto == "__end__" or str(result.goto) == "__end__"

    @pytest.mark.asyncio
    async def test_documents_wait_with_generate_routes_to_agents(self, workflow_with_db):
        wf, _db = workflow_with_db
        with patch(
            "workflows.job_application_workflow.interrupt",
            return_value={"action": "generate_documents"},
        ):
            result = await wf._documents_wait_node(_base_state())
        assert set(result.goto) == {
            Agent.RESUME_ADVISOR.value,
            Agent.COVER_LETTER_WRITER.value,
        }
