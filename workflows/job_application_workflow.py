r"""
Main LangGraph workflow orchestrator for RoleMule.

One compiled graph (see ``_build_graph_builder``):

    START -> job_analyzer -> [profile_matching || company_research] -> gate_pause (join)
                                                                           |
                                                                 gate triggered +-> gate_wait (interrupt)
                                                                           |            |
                                                                           +------------+-- resume --> docs fan-out / offer below
                                                                                        \- stays paused (DB: awaiting_confirmation)
    gate continue --auto_generate--> [resume_advisor || cover_letter_writer] -> documents_join
                  \- deferred -----> documents_offer -> documents_wait (interrupt)
                                                                              \- resume --> fan-out above

Any agent failure routes to ``error_handler``, which clears all agent
outputs (no partial results) and marks the workflow failed.

Persistence is split in two, deliberately:

* **Checkpointer** (SQLite) owns graph state between super-steps. It makes
  the two ``interrupt()`` pauses resumable across restarts via
  ``thread_id == session_id``. The BYOK key is *not* in state (see
  ``WorkflowContext``) so checkpoints never contain secrets.
* **``workflow_sessions`` rows** remain the UI/API source of truth (status
  polling, dashboard, application detail). Nodes save merged state there via
  ``_save_workflow_state``; parallel branches skip saving (single shared
  ``AsyncSession`` is not concurrency-safe) and ``documents_join`` saves once.

Legacy sessions paused before this graph existed have no checkpoint; the
resume methods seed one from the DB row (``aupdate_state``) and then resume
through the same interrupt — see ``continue_workflow_after_gate``.
"""

import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from time import perf_counter
from typing import AsyncIterator, Dict, Any, Optional, Tuple
import asyncio

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update

from utils.logging_config import get_structured_logger, session_id_var, set_request_context, clear_request_context, sanitize_log_value
from utils.runtime_secrets import get_data_dir
from api.websocket import (
    broadcast_agent_update,
    broadcast_phase_change,
    broadcast_workflow_complete,
    broadcast_workflow_error,
    broadcast_gate_decision,
)
from workflows.state_schema import (
    NodeName,
    WorkflowState,
    WorkflowContext,
    AgentStatus,
    WorkflowPhase,
    WorkflowStatus,
    Agent,
    create_initial_state,
    get_current_time_string,
    key_to_agent,
)

# Default preferences — used when the user has not configured their own
DEFAULT_WORKFLOW_PREFERENCES: dict = {
    "workflow_gate_threshold": 0.5,
    "auto_generate_documents": False,
}
from agents.job_analyzer import JobAnalyzerAgent
from agents.company_research import CompanyResearchAgent
from agents.profile_matching import ProfileMatchingAgent
from agents.resume_advisor import ResumeAdvisorAgent
from agents.cover_letter_writer import CoverLetterWriterAgent
from utils.llm import get_gemini_client, user_facing_message_from_llm_exception  # noqa: F401  # test-patch alias
from utils.local_kv import get_redis_client
from utils.security import (
    sanitize_job_analysis,
    sanitize_cover_letter,
    sanitize_resume_recommendations,
    sanitize_dict,
)
from config.settings import get_settings
from models.database import WorkflowSession as WorkflowSessionModel, JobApplication as JobApplicationModel
from utils.application_dedupe import find_conflicting_job_application

# =============================================================================
# CONSTANTS
# =============================================================================

# Same user-facing text as POST /workflow/start RES_3002 duplicate response
_DUPLICATE_JOB_USER_MESSAGE = (
    "You already have an application for this job. Open it from your dashboard, "
    "or delete the old one first if you want to start over."
)

# Gate decision threshold for profile matching
MATCH_SCORE_THRESHOLD: float = 0.5  # 50% - below this triggers gate

# Recommendations that trigger gate decision (require user confirmation)
GATE_RECOMMENDATIONS: Tuple[str, ...] = ("NOT_RECOMMENDED", "WEAK_MATCH", "UNKNOWN")

# Hard ceiling for one graph invocation (initial run or one resume leg).
# Per-call LLM timeouts live in the LLM client; this bounds the whole graph.
_WORKFLOW_TOTAL_TIMEOUT_SECONDS = 600  # 10 min

# Agent configuration for generic execution
AGENT_CONFIG: Dict[str, Dict[str, Any]] = {
    "job_analyzer": {
        "phase": WorkflowPhase.JOB_ANALYSIS,
        "display_name": "Job analysis",
    },
    "profile_matching": {
        "phase": WorkflowPhase.PROFILE_MATCHING,
        "display_name": "Profile matching",
    },
    "company_research": {
        "phase": WorkflowPhase.COMPANY_RESEARCH,
        "display_name": "Company research",
    },
    "resume_advisor": {
        "phase": WorkflowPhase.DOCUMENT_GENERATION,
        "display_name": "Resume advisory",
    },
    "cover_letter_writer": {
        "phase": WorkflowPhase.DOCUMENT_GENERATION,
        "display_name": "Cover letter writing",
    },
}

# =============================================================================
# GLOBAL VARIABLES
# =============================================================================

# Initialize loggers
logger: logging.Logger = logging.getLogger(__name__)
structured_logger = get_structured_logger(__name__)

@asynccontextmanager
async def _open_checkpoint_saver() -> AsyncIterator[Any]:
    """Yield an ``AsyncSqliteSaver`` on ``<data_dir>/checkpoints.db``."""
    checkpoint_file = get_data_dir() / "checkpoints.db"
    checkpoint_file.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(checkpoint_file)) as saver:
        await saver.setup()
        yield saver


async def delete_session_checkpoints(session_ids) -> int:
    """Delete checkpoint threads for many sessions in one saver session.

    Best-effort: returns how many deletions were attempted before any
    failure. Used when the owning DB state goes away (account deletion,
    clear-data, application deletion, orphan sweep) so paused-thread
    state — profile snapshot + job content — does not outlive the row.
    """
    ids = [str(s) for s in session_ids if s]
    if not ids:
        return 0
    checkpoint_file = get_data_dir() / "checkpoints.db"
    if not checkpoint_file.exists():
        return 0
    deleted = 0
    try:
        async with _open_checkpoint_saver() as saver:
            for sid in ids:
                # Count only threads that actually existed — callers use
                # the count to decide whether to log progress, and the
                # paused sweep re-selects already-swept rows every cycle.
                tup = await saver.aget_tuple({"configurable": {"thread_id": sid}})
                if tup is None:
                    continue
                await saver.adelete_thread(sid)
                deleted += 1
    except Exception as exc:
        logger.debug('Checkpoint thread deletion skipped: %s', sanitize_log_value(exc), exc_info=True)
    return deleted


async def delete_session_checkpoint(session_id: str) -> bool:
    """Delete one session's LangGraph checkpoint thread (best-effort)."""
    return bool(await delete_session_checkpoints([session_id]))


async def get_session_checkpoint(session_id: str) -> Optional[Dict[str, Any]]:
    """Return the latest checkpoint snapshot for a session, or None.

    Read-only (data export): opens the saver, fetches the current tuple
    for ``thread_id == session_id``, and returns plain fields. Channel
    values may contain non-JSON types — callers serialize with
    ``default=str``.
    """
    checkpoint_file = get_data_dir() / "checkpoints.db"
    if not checkpoint_file.exists():
        return None
    try:
        async with _open_checkpoint_saver() as saver:
            tup = await saver.aget_tuple(
                {"configurable": {"thread_id": str(session_id)}}
            )
        if tup is None or not tup.checkpoint:
            return None
        checkpoint = tup.checkpoint
        return {
            "checkpoint_id": checkpoint.get("id"),
            "timestamp": checkpoint.get("ts"),
            "channel_values": checkpoint.get("channel_values") or {},
        }
    except Exception as exc:
        logger.debug('Checkpoint read skipped: %s', sanitize_log_value(exc), exc_info=True)
        return None


