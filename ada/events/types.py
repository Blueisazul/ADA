"""
ADA 0.4 Event Types.
Defines canonical event type strings emitted by Core components.
"""

from enum import Enum


class EventType(str, Enum):
    # Session Lifecycle
    SESSION_STARTED = "session_started"
    SESSION_COMPLETED = "session_completed"
    SESSION_FAILED = "session_failed"
    SESSION_CANCELLED = "session_cancelled"

    # Message & Routing
    MESSAGE_RECEIVED = "message_received"
    ROUTING_DECISION = "routing_decision"

    # Orchestrator Step Lifecycle
    STEP_START = "step_start"
    STEP_COMPLETE = "step_complete"

    # Tool Execution
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    TOOL_ERROR = "tool_error"

    # Verification
    VERIFICATION_PASS = "verification_pass"
    VERIFICATION_FAIL = "verification_fail"

    # Checkpoint & Rollback
    CHECKPOINT_CREATED = "checkpoint_created"
    ROLLBACK_STARTED = "rollback_started"
    ROLLBACK_COMPLETED = "rollback_completed"
    ROLLBACK_BLOCKED = "rollback_blocked"

    # State Change & Error
    STATE_CHANGE = "state_change"
    ERROR = "error"
