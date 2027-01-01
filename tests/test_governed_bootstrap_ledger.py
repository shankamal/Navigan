import unittest
from unittest.mock import Mock
from dataclasses import asdict

import test_governed_bootstrap_contract as fixtures
import test_governed_bootstrap_dispatch as dispatch_fixtures
from navigan.modules.environment_management.bootstrap_contract import BootstrapContractError
from navigan.modules.environment_management.bootstrap_ledger import BootstrapLedger


class LedgerTests(unittest.TestCase):
    def setUp(self):
        fixture = dispatch_fixtures.DispatchTests()
        fixture.setUp()
        self.binding = fixture.binding
        self.dispatch = fixture.dispatch
        self.db = Mock()
        self.ledger = BootstrapLedger(self.db, self.binding, "ce")
        self.row = asdict(self.binding) | {"status": "READY_TO_PLAN", "version": 2,
                    "binding_sha256": self.binding.identity, "initiated_by": "ce", "plan_generation": 1}
        self.db.execute.return_value.fetchone.side_effect = [self.row, {"version": 3}]

    def test_intent_records_immutable_attempt_and_cas(self):
        result = self.ledger.dispatch_intent(self.dispatch, 2)
        self.assertEqual(result, {"status": "PLAN_STARTING", "version": 3})
        statements = self.db.execute.call_args_list
        self.assertIn("FOR UPDATE", statements[0].args[0])
        self.assertIn("bootstrap_execution_attempts", statements[1].args[0])
        self.assertIn(self.dispatch.identity, statements[1].args[1])
        self.assertIn("WHERE request_id=%s AND version=%s AND status=%s", statements[2].args[0])
        self.assertIn("bootstrap_execution_events", statements[3].args[0])

    def test_stale_version_never_inserts_attempt(self):
        with self.assertRaisesRegex(BootstrapContractError, "CONCURRENT_UPDATE"):
            self.ledger.dispatch_intent(self.dispatch, 1)
        self.assertEqual(self.db.execute.call_count, 1)

    def test_cross_scope_mismatch_never_inserts_attempt(self):
        self.row["customer_id"] = "CUS-other"
        with self.assertRaisesRegex(BootstrapContractError, "RUN_SCOPE_MISMATCH"):
            self.ledger.dispatch_intent(self.dispatch, 2)
        self.assertEqual(self.db.execute.call_count, 1)

    def test_authorization_confirmation_does_not_write_verified_grant(self):
        self.row["status"] = "AWAITING_PLAN_AUTHORIZATION"
        result = self.ledger.confirm_authorization("PLAN", 2, "a"*64)
        self.assertEqual(result["status"], "READY_TO_PLAN")
        self.assertFalse(any("bootstrap_execution_grants" in call.args[0] for call in self.db.execute.call_args_list))

    def test_failed_cas_does_not_write_transition_event(self):
        self.db.execute.return_value.fetchone.side_effect = [self.row, None]
        with self.assertRaisesRegex(BootstrapContractError, "CONCURRENT_UPDATE"):
            self.ledger.dispatch_intent(self.dispatch, 2)
        self.assertFalse(any("bootstrap_execution_events" in call.args[0] for call in self.db.execute.call_args_list))