async def sweep_stale_paused_checkpoints(max_age_days: int = 90, limit: int = 100) -> int:
    """Delete checkpoint threads for long-abandoned paused sessions.

    Paused sessions (``awaiting_confirmation`` at the gate,
    ``analysis_complete`` at the deferred-documents interrupt) keep their
    LangGraph thread so the user can resume — but threads whose session
    row has not been updated for ``max_age_days`` are swept. The
    ``workflow_sessions`` row is left untouched: both resume paths detect
    the missing thread (empty snapshot) and re-seed from the DB row via
    ``_seed_thread_from_db``, so a swept pause remains resumable.

    Best-effort for the periodic cleanup loop: never raises; returns the
    number of threads deleted before any failure.

    ``limit`` caps actual deletions per call. Rows are deliberately left
    untouched, so already-swept ids would be re-selected forever and
    starve newer stale rows behind the oldest ``limit``: batches exclude
    attempted ids and keep scanning until ``limit`` threads are deleted
    or no stale rows remain. Each batch is revalidated (still paused,
    still stale) immediately before deletion so a concurrent resume is
    not deleted from under a running ``ainvoke``.
    """
    deleted = 0
    try:
        # Local import: utils.database pulls in app-wide DB setup that this
        # module otherwise avoids at import time.
        from utils.database import get_session

        paused_statuses = [
            WorkflowStatus.AWAITING_CONFIRMATION.value,
            WorkflowStatus.ANALYSIS_COMPLETE.value,
        ]
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
        attempted: list[str] = []
        while deleted < limit and len(attempted) < 5000:
            async with get_session() as db:
                query = (
                    select(WorkflowSessionModel.session_id)
                    .where(
                        WorkflowSessionModel.workflow_status.in_(paused_statuses),
                        WorkflowSessionModel.updated_at < cutoff,
                    )
                    .order_by(WorkflowSessionModel.updated_at.asc())
                    .limit(limit)
                )
                if attempted:
                    query = query.where(
                        WorkflowSessionModel.session_id.not_in(attempted)
                    )
                result = await db.execute(query)
                batch = [str(row[0]) for row in result.all()]
                if not batch:
                    break
                # Revalidate immediately before deletion (TOCTOU guard
                # against a resume racing this sweep).
                recheck = await db.execute(
                    select(WorkflowSessionModel.session_id).where(
                        WorkflowSessionModel.session_id.in_(batch),
                        WorkflowSessionModel.workflow_status.in_(paused_statuses),
                        WorkflowSessionModel.updated_at < cutoff,
                    )
                )
                live_ids = {str(row[0]) for row in recheck.all()}
            attempted.extend(batch)
            stale_ids = [sid for sid in batch if sid in live_ids]
            if stale_ids:
                deleted += await delete_session_checkpoints(stale_ids)
        if deleted:
            logger.info(
                'Swept %s stale paused checkpoint thread(s)',
                sanitize_log_value(deleted),
            )
    except Exception as exc:
        logger.warning(
            'Stale paused checkpoint sweep skipped: %s',
            sanitize_log_value(exc),
            exc_info=True,
        )
    return deleted


# =============================================================================
# WORKFLOW CLASS
# =============================================================================


