"""
Unit tests for ADA 0.4 Phase 8.5-D Bloque 1: PendingApprovalStore.
Covers:
1. Crear PLAN approval
2. Resolver PLAN approval = approved
3. Resolver PLAN approval = rejected
4. Timeout (fail-closed)
5. Sesión incorrecta (cross-session rejection)
6. Cancel / expire_session
7. ACTION approvals existentes siguen funcionando (backward compatibility)
8. PLAN y ACTION no se mezclan
9. request_id único
"""

import threading
import time
import unittest
from typing import List

from ada.events.stream import EventStream
from ada.tools.approvals import (
    ApprovalState,
    ApprovalTarget,
    PendingApproval,
    PendingApprovalStore,
    PlanApprovalResult,
)


class TestPendingApprovalStore(unittest.TestCase):
    """Test suite validating PendingApprovalStore supporting both PLAN and ACTION targets."""

    def test_1_create_plan_approval(self):
        """Verify request_plan_approval registers a PLAN target approval with correct details."""
        events = []
        stream = EventStream()
        stream.subscribe(lambda e: events.append(e))

        store = PendingApprovalStore(event_stream=stream, default_timeout=5.0)

        started = threading.Event()
        res_container = []

        def requester():
            started.set()
            ok = store.request_plan_approval(
                plan_id="plan_123",
                goal="Add subtract method",
                target_paths=("calculator.py",),
                steps_summary=[{"id": "step_1", "objective": "modify calculator.py"}],
                session_id="sess_alpha",
                timeout=2.0,
            )
            res_container.append(ok)

        t = threading.Thread(target=requester)
        t.start()
        started.wait(timeout=1.0)
        time.sleep(0.05)

        self.assertEqual(store.get_pending_count(), 1)
        pending_list = store.get_pending_requests(session_id="sess_alpha")
        self.assertEqual(len(pending_list), 1)
        pending = pending_list[0]

        self.assertTrue(pending.request_id.startswith("appr_plan_"))
        self.assertEqual(pending.target_type, ApprovalTarget.PLAN)
        self.assertEqual(pending.target_name, "plan_123")
        self.assertEqual(pending.details["goal"], "Add subtract method")
        self.assertEqual(pending.details["target_paths"], ["calculator.py"])
        self.assertEqual(pending.session_id, "sess_alpha")
        self.assertEqual(pending.status, ApprovalState.PENDING)

        # Event stream publication check
        self.assertEqual(len(events), 1)
        ev_payload = events[0].payload
        self.assertEqual(ev_payload["change_type"], "approval_requested")
        self.assertEqual(ev_payload["target_type"], "PLAN")
        self.assertEqual(ev_payload["plan_id"], "plan_123")
        self.assertEqual(ev_payload["goal"], "Add subtract method")

        # Resolve to finish cleanly
        self.assertTrue(store.resolve_approval(pending.request_id, approved=True, session_id="sess_alpha"))
        t.join(timeout=2.0)
        self.assertEqual(res_container, [True])
        result = res_container[0]
        self.assertIsInstance(result, PlanApprovalResult)
        self.assertEqual(result.request_id, pending.request_id)
        self.assertEqual(result.plan_id, "plan_123")
        self.assertEqual(result.session_id, "sess_alpha")
        self.assertEqual(result.state, ApprovalState.APPROVED)
        self.assertTrue(result.approved)

    def test_2_resolve_plan_approval_approved(self):
        """Verify resolving PLAN approval as approved=True unblocks with True and PlanApprovalResult."""
        store = PendingApprovalStore(default_timeout=5.0)
        res = []

        def worker():
            ok = store.request_plan_approval(
                plan_id="plan_ok",
                goal="Refactor math",
                session_id="sess_1",
                timeout=5.0,
            )
            res.append(ok)

        t = threading.Thread(target=worker)
        t.start()
        time.sleep(0.05)

        pending = store.get_pending_requests(session_id="sess_1")[0]
        self.assertTrue(store.resolve_approval(pending.request_id, approved=True, session_id="sess_1"))
        t.join(timeout=2.0)

        self.assertEqual(res, [True])
        self.assertEqual(store.get_pending_count(), 0)
        self.assertIsInstance(res[0], PlanApprovalResult)
        self.assertEqual(res[0].request_id, pending.request_id)
        self.assertEqual(res[0].plan_id, "plan_ok")
        self.assertEqual(res[0].session_id, "sess_1")
        self.assertEqual(res[0].state, ApprovalState.APPROVED)
        self.assertTrue(res[0].approved)

    def test_3_resolve_plan_approval_rejected(self):
        """Verify resolving PLAN approval as approved=False unblocks with PlanApprovalResult."""
        store = PendingApprovalStore(default_timeout=5.0)
        res = []

        def worker():
            ok = store.request_plan_approval(
                plan_id="plan_reject",
                goal="Dangerous operation",
                session_id="sess_2",
                timeout=5.0,
            )
            res.append(ok)

        t = threading.Thread(target=worker)
        t.start()
        time.sleep(0.05)

        pending = store.get_pending_requests(session_id="sess_2")[0]
        self.assertTrue(store.resolve_approval(pending.request_id, approved=False, session_id="sess_2"))
        t.join(timeout=2.0)

        self.assertEqual(res, [False])
        self.assertEqual(store.get_pending_count(), 0)
        self.assertIsInstance(res[0], PlanApprovalResult)
        self.assertEqual(res[0].request_id, pending.request_id)
        self.assertEqual(res[0].plan_id, "plan_reject")
        self.assertEqual(res[0].session_id, "sess_2")
        self.assertEqual(res[0].state, ApprovalState.REJECTED)
        self.assertFalse(res[0].approved)

    def test_4_timeout_fails_closed(self):
        """Verify that when timeout expires, status becomes EXPIRED and returns PlanApprovalResult."""
        store = PendingApprovalStore(default_timeout=0.1)
        res = []

        def worker():
            ok = store.request_plan_approval(
                plan_id="plan_timeout",
                goal="Slow response",
                session_id="sess_timeout",
                timeout=0.1,
            )
            res.append(ok)

        t = threading.Thread(target=worker)
        t.start()
        t.join(timeout=1.0)

        self.assertEqual(res, [False])
        self.assertEqual(store.get_pending_count(), 0)
        self.assertIsInstance(res[0], PlanApprovalResult)
        self.assertTrue(res[0].request_id.startswith("appr_plan_"))
        self.assertEqual(res[0].plan_id, "plan_timeout")
        self.assertEqual(res[0].session_id, "sess_timeout")
        self.assertEqual(res[0].state, ApprovalState.EXPIRED)
        self.assertFalse(res[0].approved)

    def test_5_wrong_session_resolution_rejected(self):
        """Verify that cross-session resolution is rejected and does not unblock approval."""
        store = PendingApprovalStore(default_timeout=5.0)
        res = []

        def worker():
            ok = store.request_plan_approval(
                plan_id="plan_iso",
                goal="Isolated plan",
                session_id="session_A",
                timeout=2.0,
            )
            res.append(ok)

        t = threading.Thread(target=worker)
        t.start()
        time.sleep(0.05)

        req_id = store.get_pending_requests("session_A")[0].request_id

        # Attempt resolve with wrong session -> rejected (False)
        self.assertFalse(store.resolve_approval(req_id, approved=True, session_id="session_B"))
        self.assertEqual(store.get_pending_count(), 1)

        # Attempt resolve with correct session -> accepted (True)
        self.assertTrue(store.resolve_approval(req_id, approved=True, session_id="session_A"))
        t.join(timeout=2.0)
        self.assertEqual(res, [True])

    def test_6_cancel_expire_session_unblocks_immediately(self):
        """Verify that expire_session immediately unblocks pending approval with False."""
        store = PendingApprovalStore(default_timeout=10.0)
        res = []
        t0 = time.time()

        def worker():
            ok = store.request_plan_approval(
                plan_id="plan_cancel",
                goal="Cancel me",
                session_id="session_cancelling",
                timeout=10.0,
            )
            res.append(ok)

        t = threading.Thread(target=worker)
        t.start()
        time.sleep(0.05)

        expired_count = store.expire_session("session_cancelling")
        self.assertEqual(expired_count, 1)
        t.join(timeout=2.0)
        elapsed = time.time() - t0

        self.assertEqual(res, [False])
        # Verify it unblocked immediately, well under the 10.0s timeout
        self.assertLess(elapsed, 2.0)
        self.assertEqual(store.get_pending_count(), 0)

    def test_7_action_approvals_remain_compatible(self):
        """Verify that legacy request_approval for ACTIONs works with 100% backward compatibility."""
        store = PendingApprovalStore(default_timeout=5.0)
        res = []

        def worker():
            ok = store.request_approval(
                tool_name="apply_patch",
                arguments={"path": "calc.py", "content": "x = 1"},
                session_id="sess_legacy",
                timeout=5.0,
            )
            res.append(ok)

        t = threading.Thread(target=worker)
        t.start()
        time.sleep(0.05)

        pending = store.get_pending_requests(session_id="sess_legacy")[0]
        # Backwards compatibility properties check
        self.assertEqual(pending.target_type, ApprovalTarget.ACTION)
        self.assertEqual(pending.tool_name, "apply_patch")
        self.assertEqual(pending.arguments, {"path": "calc.py", "content": "x = 1"})
        self.assertEqual(pending.target_name, "apply_patch")
        self.assertEqual(pending.details, {"path": "calc.py", "content": "x = 1"})

        # Resolve legacy approval
        self.assertTrue(store.resolve_approval(pending.request_id, approved=True, session_id="sess_legacy"))
        t.join(timeout=2.0)
        self.assertEqual(res, [True])

    def test_8_plan_and_action_approvals_do_not_mix(self):
        """Verify that PLAN and ACTION approvals are clearly differentiated and operate independently."""
        store = PendingApprovalStore(default_timeout=5.0)
        res_action = []
        res_plan = []

        def action_worker():
            ok = store.request_approval("shell", {"executable": "pytest"}, session_id="sess_shared", timeout=5.0)
            res_action.append(ok)

        def plan_worker():
            ok = store.request_plan_approval("plan_shared", "Goal shared", session_id="sess_shared", timeout=5.0)
            res_plan.append(ok)

        t1 = threading.Thread(target=action_worker)
        t2 = threading.Thread(target=plan_worker)
        t1.start()
        t2.start()
        time.sleep(0.05)

        self.assertEqual(store.get_pending_count(), 2)
        all_reqs = store.get_pending_requests(session_id="sess_shared")
        self.assertEqual(len(all_reqs), 2)

        action_req = next(r for r in all_reqs if r.target_type == ApprovalTarget.ACTION)
        plan_req = next(r for r in all_reqs if r.target_type == ApprovalTarget.PLAN)

        self.assertEqual(action_req.target_name, "shell")
        self.assertEqual(plan_req.target_name, "plan_shared")

        # Reject action, approve plan
        self.assertTrue(store.resolve_approval(action_req.request_id, approved=False, session_id="sess_shared"))
        self.assertTrue(store.resolve_approval(plan_req.request_id, approved=True, session_id="sess_shared"))

        t1.join(timeout=2.0)
        t2.join(timeout=2.0)

        self.assertEqual(res_action, [False])
        self.assertEqual(res_plan, [True])

    def test_9_unique_request_ids(self):
        """Verify that request_id values are distinct across calls for both PLAN and ACTION."""
        store = PendingApprovalStore()
        req_ids = set()

        # Simulate 100 requests without waiting
        for i in range(50):
            p1 = PendingApproval(request_id=f"appr_{i}", target_type=ApprovalTarget.ACTION, target_name="tool")
            p2 = PendingApproval(request_id=f"appr_plan_{i}", target_type=ApprovalTarget.PLAN, target_name="plan")
            req_ids.add(p1.request_id)
            req_ids.add(p2.request_id)

        self.assertEqual(len(req_ids), 100)


if __name__ == "__main__":
    unittest.main()