class JobApplicationWorkflow:
    """
    Main workflow orchestrator for RoleMule.

    Runs the 5-agent pipeline as a single LangGraph graph. The gate after
    profile matching is a real ``interrupt()`` pause: the graph state is
    checkpointed (``thread_id == session_id``) and resumed with
    ``Command(resume=True)`` from ``continue_workflow_after_gate`` — no
    second graph and no manual state reload in the normal path.

    Attributes:
        settings: Application settings configuration
        db: Optional database session for UI-facing state persistence
        job_analyzer / company_research / profile_matching / resume_advisor /
        cover_letter_writer: Agent instances (created in ``initialize``)
    """

    def __init__(
        self,
        db: Optional[AsyncSession] = None,
        checkpointer: Optional[Any] = None,
    ) -> None:
        """
        Initialize the workflow orchestrator.

        Args:
            db: Optional database session for state persistence
            checkpointer: Optional pre-built LangGraph checkpointer. When
                ``None`` (production), each invocation opens an
                ``AsyncSqliteSaver`` backed by ``<data_dir>/checkpoints.db``.
                Tests inject ``InMemorySaver`` here.
        """
        self.settings = get_settings()

        # Uncompiled graph builder (compiled per invocation with the
        # call's checkpointer); built in initialize().
        self._builder: Optional[StateGraph] = None

        # Injected checkpointer (tests) or None → SQLite saver per invoke.
        self._checkpointer = checkpointer

        # Database session (passed in or initialized during initialize)
        self.db: Optional[AsyncSession] = db

        # Agent instances (initialized later)
        self.job_analyzer: Optional[JobAnalyzerAgent] = None
        self.company_research: Optional[CompanyResearchAgent] = None
        self.profile_matching: Optional[ProfileMatchingAgent] = None
        self.resume_advisor: Optional[ResumeAdvisorAgent] = None
        self.cover_letter_writer: Optional[CoverLetterWriterAgent] = None

    async def initialize(self) -> None:
        """
        Initialize all required resources and agents.

        This method sets up all required clients and creates agent instances
        with their dependencies. Must be called before executing any workflows.

        Raises:
            RuntimeError: If critical clients (Gemini) fail to initialize
            Exception: If client initialization fails for any other reason
        """
        if self._builder is not None:
            return  # Already initialized

        # Initialize critical clients - fail fast if they don't work
        try:
            gemini_client = await get_gemini_client()
            logger.info("Gemini client initialized successfully")
        except Exception as e:
            logger.error('Failed to initialize Gemini client: %s', sanitize_log_value(e), exc_info=True)
            raise RuntimeError(
                f"Critical dependency failed: Gemini client initialization failed - {e}"
            )

        # In-process cache warmup (used for caching); failure is non-critical.
        try:
            await get_redis_client()
            logger.info("Cache client initialized successfully")
        except Exception as e:
            logger.warning('Cache client initialization failed (non-critical): %s', sanitize_log_value(e))

        # Initialize agents with clients
        self.job_analyzer = JobAnalyzerAgent(gemini_client=gemini_client)

        self.company_research = CompanyResearchAgent(gemini_client=gemini_client)

        self.profile_matching = ProfileMatchingAgent()

        self.resume_advisor = ResumeAdvisorAgent(gemini_client=gemini_client)

        self.cover_letter_writer = CoverLetterWriterAgent(gemini_client=gemini_client)

        # Build the single graph
        self._builder = self._build_graph_builder()

    # =========================================================================
    # GRAPH CONSTRUCTION / CHECKPOINTER
    # =========================================================================

    def _build_graph_builder(self) -> StateGraph:
        """Build the one application graph (uncompiled).

        Flow: analyzer -> [matcher || research] -> gate_pause (join) ->
        [gate_wait interrupt] -> docs fan-out (parallel) -> documents_join.
        Deferred document generation goes through documents_offer ->
        documents_wait. Both parallel joins (gate_pause, documents_join)
        are unconditional-edge fan-ins whose routers fail the run unless
        every branch completed — routing a failed branch straight to the
        error handler would race the join (probe-verified).
        """
        builder: StateGraph = StateGraph(WorkflowState, context_schema=WorkflowContext)

        builder.add_node(NodeName.JOB_ANALYZER.value, self._job_analyzer_node)
        builder.add_node(NodeName.PROFILE_MATCHING.value, self._profile_matching_node)
        builder.add_node("gate_pause", self._gate_pause_node)
        builder.add_node("gate_wait", self._gate_wait_node)
        builder.add_node(NodeName.COMPANY_RESEARCH.value, self._company_research_node)
        builder.add_node("documents_offer", self._documents_offer_node)
        builder.add_node("documents_wait", self._documents_wait_node)
        builder.add_node(Agent.RESUME_ADVISOR.value, self._resume_advisor_node)
        builder.add_node(Agent.COVER_LETTER_WRITER.value, self._cover_letter_writer_node)
        builder.add_node("documents_join", self._documents_join_node)
        builder.add_node(NodeName.ERROR_HANDLER.value, self._error_handler_node)

        builder.add_edge(START, NodeName.JOB_ANALYZER.value)

        # Job Analyzer -> fan out to Profile Matching + Company Research,
        # or terminal failure. The router returns a *list* of keys so both
        # branches start in the same super-step.
        builder.add_conditional_edges(
            NodeName.JOB_ANALYZER.value,
            self._route_after_job_analysis,
            {
                "pair_profile_matching": NodeName.PROFILE_MATCHING.value,
                "pair_company_research": NodeName.COMPANY_RESEARCH.value,
                "error": NodeName.ERROR_HANDLER.value,
            },
        )

        # Profile Matching + Company Research join at gate_pause (mirrors
        # the documents_join pattern below): unconditional edges in, and
        # _route_gate_decision fails the run unless both branches completed
        # (routing a failed branch directly to error_handler would race
        # the still-running sibling branch into the gate — probe-verified).
        builder.add_edge(NodeName.PROFILE_MATCHING.value, "gate_pause")
        builder.add_edge(NodeName.COMPANY_RESEARCH.value, "gate_pause")

        # Gate Pause -> wait for the user (interrupt), run research for
        # legacy pre-research pauses, fan out to documents, defer documents,
        # or fail terminally. The router returns a *list* of keys to fan
        # out to both doc branches when auto-generating.
        builder.add_conditional_edges(
            "gate_pause",
            self._route_gate_decision,
            {
                "error": NodeName.ERROR_HANDLER.value,
                "research": NodeName.COMPANY_RESEARCH.value,
                "await_confirmation": "gate_wait",
                "documents_resume": Agent.RESUME_ADVISOR.value,
                "documents_cover": Agent.COVER_LETTER_WRITER.value,
                "offer_documents": "documents_offer",
            },
        )
        # gate_wait / documents_wait route via Command(goto=...) — no edges.

        builder.add_edge("documents_offer", "documents_wait")

        # Both document branches join here; success needs both agents.
        builder.add_edge(Agent.RESUME_ADVISOR.value, "documents_join")
        builder.add_edge(Agent.COVER_LETTER_WRITER.value, "documents_join")
        builder.add_conditional_edges(
            "documents_join",
            self._route_after_documents,
            {
                "complete": END,
                "error": NodeName.ERROR_HANDLER.value,
            },
        )

        builder.add_edge(NodeName.ERROR_HANDLER.value, END)

        return builder

    def _compile_graph(self, checkpointer: Any):
        """Compile the builder with the given checkpointer."""
        if self._builder is None:
            raise ValueError("Workflow not initialized")
        return self._builder.compile(checkpointer=checkpointer)

    @asynccontextmanager
    async def _open_checkpointer(self) -> AsyncIterator[Any]:
        """Yield the checkpointer for one invocation.

        Injected saver (tests) is used as-is; production opens (and sets up)
        an ``AsyncSqliteSaver`` on ``<data_dir>/checkpoints.db``.
        """
        if self._checkpointer is not None:
            yield self._checkpointer
            return
        async with _open_checkpoint_saver() as saver:
            yield saver

    # =========================================================================
    # PUBLIC METHODS
    # =========================================================================

    async def run_initial_workflow(
        self,
        session_id: str,
        user_id: str,
        input_method: str,
        job_input: str,
        user_data: Dict[str, Any],
        user_api_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Run the initial workflow from start.

        Args:
            session_id: Workflow session ID (also the checkpointer thread_id)
            user_id: User ID
            input_method: How job was input (url, text, file)
            job_input: The job content
            user_data: User profile data
            user_api_key: Optional user-provided API key (BYOK mode). Passed
                via run context — never written into checkpointed state.

        Returns:
            Final workflow state as dictionary. When the graph pauses at the
            gate or the deferred-documents interrupt, ``workflow_status`` is
            ``awaiting_confirmation`` / ``analysis_complete`` respectively.
        """
        await self.initialize()

        # Set logging context for the entire workflow execution
        context_tokens = set_request_context(
            session_id=session_id,
            user_id=str(user_id) if user_id else None,
        )

        workflow_start = perf_counter()
        safe_session = sanitize_log_value(str(session_id)[:8])
        safe_input_method = sanitize_log_value(str(input_method))
        logger.info('[WORKFLOW] Start  session=%s...  input=%s  byok=%s', sanitize_log_value(safe_session), sanitize_log_value(safe_input_method), sanitize_log_value("yes" if user_api_key else "no"))

        try:
            # Derive workflow preferences from the user's profile data
            workflow_preferences = {
                **DEFAULT_WORKFLOW_PREFERENCES,
                **(user_data.get("application_preferences") or {}),
            }

            # The BYOK key travels in run context only. Strip any copy from
            # the profile dict so it can never land in checkpointed state.
            safe_user_data = {
                k: v for k, v in (user_data or {}).items() if k != "user_api_key"
            }

            # Create initial state
            initial_state: WorkflowState = create_initial_state(
                user_id=user_id,
                session_id=session_id,
                user_profile=safe_user_data,
                job_input_data={
                    "input_method": input_method,
                    "job_content": job_input,  # Agent expects job_content key
                },
                workflow_preferences=workflow_preferences,
                llm_provider=user_data.get("llm_provider"),
            )

            config = {
                "configurable": {"thread_id": str(session_id)},
                "recursion_limit": 25,
            }
            context = WorkflowContext(user_api_key=user_api_key)

            async with self._open_checkpointer() as saver:
                graph = self._compile_graph(saver)
                try:
                    final_state: WorkflowState = await asyncio.wait_for(
                        graph.ainvoke(initial_state, config, context=context),
                        timeout=_WORKFLOW_TOTAL_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    logger.error('Workflow timed out after %ss (session=%s...)', sanitize_log_value(_WORKFLOW_TOTAL_TIMEOUT_SECONDS), sanitize_log_value(safe_session), exc_info=True)
                    await self._delete_thread_quietly(saver, session_id)
                    raise
                except Exception:
                    # The caller marks the DB row FAILED; the checkpoint
                    # thread must not outlive a terminal failure (a later
                    # retry re-seeds from the DB row if ever needed).
                    await self._delete_thread_quietly(saver, session_id)
                    raise
                await self._cleanup_thread_if_terminal(saver, session_id, final_state)

            total_ms = (perf_counter() - workflow_start) * 1000
            durations = final_state.get("agent_durations") or {}
            status = final_state.get("workflow_status")
            status_label = status.value if hasattr(status, "value") else str(status)
            duration_parts = "  ".join(
                f"{k}={v/1000:.1f}s" for k, v in durations.items()
            )
            logger.info('[WORKFLOW] Done  session=%s...  status=%s  total=%.1fs  agents=[%s]', sanitize_log_value(safe_session), sanitize_log_value(status_label), total_ms / 1000, sanitize_log_value(duration_parts))

            return self._state_to_dict(final_state)
        except Exception as exc:
            total_ms = (perf_counter() - workflow_start) * 1000
            logger.error('[WORKFLOW] Failed  session=%s...  after=%.1fs  error=%s', sanitize_log_value(safe_session), total_ms / 1000, sanitize_log_value(str(exc)), exc_info=True)
            raise
        finally:
            # Clear logging context
            clear_request_context(context_tokens)

    async def continue_workflow_after_gate(
        self,
        session_id: str,
        user_api_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Resume a workflow paused at the gate interrupt (user clicked Continue).

        Args:
            session_id: The session ID of the paused workflow
            user_api_key: Optional user-provided API key (BYOK mode)

        Returns:
            Final workflow state as dictionary
        """
        await self.initialize()
        config = {
            "configurable": {"thread_id": str(session_id)},
            "recursion_limit": 25,
        }
        context = WorkflowContext(user_api_key=user_api_key)

        async with self._open_checkpointer() as saver:
            graph = self._compile_graph(saver)
            snapshot = await graph.aget_state(config)

            if not snapshot.values:
                # Legacy session paused before checkpoints existed: seed the
                # thread from the DB row, then run into the interrupt so the
                # resume below is the exact same code path as normal.
                await self._seed_thread_from_db(
                    graph, config, session_id, context,
                    seed_node="gate_pause",
                    expected_statuses=[WorkflowStatus.AWAITING_CONFIRMATION, WorkflowStatus.IN_PROGRESS],
                    seeded_status=WorkflowStatus.AWAITING_CONFIRMATION,
                )

            # Set logging context for the workflow continuation. (user_id is
            # read fresh from the checkpoint/seeded state.)
            state = await graph.aget_state(config)
            user_id = (state.values or {}).get("user_id")
            context_tokens = set_request_context(
                session_id=session_id,
                user_id=str(user_id) if user_id else None,
            )
            try:
                try:
                    final_state: WorkflowState = await asyncio.wait_for(
                        graph.ainvoke(Command(resume=True), config, context=context),
                        timeout=_WORKFLOW_TOTAL_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    logger.error('Continuation workflow timed out after %ss', sanitize_log_value(_WORKFLOW_TOTAL_TIMEOUT_SECONDS), exc_info=True)
                    await self._delete_thread_quietly(saver, session_id)
                    raise
            finally:
                clear_request_context(context_tokens)
            await self._cleanup_thread_if_terminal(saver, session_id, final_state)

        return self._state_to_dict(final_state)

    async def resume_failed_workflow(
        self,
        session_id: str,
        user_api_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Resume a failed workflow from its last pre-failure checkpoint.

        History is scanned newest-first for the first snapshot that is
        safe to replay from: ``next`` is non-empty, ``error_handler`` is
        not in ``next``, no agent status is ``failed``, and the workflow
        status is not ``failed``. Snapshots taken after the failure have
        the failed agent marked FAILED and are skipped. Invoking with
        ``None`` input from that snapshot's ``checkpoint_id`` replays only
        the remaining super-steps — earlier completed agents (in earlier
        super-steps) are not re-run; agents in the same super-step as the
        failed one do re-run.

        Args:
            session_id: The session ID of the failed workflow
            user_api_key: Optional user-provided API key (BYOK mode)

        Returns:
            Final workflow state as dictionary

        Raises:
            ValueError: When no resumable checkpoint exists (e.g. a legacy
                failed session with no checkpoint thread).
        """
        await self.initialize()
        config = {
            "configurable": {"thread_id": str(session_id)},
            "recursion_limit": 25,
        }
        context = WorkflowContext(user_api_key=user_api_key)

        async with self._open_checkpointer() as saver:
            graph = self._compile_graph(saver)

            # aget_state_history yields snapshots newest-first, so the
            # first snapshot matching the criteria is the resumable point.
            target_snapshot = None
            async for snapshot in graph.aget_state_history(config):
                values = snapshot.values or {}
                next_nodes = snapshot.next or ()
                if not next_nodes:
                    continue
                if NodeName.ERROR_HANDLER.value in next_nodes:
                    continue
                agent_statuses = values.get("agent_status") or {}
                if any(
                    (v.value if hasattr(v, "value") else str(v)) == AgentStatus.FAILED.value
                    for v in agent_statuses.values()
                ):
                    continue
                workflow_status = values.get("workflow_status")
                workflow_status_value = (
                    workflow_status.value if hasattr(workflow_status, "value") else str(workflow_status)
                )
                if workflow_status_value == WorkflowStatus.FAILED.value:
                    continue
                target_snapshot = snapshot
                break

            if target_snapshot is None:
                raise ValueError(
                    "No resumable checkpoint found for this workflow. "
                    "Please start a new application."
                )

            checkpoint_id = (target_snapshot.config or {}).get("configurable", {}).get("checkpoint_id")
            resume_config = {
                "configurable": {
                    "thread_id": str(session_id),
                    "checkpoint_id": checkpoint_id,
                },
                "recursion_limit": 25,
            }

            # Set logging context for the workflow resume. (user_id is read
            # fresh from the target checkpoint state.)
            user_id = (target_snapshot.values or {}).get("user_id")
            context_tokens = set_request_context(
                session_id=session_id,
                user_id=str(user_id) if user_id else None,
            )
            try:
                try:
                    final_state: WorkflowState = await asyncio.wait_for(
                        graph.ainvoke(None, resume_config, context=context),
                        timeout=_WORKFLOW_TOTAL_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    # Unlike the gate/documents paths, do NOT delete the
                    # thread here: the checkpoint history remains valid, so
                    # the user can attempt another resume from the same
                    # pre-failure point.
                    logger.error('Failed-workflow resume timed out after %ss', sanitize_log_value(_WORKFLOW_TOTAL_TIMEOUT_SECONDS), exc_info=True)
                    raise
            finally:
                clear_request_context(context_tokens)
            await self._cleanup_thread_if_terminal(saver, session_id, final_state)

        return self._state_to_dict(final_state)

    async def run_document_generation(
        self,
        session_id: str,
        user_api_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Resume at the deferred-documents interrupt.

        Called from the background task triggered by
        POST /api/v1/workflow/generate-documents/{session_id} for sessions
        paused with status ANALYSIS_COMPLETE.

        Args:
            session_id: The session ID paused at the documents interrupt
            user_api_key: Optional decrypted user API key (BYOK)

        Returns:
            Final workflow state as dictionary
        """
        await self.initialize()
        config = {
            "configurable": {"thread_id": str(session_id)},
            "recursion_limit": 25,
        }
        context = WorkflowContext(user_api_key=user_api_key)

        async with self._open_checkpointer() as saver:
            graph = self._compile_graph(saver)
            snapshot = await graph.aget_state(config)

            if not snapshot.values:
                # Legacy ANALYSIS_COMPLETE session: seed from DB, then run
                # into the documents interrupt (same path as continue-after-gate).
                await self._seed_thread_from_db(
                    graph, config, session_id, context,
                    seed_node="documents_offer",
                    expected_statuses=[WorkflowStatus.ANALYSIS_COMPLETE, WorkflowStatus.IN_PROGRESS],
                    seeded_status=WorkflowStatus.ANALYSIS_COMPLETE,
                )
            elif "documents_wait" not in (snapshot.next or ()):
                raise ValueError(
                    f"Documents cannot be generated: workflow is not paused at the documents step (next={snapshot.next})"
                )

            state = await graph.aget_state(config)
            user_id = (state.values or {}).get("user_id")
            context_tokens = set_request_context(
                session_id=session_id,
                user_id=str(user_id) if user_id else None,
            )
            try:
                final_state: WorkflowState = await asyncio.wait_for(
                    graph.ainvoke(Command(resume=True), config, context=context),
                    timeout=_WORKFLOW_TOTAL_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.error('Document generation timed out after %ss', sanitize_log_value(_WORKFLOW_TOTAL_TIMEOUT_SECONDS), exc_info=True)
                await self._delete_thread_quietly(saver, session_id)
                raise
            finally:
                clear_request_context(context_tokens)
            await self._cleanup_thread_if_terminal(saver, session_id, final_state)

        return self._state_to_dict(final_state)

    async def _delete_thread_quietly(self, saver: Any, session_id: str) -> None:
        """Best-effort checkpoint-thread deletion; never raises."""
        try:
            await saver.adelete_thread(str(session_id))
        except Exception as exc:
            logger.debug('Checkpoint thread cleanup skipped: %s', sanitize_log_value(exc), exc_info=True)

    async def _cleanup_thread_if_terminal(
        self, saver: Any, session_id: str, final_state: Dict[str, Any]
    ) -> None:
        """Delete the checkpoint thread once the workflow completes.

        Only ``completed`` threads are deleted. Failed threads are retained
        so ``resume_failed_workflow`` can replay from the last pre-failure
        checkpoint; retention is bounded by manual restart (a new
        application supersedes the failed one) and by the orphan sweep in
        ``main.py``. Paused threads (``awaiting_confirmation``,
        ``analysis_complete``) likewise stay resumable — threads untouched
        for 90 days are swept by ``sweep_stale_paused_checkpoints`` and
        resume then re-seeds from the DB row (``_seed_thread_from_db``).
        Deleting only on
        completion keeps ``checkpoints.db`` from growing without bound on
        long-lived installs.
        """
        status = final_state.get("workflow_status")
        status_value = status.value if hasattr(status, "value") else str(status)
        if status_value != WorkflowStatus.COMPLETED.value:
            return
        await self._delete_thread_quietly(saver, session_id)

    async def _seed_thread_from_db(
        self,
        graph: Any,
        config: Dict[str, Any],
        session_id: str,
        context: WorkflowContext,
        *,
        seed_node: str,
        expected_statuses: Any,
        seeded_status: WorkflowStatus,
    ) -> None:
        """Rebuild a checkpoint thread from the ``workflow_sessions`` row.

        Used for sessions paused before checkpointing existed and for
        paused threads already swept by the TTL cleanup. Seeds
        state as of ``seed_node`` (the last node whose side effects are
        already reflected in the row), then invokes with ``None`` input so
        execution runs into the following interrupt and pauses normally.
        """
        state = await self._load_workflow_state(session_id)
        if state is None:
            raise ValueError(f"Workflow session not found: {session_id}")

        current_status = state.get("workflow_status")
        if current_status not in expected_statuses:
            raise ValueError(
                f"Workflow cannot be resumed from status: {current_status}"
            )

        state["workflow_status"] = seeded_status
        await graph.aupdate_state(config, dict(state), as_node=seed_node)
        await asyncio.wait_for(
            graph.ainvoke(None, config, context=context),
            timeout=_WORKFLOW_TOTAL_TIMEOUT_SECONDS,
        )

    def _state_to_dict(self, state: WorkflowState) -> Dict[str, Any]:
        """Convert workflow state to serializable dictionary with XSS sanitization."""
        # Sanitize LLM outputs before returning
        job_analysis = state.get("job_analysis")
        if job_analysis:
            job_analysis = sanitize_job_analysis(job_analysis)

        cover_letter = state.get("cover_letter")
        if cover_letter:
            cover_letter = sanitize_cover_letter(cover_letter)

        resume_recommendations = state.get("resume_recommendations")
        if resume_recommendations:
            resume_recommendations = sanitize_resume_recommendations(resume_recommendations)

        # Company research may contain scraped content - sanitize it
        company_research = state.get("company_research")
        if company_research:
            company_research = sanitize_dict(company_research)

        return {
            "session_id": state.get("session_id"),
            "user_id": state.get("user_id"),
            "workflow_status": (
                state.get("workflow_status").value
                if hasattr(state.get("workflow_status"), "value")
                else state.get("workflow_status")
            ),
            "current_phase": (
                state.get("current_phase").value
                if hasattr(state.get("current_phase"), "value")
                else state.get("current_phase")
            ),
            "current_agent": (
                state.get("current_agent").value
                if state.get("current_agent") and hasattr(state.get("current_agent"), "value")
                else state.get("current_agent")
            ),
            "agent_status": {
                k: v.value if hasattr(v, "value") else v
                for k, v in (state.get("agent_status") or {}).items()
            },
            "completed_agents": [
                a.value if hasattr(a, "value") else a
                for a in (state.get("completed_agents") or [])
            ],
            "failed_agents": [
                a.value if hasattr(a, "value") else a
                for a in (state.get("failed_agents") or [])
            ],
            "error_messages": state.get("error_messages", []),
            "warning_messages": state.get("warning_messages", []),
            "job_analysis": job_analysis,
            "company_research": company_research,
            "profile_matching": state.get("profile_matching"),
            "resume_recommendations": resume_recommendations,
            "cover_letter": cover_letter,
            "processing_start_time": state.get("processing_start_time"),
            "processing_end_time": state.get("processing_end_time"),
        }

    # =========================================================================
    # PARTIAL-UPDATE HELPERS
    # =========================================================================

    @staticmethod
    def _apply_update(state: Dict[str, Any], update: Dict[str, Any]) -> Dict[str, Any]:
        """Merge a node's partial update into a state copy (for DB saves).

        Mirrors the channel reducers declared in ``WorkflowState`` so the
        ``workflow_sessions`` row matches what the checkpointer holds.
        """
        merged: Dict[str, Any] = dict(state)
        for key, value in (update or {}).items():
            if key in ("agent_status", "agent_start_times", "agent_durations") and isinstance(value, dict):
                merged[key] = {**(merged.get(key) or {}), **value}
            elif key in ("completed_agents", "failed_agents"):
                combined = list(merged.get(key) or [])
                for item in value or []:
                    if item not in combined:
                        combined.append(item)
                merged[key] = combined
            elif key in ("error_messages", "warning_messages"):
                merged[key] = list(merged.get(key) or []) + list(value or [])
            else:
                merged[key] = value
        return merged

    # =========================================================================
    # AGENT NODE METHODS
    # =========================================================================

    async def _execute_agent_node(
        self,
        state: WorkflowState,
        runtime: Optional[Runtime[WorkflowContext]],
        agent_name: str,
        agent_instance: Optional[Any],
        config: Dict[str, Any],
        *,
        result_key: str,
        save_state: bool = True,
    ) -> Dict[str, Any]:
        """
        Execute one agent and return its partial state update.

        Handles timing, WebSocket broadcasts, status bookkeeping, and (for
        sequential nodes) persistence of the merged state. Parallel document
        branches pass ``save_state=False`` — the shared ``AsyncSession`` is
        not safe for concurrent use; ``documents_join`` saves once both
        branches have merged via reducers.
        """
        display_name: str = config["display_name"]
        agent_enum: Agent = key_to_agent(agent_name)
        workflow_id: str = state.get("session_id", "unknown")

        # Set session context for logging
        session_id_var.set(workflow_id)

        # Log agent start with structured logger
        structured_logger.log_agent_start(agent_name, workflow_id)
        start_time = perf_counter()

        # Persist current_agent immediately so status polls reflect the running agent name
        # without waiting for the save at node completion.
        if self.db is not None:
            try:
                # NOTE: `update` is a local variable later in this function
                # (the partial state update), so the SQLAlchemy `update`
                # imported at module level is shadowed here — alias it.
                from sqlalchemy import update as _sa_update

                await self.db.execute(
                    _sa_update(WorkflowSessionModel)
                    .where(WorkflowSessionModel.session_id == workflow_id)
                    .values(current_agent=agent_name)
                )
                await self.db.commit()
            except Exception as _pre_save_err:
                logger.debug('Pre-agent current_agent flush failed (non-critical): %s', sanitize_log_value(_pre_save_err))

        # Get user_id for WebSocket broadcasts
        user_id = str(state.get("user_id", ""))

        base_update: Dict[str, Any] = {
            "current_phase": config["phase"],
            "current_agent": agent_enum,
            "agent_start_times": {agent_name: get_current_time_string()},
        }

        try:
            # Check agent initialization inside try block
            if agent_instance is None:
                logger.error('%s agent not initialized', sanitize_log_value(display_name))
                raise ValueError(f"{display_name} agent not initialized")

            # Broadcast agent started via WebSocket
            await broadcast_agent_update(
                user_id=user_id,
                session_id=workflow_id,
                agent_name=agent_name,
                status="running",
                message=f"{display_name} started",
            )

            # Execute agent processing; agents return partial updates
            # ({"<result_key>": ...}) and receive BYOK creds via context.
            ctx = runtime.context if runtime is not None else None
            result = await agent_instance.process(state, ctx)

            # Calculate duration
            duration_ms = (perf_counter() - start_time) * 1000

            update: Dict[str, Any] = {
                **base_update,
                result_key: result.get(result_key) if isinstance(result, dict) else None,
                "agent_status": {agent_name: AgentStatus.COMPLETED},
                "agent_durations": {agent_name: duration_ms},
                "completed_agents": [agent_enum],
            }

            # Log success with timing
            structured_logger.log_agent_complete(agent_name, workflow_id, duration_ms)

            # Broadcast agent completed via WebSocket
            await broadcast_agent_update(
                user_id=user_id,
                session_id=workflow_id,
                agent_name=agent_name,
                status="completed",
                message=f"{display_name} completed in {duration_ms:.0f}ms",
            )

        except Exception as e:
            # Calculate duration for error case
            duration_ms = (perf_counter() - start_time) * 1000

            # Log error with structured logger
            structured_logger.log_agent_error(agent_name, workflow_id, e, duration_ms)

            # Any agent failure fails the whole workflow — no partial results for the client.
            user_msg = user_facing_message_from_llm_exception(e)
            update = {
                **base_update,
                "agent_status": {agent_name: AgentStatus.FAILED},
                "agent_durations": {agent_name: duration_ms},
                "failed_agents": [agent_enum],
                "error_messages": [user_msg],
            }

            # Broadcast agent failed via WebSocket
            await broadcast_agent_update(
                user_id=user_id,
                session_id=workflow_id,
                agent_name=agent_name,
                status="failed",
                message=user_msg,
            )

        if save_state:
            await self._save_workflow_state(self._apply_update(state, update))

        return update

    async def _job_analyzer_node(
        self, state: WorkflowState, runtime: Runtime[WorkflowContext]
    ) -> Dict[str, Any]:
        """Execute job analyzer agent to analyze job requirements and context."""
        # save_state=False: the duplicate check below may convert this
        # update into a failure; persist exactly once, after the check.
        update = await self._execute_agent_node(
            state,
            runtime,
            Agent.JOB_ANALYZER.value,
            self.job_analyzer,
            AGENT_CONFIG[Agent.JOB_ANALYZER.value],
            result_key="job_analysis",
            save_state=False,
        )
        update["workflow_status"] = WorkflowStatus.IN_PROGRESS

        if update.get("agent_status", {}).get(Agent.JOB_ANALYZER.value) == AgentStatus.COMPLETED:
            merged = self._apply_update(state, update)
            if await self._is_duplicate_after_analyzer(merged):
                logger.info('Duplicate job after analyzer: session=%s', sanitize_log_value(state.get("session_id")))
                update = {
                    "workflow_status": WorkflowStatus.FAILED,
                    "current_phase": WorkflowPhase.JOB_ANALYSIS,
                    "current_agent": Agent.JOB_ANALYZER,
                    "agent_status": {Agent.JOB_ANALYZER.value: AgentStatus.FAILED},
                    "failed_agents": [Agent.JOB_ANALYZER],
                    "error_messages": [_DUPLICATE_JOB_USER_MESSAGE],
                    "job_analysis": None,
                    "analyzer_dedupe_checked": True,
                }
                await broadcast_agent_update(
                    user_id=str(state.get("user_id", "")),
                    session_id=str(state.get("session_id", "")),
                    agent_name=Agent.JOB_ANALYZER.value,
                    status="failed",
                    message=_DUPLICATE_JOB_USER_MESSAGE,
                )
            else:
                update["analyzer_dedupe_checked"] = True

        await self._save_workflow_state(self._apply_update(state, update))
        return update

    async def _profile_matching_node(
        self, state: WorkflowState, runtime: Runtime[WorkflowContext]
    ) -> Dict[str, Any]:
        """Execute profile matching to align user qualifications with job requirements.

        Parallel branch (runs alongside company_research): save_state=False;
        gate_pause persists the merged state once both branches have joined.
        """
        return await self._execute_agent_node(
            state,
            runtime,
            Agent.PROFILE_MATCHING.value,
            self.profile_matching,
            AGENT_CONFIG[Agent.PROFILE_MATCHING.value],
            result_key="profile_matching",
            save_state=False,
        )

    @staticmethod
    def _extract_gate_factors(state: WorkflowState) -> Tuple[str, float, float]:
        """Return (recommendation, overall_fit, gate_threshold) from state."""
        profile_result = state.get("profile_matching") or {}
        exec_summary = profile_result.get("executive_summary", {}) if profile_result else {}
        final_scores = profile_result.get("final_scores", {}) if profile_result else {}

        recommendation = exec_summary.get("recommendation", "UNKNOWN")

        # Check multiple possible locations for the overall fit score
        # LLM output format varies: sometimes in final_scores.overall_fit,
        # sometimes as top-level overall_score
        overall_fit = (
            final_scores.get("overall_fit")
            or profile_result.get("overall_score")
            or profile_result.get("overall_fit")
            or exec_summary.get("overall_score")
            or 0.0
        )

        try:
            overall_fit = float(overall_fit)
        except (ValueError, TypeError):
            overall_fit = 0.0

        # Use user's configured threshold (falls back to default if not set)
        prefs = state.get("workflow_preferences") or {}
        gate_threshold = float(
            prefs.get("workflow_gate_threshold", MATCH_SCORE_THRESHOLD)
        )
        # Clamp to valid range
        gate_threshold = max(0.0, min(1.0, gate_threshold))

        return str(recommendation), overall_fit, gate_threshold

    async def _gate_pause_node(self, state: WorkflowState) -> Dict[str, Any]:
        """Evaluate the gate and, when triggered, persist/broadcast the pause.

        Side effects live here (not in ``gate_wait``) so the interrupt node
        contains nothing but the ``interrupt()`` call — resume replays only
        that node, never the broadcasts/saves.

        This node is also the join for the parallel profile_matching /
        company_research branches (both save_state=False): it persists the
        merged state once, on both the gated and passed paths. A failed
        branch short-circuits here — ``_route_gate_decision`` routes the
        run to the error handler without spurious gate saves/broadcasts.
        """
        agent_status = state.get("agent_status") or {}
        if (
            agent_status.get(Agent.PROFILE_MATCHING.value) == AgentStatus.FAILED
            or agent_status.get(Agent.COMPANY_RESEARCH.value) == AgentStatus.FAILED
        ):
            return {}

        profile_result = state.get("profile_matching", {})
        if not profile_result:
            # If profile matching failed, continue anyway (no gate)
            logger.warning("No profile matching results - skipping gate decision")
            return {}

        recommendation, overall_fit, gate_threshold = self._extract_gate_factors(state)

        logger.info('Gate decision check: recommendation=%s, overall_fit=%s, threshold=%s', sanitize_log_value(recommendation), sanitize_log_value(overall_fit), sanitize_log_value(gate_threshold))

        # Gate decision logic. A prior gate decision (user already approved
        # at gate_wait and research ran on the way back through here for
        # legacy pauses) never re-triggers the pause.
        should_gate = (
            overall_fit < gate_threshold
            or recommendation in GATE_RECOMMENDATIONS
        ) and not state.get("gate_decision_made")

        # Get user_id for WebSocket broadcasts
        user_id = str(state.get("user_id", ""))
        session_id = state.get("session_id", "")

        if should_gate:
            logger.info('GATE TRIGGERED: Low match score (%s) or weak recommendation (%s). Awaiting user confirmation.', sanitize_log_value(overall_fit), sanitize_log_value(recommendation))
            update: Dict[str, Any] = {
                "workflow_status": WorkflowStatus.AWAITING_CONFIRMATION,
                "gate_decision_made": True,
            }
            await self._save_workflow_state(self._apply_update(state, update))

            # Broadcast gate decision via WebSocket
            await broadcast_gate_decision(
                user_id=user_id,
                session_id=session_id,
                match_score=overall_fit,
                recommendation=recommendation,
            )
            return update

        logger.info('GATE PASSED: Good match score (%s) and positive recommendation (%s). Continuing workflow.', sanitize_log_value(overall_fit), sanitize_log_value(recommendation))

        # Persist both parallel branches' results (they run save_state=False).
        await self._save_workflow_state(self._apply_update(state, {}))

        # Broadcast phase change via WebSocket
        await broadcast_phase_change(
            user_id=user_id,
            session_id=session_id,
            phase="company_research",
            progress_percentage=40,
        )
        return {}

    async def _gate_wait_node(self, state: WorkflowState) -> Command:
        """Pause at the gate until the user confirms (interrupt-only node).

        The decline branch saves state *after* the interrupt (runs once, on
        resume) so the DB row returns to ``awaiting_confirmation`` even if a
        caller flipped it to ``in_progress`` before resuming.
        """
        recommendation, overall_fit, _ = self._extract_gate_factors(state)
        approved = interrupt(
            {"match_score": overall_fit, "recommendation": recommendation}
        )
        if approved:
            approved_update: Dict[str, Any] = {
                "workflow_status": WorkflowStatus.IN_PROGRESS,
                "gate_decision_made": True,
            }
            agent_status = state.get("agent_status") or {}
            research_status = agent_status.get(Agent.COMPANY_RESEARCH.value)
            if research_status == AgentStatus.FAILED:
                return Command(
                    goto=NodeName.ERROR_HANDLER.value, update=approved_update
                )
            if research_status != AgentStatus.COMPLETED:
                # Legacy pause from before research ran ahead of the gate:
                # research now edges into gate_pause, which then continues
                # to the documents fan-out/offer.
                return Command(
                    goto=NodeName.COMPANY_RESEARCH.value, update=approved_update
                )
            prefs = state.get("workflow_preferences") or {}
            if prefs.get("auto_generate_documents", False):
                return Command(
                    goto=[
                        Agent.RESUME_ADVISOR.value,
                        Agent.COVER_LETTER_WRITER.value,
                    ],
                    update=approved_update,
                )
            return Command(goto="documents_offer", update=approved_update)
        update: Dict[str, Any] = {"workflow_status": WorkflowStatus.AWAITING_CONFIRMATION}
        await self._save_workflow_state(self._apply_update(state, update))
        return Command(goto=END, update=update)

    async def _company_research_node(
        self, state: WorkflowState, runtime: Runtime[WorkflowContext]
    ) -> Dict[str, Any]:
        """Execute company research to gather organizational context and insights.

        Parallel branch (runs alongside profile_matching): save_state=False;
        gate_pause persists the merged state once both branches have joined.
        """
        return await self._execute_agent_node(
            state,
            runtime,
            Agent.COMPANY_RESEARCH.value,
            self.company_research,
            AGENT_CONFIG[Agent.COMPANY_RESEARCH.value],
            result_key="company_research",
            save_state=False,
        )

    async def _documents_offer_node(self, state: WorkflowState) -> Dict[str, Any]:
        """Terminal pause prep when auto_generate_documents is disabled.

        Sets status to ANALYSIS_COMPLETE so the frontend knows analysis is
        ready but documents have not been generated yet; ``documents_wait``
        then interrupts until POST /generate-documents resumes it.
        """
        logger.info("Analysis complete — document generation deferred by user preference")

        update: Dict[str, Any] = {
            "current_phase": WorkflowPhase.ANALYSIS_COMPLETE,
            "workflow_status": WorkflowStatus.ANALYSIS_COMPLETE,
            "processing_end_time": get_current_time_string(),
        }
        await self._save_workflow_state(self._apply_update(state, update))

        user_id = str(state.get("user_id", ""))
        session_id = state.get("session_id", "")

        profile_matching = state.get("profile_matching", {})
        final_scores = (profile_matching or {}).get("final_scores", {})
        result_summary = {
            "status": "analysis_complete",
            "match_score": (
                final_scores.get("overall_fit")
                or (profile_matching or {}).get("overall_score")
                or 0.0
            ),
            "has_resume_recommendations": False,
            "has_cover_letter": False,
            "completed_agents": len(state.get("completed_agents", [])),
        }

        await broadcast_workflow_complete(
            user_id=user_id,
            session_id=session_id,
            result_summary=result_summary,
        )

        return update

    async def _documents_wait_node(self, state: WorkflowState) -> Command:
        """Pause until the user asks for documents (pure interrupt node)."""
        generate = interrupt({"action": "generate_documents"})
        if generate:
            return Command(
                goto=[
                    Agent.RESUME_ADVISOR.value,
                    Agent.COVER_LETTER_WRITER.value,
                ],
                update={"workflow_status": WorkflowStatus.IN_PROGRESS},
            )
        return Command(goto=END)

    async def _resume_advisor_node(
        self, state: WorkflowState, runtime: Runtime[WorkflowContext]
    ) -> Dict[str, Any]:
        """Resume advisor branch (parallel; reducers merge its update)."""
        return await self._execute_agent_node(
            state,
            runtime,
            Agent.RESUME_ADVISOR.value,
            self.resume_advisor,
            AGENT_CONFIG[Agent.RESUME_ADVISOR.value],
            result_key="resume_recommendations",
            save_state=False,
        )

    async def _cover_letter_writer_node(
        self, state: WorkflowState, runtime: Runtime[WorkflowContext]
    ) -> Dict[str, Any]:
        """Cover letter branch (parallel; reducers merge its update)."""
        return await self._execute_agent_node(
            state,
            runtime,
            Agent.COVER_LETTER_WRITER.value,
            self.cover_letter_writer,
            AGENT_CONFIG[Agent.COVER_LETTER_WRITER.value],
            result_key="cover_letter",
            save_state=False,
        )

    async def _documents_join_node(self, state: WorkflowState) -> Dict[str, Any]:
        """Join point for the parallel document branches.

        Both agents must have completed (any failure fails the workflow —
        no partial documents). Runs after both branches' updates have been
        merged into state by the channel reducers.
        """
        agent_status = state.get("agent_status") or {}
        ra_ok = agent_status.get(Agent.RESUME_ADVISOR.value) == AgentStatus.COMPLETED
        cl_ok = agent_status.get(Agent.COVER_LETTER_WRITER.value) == AgentStatus.COMPLETED
        if not (ra_ok and cl_ok):
            # Router sends us to error_handler, which clears outputs.
            return {}

        logger.info("Document generation agents completed successfully")

        update: Dict[str, Any] = {
            "current_phase": WorkflowPhase.COMPLETED,
            "workflow_status": WorkflowStatus.COMPLETED,
            "processing_end_time": get_current_time_string(),
        }
        await self._save_workflow_state(self._apply_update(state, update))

        # Broadcast workflow completion via WebSocket
        user_id = str(state.get("user_id", ""))
        session_id = state.get("session_id", "")

        profile_matching = state.get("profile_matching", {})
        final_scores = (profile_matching or {}).get("final_scores", {})
        result_summary = {
            "match_score": final_scores.get("overall_fit", 0.0),
            "has_resume_recommendations": bool(state.get("resume_recommendations")),
            "has_cover_letter": bool(state.get("cover_letter")),
            "completed_agents": len(state.get("completed_agents", [])),
        }

        await broadcast_workflow_complete(
            user_id=user_id,
            session_id=session_id,
            result_summary=result_summary,
        )

        return update

    async def _error_handler_node(self, state: WorkflowState) -> Dict[str, Any]:
        """Terminal failure: clear all agent outputs, mark failed, broadcast."""
        logger.info("Executing error handler")

        update: Dict[str, Any] = {
            "job_analysis": None,
            "company_research": None,
            "profile_matching": None,
            "resume_recommendations": None,
            "cover_letter": None,
            "current_phase": WorkflowPhase.ERROR,
            "workflow_status": WorkflowStatus.FAILED,
            "processing_end_time": get_current_time_string(),
        }

        completed_agents = state.get("completed_agents", [])
        if completed_agents:
            completed_agent_names = [agent.value for agent in completed_agents]
            logger.info('Workflow failed; agents that had completed before failure: %s', sanitize_log_value(completed_agent_names))
        else:
            logger.info("Workflow failed before any agent completed")

        merged = self._apply_update(state, update)
        await self._save_workflow_state(merged)

        # Broadcast workflow error via WebSocket
        user_id = str(state.get("user_id", ""))
        session_id = str(state.get("session_id", ""))
        error_messages = merged.get("error_messages", [])

        error_message = error_messages[-1] if error_messages else "Workflow failed"

        await broadcast_workflow_error(
            user_id=user_id,
            session_id=session_id,
            error_message=error_message,
            failed_agent=None,
        )

        return update

    # =========================================================================
    # ROUTING FUNCTIONS
    # =========================================================================

    def _route_after_job_analysis(self, state: WorkflowState) -> list:
        """Route after job analysis: fan out to profile matching + company
        research (list), or fail terminally."""
        if state["agent_status"]["job_analyzer"] == AgentStatus.COMPLETED:
            return ["pair_profile_matching", "pair_company_research"]
        return "error"

    def _route_after_profile_matching(self, state: WorkflowState) -> str:
        """Route after profile matching — any failure ends the workflow with no partial data.

        No longer wired in the graph (matching joins unconditionally at
        gate_pause, whose router applies the same failure rule — see
        ``_build_graph_builder``). Kept for existing callers/tests.
        """
        if state["agent_status"].get(Agent.PROFILE_MATCHING.value) == AgentStatus.COMPLETED:
            return "success"
        return "error"

    def _route_gate_decision(self, state: WorkflowState):
        """Route after the gate join (profile_matching + company_research).

        Any failed branch fails the run; a triggered gate pauses; otherwise
        fan out to documents (auto) or defer them — the auto/deferred logic
        formerly in ``_route_after_company_research``, now applied here
        since research already ran before the gate. A not-yet-run research
        branch (legacy seeded pauses) runs first and re-enters this router
        via gate_pause.
        """
        agent_status = state.get("agent_status") or {}
        if (
            agent_status.get(Agent.PROFILE_MATCHING.value) == AgentStatus.FAILED
            or agent_status.get(Agent.COMPANY_RESEARCH.value) == AgentStatus.FAILED
        ):
            return "error"
        if state.get("workflow_status") == WorkflowStatus.AWAITING_CONFIRMATION:
            return "await_confirmation"
        if agent_status.get(Agent.COMPANY_RESEARCH.value) != AgentStatus.COMPLETED:
            return "research"
        prefs = state.get("workflow_preferences") or {}
        if prefs.get("auto_generate_documents", False):
            return ["documents_resume", "documents_cover"]
        return "offer_documents"

    def _route_after_company_research(self, state: WorkflowState) -> list:
        """Route after company research: fail fast, fan out to documents, or defer.

        No longer wired from the research node (research now joins at
        gate_pause); the auto/deferred logic lives in
        ``_route_gate_decision``. Kept for existing callers/tests.
        """
        if state["agent_status"].get(Agent.COMPANY_RESEARCH.value) != AgentStatus.COMPLETED:
            return "error"
        prefs = state.get("workflow_preferences") or {}
        if prefs.get("auto_generate_documents", False):
            return ["documents_resume", "documents_cover"]
        return "offer_documents"

    def _route_after_documents(self, state: WorkflowState) -> str:
        """Route after the document join: complete only if both agents did."""
        agent_status = state.get("agent_status") or {}
        if (
            agent_status.get(Agent.RESUME_ADVISOR.value) == AgentStatus.COMPLETED
            and agent_status.get(Agent.COVER_LETTER_WRITER.value) == AgentStatus.COMPLETED
        ):
            return "complete"
        return "error"

    # =========================================================================
    # STATE PERSISTENCE (SQLAlchemy — workflow_sessions row)
    # =========================================================================

    async def _is_duplicate_after_analyzer(self, state: WorkflowState) -> bool:
        """
        True when another non-deleted application already has the same
        normalized (title, company) as this session's job analysis.

        Extension / manual submit often skip start-time title+company dedupe;
        this catches duplicates once the analyzer output is known (first
        write wins). Non-fatal: lookup errors answer False (workflow runs).
        """
        if self.db is None:
            return False
        if state.get("agent_status", {}).get(Agent.JOB_ANALYZER.value) != AgentStatus.COMPLETED:
            return False
        ja = state.get("job_analysis")
        if not ja:
            return False
        title = ja.get("job_title")
        company = ja.get("company_name")
        if not isinstance(title, str) or not isinstance(company, str):
            return False
        try:
            uid = uuid.UUID(str(state["user_id"]))
        except (ValueError, TypeError):
            return False

        try:
            conflict = await find_conflicting_job_application(
                self.db,
                user_id=uid,
                session_id=str(state["session_id"]),
                job_title=title,
                company_name=company,
            )
        except Exception as exc:
            logger.debug('Duplicate job check after analyzer failed (non-fatal): %s', sanitize_log_value(exc), exc_info=True)
            return False

        return conflict is not None

    async def _save_workflow_state(self, state: WorkflowState) -> None:
        """
        Save complete workflow state to the database for persistence and recovery.

        ``state`` must be a fully merged state (see ``_apply_update``) — nodes
        pass their partial update applied onto the state they received.
        """
        try:
            if self.db is None:
                logger.warning("Database session not available for state persistence")
                return

            session_id = state["session_id"]

            # Query for existing session
            result = await self.db.execute(
                select(WorkflowSessionModel).where(
                    WorkflowSessionModel.session_id == session_id
                )
            )
            workflow_session = result.scalar_one_or_none()

            if workflow_session:
                # Update existing session. Completed/failed agent lists are
                # derived from agent_status by the model (not stored), and
                # processing times come from created_at/updated_at.
                wf_status_raw = (
                    state["workflow_status"].value
                    if hasattr(state["workflow_status"], "value")
                    else state["workflow_status"]
                )
                workflow_session.workflow_status = wf_status_raw
                wf_status_norm = str(wf_status_raw).strip().lower()
                workflow_session.current_phase = (
                    state["current_phase"].value
                    if hasattr(state["current_phase"], "value")
                    else state["current_phase"]
                )
                workflow_session.current_agent = (
                    state["current_agent"].value
                    if state["current_agent"] and hasattr(state["current_agent"], "value")
                    else state.get("current_agent")
                )
                # All JSON writes below are top-level assignments on mutable
                # JSON columns (MutableDict/MutableList), which SQLAlchemy
                # tracks automatically — no flag_modified() needed.
                workflow_session.agent_status = {
                    agent: status.value if hasattr(status, "value") else status
                    for agent, status in state["agent_status"].items()
                }
                workflow_session.error_messages = state["error_messages"]
                workflow_session.agent_durations = state.get("agent_durations", {})

                # Failed workflows: never persist agent output blobs (no partial results).
                if wf_status_norm == WorkflowStatus.FAILED.value:
                    for _col in (
                        "job_analysis",
                        "company_research",
                        "profile_matching",
                        "resume_recommendations",
                        "cover_letter",
                    ):
                        setattr(workflow_session, _col, None)
                else:
                    if state.get("job_analysis"):
                        workflow_session.job_analysis = state["job_analysis"]

                        # Early-write title/company to job_applications so the dashboard
                        # card shows real names as soon as Job Analyzer finishes (~4 s in).
                        # Use a savepoint so a constraint violation (e.g. duplicate title/company)
                        # only rolls back this inner write and never poisons the outer transaction.
                        _early_title = state["job_analysis"].get("job_title")
                        _early_company = state["job_analysis"].get("company_name")
                        if _early_title or _early_company:
                            _early_vals: Dict[str, Any] = {
                                "updated_at": datetime.now(timezone.utc)
                            }
                            if _early_title:
                                _early_vals["job_title"] = _early_title
                            if _early_company:
                                _early_vals["company_name"] = _early_company
                            try:
                                async with self.db.begin_nested():
                                    await self.db.execute(
                                        update(JobApplicationModel)
                                        .where(JobApplicationModel.session_id == session_id)
                                        .values(**_early_vals)
                                    )
                            except Exception as _upd_err:
                                logger.debug('Early title/company update skipped: %s', sanitize_log_value(_upd_err))
                    if state.get("company_research"):
                        workflow_session.company_research = state["company_research"]
                    if state.get("profile_matching"):
                        workflow_session.profile_matching = state["profile_matching"]
                    if state.get("resume_recommendations"):
                        workflow_session.resume_recommendations = state["resume_recommendations"]
                    if state.get("cover_letter"):
                        workflow_session.cover_letter = state["cover_letter"]

                await self.db.commit()
                logger.debug('Updated workflow session: %s', sanitize_log_value(session_id))

                # Best-effort status-cache population in the exact shape the
                # /status endpoint caches, so polls can skip the DB row.
                try:
                    from api.workflow import STATUS_DISPLAY_MAP
                    from utils.cache import cache_workflow_state
                    from utils.json_utils import isoformat_utc

                    _statuses = {
                        agent: status.value if hasattr(status, "value") else str(status)
                        for agent, status in (state.get("agent_status") or {}).items()
                    }
                    _completed_agents = [
                        name for name, value in _statuses.items() if value == "completed"
                    ]
                    _current_agent = state.get("current_agent")
                    _current_phase = state.get("current_phase")
                    await cache_workflow_state(session_id, {
                        "session_id": str(session_id),
                        "user_id": str(state.get("user_id")),
                        "status": wf_status_raw,
                        "status_display": STATUS_DISPLAY_MAP.get(
                            wf_status_norm, wf_status_norm
                        ),
                        "current_phase": (
                            _current_phase.value
                            if hasattr(_current_phase, "value")
                            else _current_phase
                        ),
                        "current_agent": (
                            _current_agent.value
                            if hasattr(_current_agent, "value")
                            else _current_agent
                        ),
                        "agent_status": _statuses,
                        "completed_agents": _completed_agents,
                        "error_messages": list(state.get("error_messages") or []),
                        "progress_percentage": (
                            100
                            if wf_status_norm == "analysis_complete"
                            else int((len(_completed_agents) / 5) * 100)
                        ),
                        "started_at": isoformat_utc(workflow_session.created_at),
                        "completed_at": (
                            isoformat_utc(workflow_session.updated_at)
                            if wf_status_norm in ("completed", "failed")
                            else None
                        ),
                        "agent_durations": dict(state.get("agent_durations") or {}),
                    })
                except Exception:
                    pass  # best-effort cache only; never break state saves
            else:
                logger.debug('Workflow session not found for update: %s', sanitize_log_value(session_id))

        except Exception as e:
            logger.warning('Failed to save workflow state for session %s: %s', sanitize_log_value(state.get('session_id', 'unknown')), sanitize_log_value(e))
            # Roll back so the session is clean for the next _save_workflow_state call.
            # Without this, a failed transaction leaves the session in an aborted state
            # and every subsequent save instantly fails with InFailedSQLTransactionError.
            try:
                await self.db.rollback()
            except Exception as rb_err:
                logger.debug('Rollback after failed state save: %s', sanitize_log_value(rb_err))
            # Don't raise exception - state saving failures shouldn't break the workflow

    async def _load_workflow_state(
        self, session_id: str
    ) -> Optional[WorkflowState]:
        """
        Load workflow state from the database for resumption.

        Only used to seed a checkpoint thread for legacy sessions paused
        before checkpointing existed (see ``_seed_thread_from_db``). The
        BYOK key is never restored here — it arrives via run context.
        """
        try:
            if self.db is None:
                logger.error("Database session not available")
                return None

            # Expire any cached objects to ensure we get fresh data from DB
            self.db.expire_all()

            result = await self.db.execute(
                select(WorkflowSessionModel).where(
                    WorkflowSessionModel.session_id == session_id
                )
            )
            doc = result.scalar_one_or_none()

            if not doc:
                logger.warning(
                    "No workflow state found for session %s",
                    sanitize_log_value(str(session_id)),
                )
                return None

            # Reconstruct WorkflowState from database record. Completed/failed
            # lists are derived from agent_status (not stored); processing
            # times come from created_at/updated_at.
            start_time = doc.created_at.isoformat() if doc.created_at else None
            end_time = doc.updated_at.isoformat() if doc.updated_at else None
            _status_map = doc.agent_status or {}
            _completed_raw = [
                name for name, value in _status_map.items()
                if str(value) == AgentStatus.COMPLETED.value
            ]
            _failed_raw = [
                name for name, value in _status_map.items()
                if str(value) == AgentStatus.FAILED.value
            ]
            restored_user_data = doc.user_data or {}
            restored_prefs = {
                **DEFAULT_WORKFLOW_PREFERENCES,
                **(restored_user_data.get("application_preferences") or {}),
            }
            state = WorkflowState(
                user_id=str(doc.user_id),
                session_id=doc.session_id,
                user_profile=restored_user_data,
                llm_provider=restored_user_data.get("llm_provider"),
                workflow_preferences=restored_prefs,
                job_input_data=doc.job_input_data or {},
                job_analysis=doc.job_analysis,
                company_research=doc.company_research,
                profile_matching=doc.profile_matching,
                resume_recommendations=doc.resume_recommendations,
                cover_letter=doc.cover_letter,
                current_phase=WorkflowPhase(doc.current_phase),
                workflow_status=WorkflowStatus(doc.workflow_status),
                processing_start_time=start_time,
                processing_end_time=end_time,
                current_agent=(
                    Agent(doc.current_agent) if doc.current_agent else None
                ),
                agent_status={
                    k: AgentStatus(v) for k, v in _status_map.items()
                },
                completed_agents=[Agent(a) for a in _completed_raw],
                failed_agents=[Agent(a) for a in _failed_raw],
                analyzer_dedupe_checked=True,
                error_messages=doc.error_messages or [],
                warning_messages=[],
                agent_start_times={},
                agent_durations=doc.agent_durations or {},
            )

            logger.info(
                "Loaded workflow state for session %s",
                sanitize_log_value(str(session_id)),
            )
            return state

        except Exception as e:
            logger.error(
                "Failed to load workflow state for session %s: %s",
                sanitize_log_value(str(session_id)),
                sanitize_log_value(str(e)),
                exc_info=True,
            )
            return None


# =============================================================================
# PUBLIC FUNCTIONS (Legacy compatibility)
# =============================================================================


async def get_initialized_workflow(db: Optional[AsyncSession] = None) -> "JobApplicationWorkflow":
    """
    Create and initialize a fresh workflow instance.

    Historically this returned a process singleton whose ``.db`` was mutated
    per call — unsafe under concurrent background tasks. Callers (lifespan
    warmup) only need an initialized instance, so each call builds its own.
    Initialization is cheap after the first call (shared LLM client/cache
    singletons; the graph builder is plain data).

    Args:
        db: Optional database session

    Returns:
        JobApplicationWorkflow: Initialized workflow instance

    Raises:
        RuntimeError: If workflow initialization fails
    """
    workflow = JobApplicationWorkflow(db)
    await workflow.initialize()
    return workflow
