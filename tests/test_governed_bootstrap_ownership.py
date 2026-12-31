"""Ownership review is not a waiver of the bootstrap lineage gate."""
from unittest import TestCase
from unittest.mock import Mock, patch

from navigan.modules.environment_management.bootstrap_contract import BootstrapContractError, digest
from navigan.modules.environment_management.bootstrap_control import governed_required
from navigan.modules.environment_management.bootstrap_ownership import (
    REQUESTED, RECORDED, latest_review, ownership_facts, submit_review, registered_retirement, approved_retirement,
)
import test_governed_bootstrap_contract as fixture


class OwnershipTests(TestCase):
    def setUp(self):
        f = fixture.GovernedBootstrapContractTests()
        f.setUp()
        self.request, self.conn = f.request, f.connection
        self.conn["reconnect_after"] = "CAC-" + "0" * 32
        self.db, self.service = Mock(), Mock()
        self.facts = {"previousOwnership": True, "recordedDiscoveryRevocation": True,
                      "priorBootstrapRecord": False, "priorGovernedLineage": False,
                      "historicalConnectionSha256": digest(None), "stateRetirementVerified": False}
        self.request_body = {"action": "requestOwnershipReview", "version": 2, "evidenceReference": "CHG-123"}
        self.review_body = {"action": "recordOwnershipReview", "version": 2, "reviewId": "123",
                            "outcome": "STATE_RETIREMENT_EVIDENCE_REQUIRED"}

    def responses(self, latest=None):
        self.db.execute.return_value.fetchone.side_effect = [{"n": 1, "verified": True}, None, None, latest]

    def pending(self):
        return {"history_id": 123, "status": REQUESTED, "performed_by": "ce",
                "details": {"factsSha256": digest(self.facts), "evidenceReference": "CHG-123"}}

    def test_discovery_revocation_is_not_state_retirement(self):
        self.responses()
        self.assertEqual(ownership_facts(self.db, self.request, self.conn), self.facts)

    def test_prior_remediation_alone_is_historical(self):
        self.conn.pop("reconnect_after")
        self.db.execute.return_value.fetchone.side_effect = [{"n": 0, "verified": False}, {"found": True}, None]
        facts = ownership_facts(self.db, self.request, self.conn)
        self.assertTrue(facts["previousOwnership"])
        self.assertTrue(facts["priorBootstrapRecord"])
        self.assertFalse(facts["stateRetirementVerified"])

    def test_submit_only_binds_current_request_and_safe_ticket(self):
        self.responses()
        submit_review(self.db, self.service, self.request, self.conn, self.request_body, "ce")
        args = self.service._history.call_args.args
        self.assertEqual(args[:2], (self.request["requestId"], REQUESTED))
        self.assertEqual(args[2]["connectionId"], self.conn["connection_id"])
        self.assertEqual(args[2]["evidenceReference"], "CHG-123")
        self.assertFalse(args[2]["facts"]["stateRetirementVerified"])

    def test_pending_submission_replay_is_not_another_event(self):
        self.responses(self.pending())
        submit_review(self.db, self.service, self.request, self.conn, self.request_body, "ce")
        self.service._history.assert_not_called()

    def test_reject_raw_state_or_url_in_ticket(self):
        self.responses()
        with self.assertRaisesRegex(BootstrapContractError, "INVALID_EVIDENCE_REFERENCE"):
            submit_review(self.db, self.service, self.request, self.conn,
                          self.request_body | {"evidenceReference": "https://private/state"}, "ce")
        self.service._history.assert_not_called()

    def test_independent_architect_records_blocking_finding(self):
        self.responses(self.pending())
        submit_review(self.db, self.service, self.request, self.conn, self.review_body, "pa")
        args = self.service._history.call_args.args
        self.assertEqual(args[:2], (self.request["requestId"], RECORDED))
        self.assertEqual(args[2]["outcome"], "STATE_RETIREMENT_EVIDENCE_REQUIRED")
        self.assertFalse(args[2]["facts"]["stateRetirementVerified"])

    def test_reject_self_review_stale_reference_or_fabricated_approval(self):
        for actor, change, error in [
            ("ce", {}, "INDEPENDENT_REVIEW_REQUIRED"),
            ("pa", {"reviewId": "124"}, "OWNERSHIP_REVIEW_CHANGED"),
            ("pa", {"outcome": "APPROVED"}, "INVALID_REVIEW_OUTCOME"),
            ("pa", {"version": 99}, "BOOTSTRAP_CONTEXT_CHANGED"),
        ]:
            with self.subTest(actor=actor, change=change):
                self.responses(self.pending())
                with self.assertRaisesRegex(BootstrapContractError, error):
                    submit_review(self.db, self.service, self.request, self.conn, self.review_body | change, actor)
        self.service._history.assert_not_called()

    def test_current_facts_must_match_reviewed_snapshot(self):
        pending = self.pending()
        pending["details"]["factsSha256"] = "a" * 64
        self.responses(pending)
        with self.assertRaisesRegex(BootstrapContractError, "OWNERSHIP_REVIEW_CHANGED"):
            submit_review(self.db, self.service, self.request, self.conn, self.review_body, "pa")
        self.service._history.assert_not_called()

    def test_latest_review_public_projection_has_no_old_tenant_data(self):
        previous = self.pending()
        previous["details"]["oldCustomerId"] = "PRIVATE"
        self.db.execute.return_value.fetchone.return_value = previous
        projection = latest_review(self.db, self.request, self.conn)
        self.assertEqual(projection["status"], "AWAITING_REVIEW")
        self.assertNotIn("PRIVATE", str(projection))

    def test_approved_no_run_is_fenced_and_review_persists_after_release_disabled(self):
        for config in [{}, {"NAVIGAN_BOOTSTRAP_RELEASE": "enabled"}]:
            with patch.dict("os.environ", config, clear=True), patch(
                "navigan.modules.environment_management.bootstrap_control.governed_run", return_value=None
            ):
                self.db.execute.return_value.fetchone.side_effect = [{"found": 1}]
                self.assertTrue(governed_required(self.db, request_id=self.request["requestId"]))
                self.assertIn("OWNERSHIP_REVIEW_REQUESTED", self.db.execute.call_args.args[0])


    def registry(self):
        return {"requestId": self.request["requestId"], "requestVersion": self.request["version"],
                "accountId": self.request["accountId"], "customerId": self.request["customerId"],
                "region": self.request["region"], "connectionId": self.conn["connection_id"],
                "previousConnectionId": self.conn["reconnect_after"], "receiptSha256": "a"*64,
                "stateSha256": "b"*64, "kmsKeyArn": f"arn:aws:kms:{self.request['region']}:{self.request['accountId']}:key/1234",
                "custodianActor": "custodian"}

    def test_positive_requires_trusted_record_and_independent_actor(self):
        registry = self.registry()
        body = {"action": "confirmOwnershipRetirement", "version": 2, "reviewId": "123",
                "evidenceSha256": digest(registry)}
        for trusted, actor, error in [(None, "pa", "OWNERSHIP_RETIREMENT_EVIDENCE_REQUIRED"),
                                      (registry, "custodian", "INDEPENDENT_REVIEW_REQUIRED"),
                                      (registry, "ce", "INDEPENDENT_REVIEW_REQUIRED")]:
            self.responses(self.pending())
            with patch("navigan.modules.environment_management.bootstrap_ownership.registered_retirement",
                       return_value=trusted), self.assertRaisesRegex(BootstrapContractError, error):
                submit_review(self.db, self.service, self.request, self.conn, body, actor)
        self.service._history.assert_not_called()
        self.responses(self.pending())
        with patch("navigan.modules.environment_management.bootstrap_ownership.registered_retirement",
                   return_value=registry):
            submit_review(self.db, self.service, self.request, self.conn, body, "pa")
        event = self.service._history.call_args.args[2]
        self.assertEqual(event["outcome"], "RETIREMENT_VERIFIED")
        self.assertEqual(event["retirementEvidenceSha256"], digest(registry))
        review = {"status":"REVIEW_RECORDED","outcome":"RETIREMENT_VERIFIED","reviewId":"124",
                  "actor":"pa","reviewRequestedBy":"ce","factsSha256":digest(self.facts),
                  "retirementEvidenceSha256":digest(registry)}
        proof = approved_retirement(self.request, self.conn, self.facts, registry, review)
        self.assertEqual(proof["receiptSha256"], registry["receiptSha256"])
        from navigan.modules.environment_management.bootstrap_contract import validate_fresh_scope
        validate_fresh_scope(self.request, self.conn, historical_ownership=True,
                             approved_lineage_exists=False, mandatory_names_present=False,
                             retirement_proof=proof)
        for field, bad in [("accountId","000000000000"),("requestVersion",3),("reviewer","custodian")]:
            with self.assertRaises(BootstrapContractError):
                validate_fresh_scope(self.request, self.conn, historical_ownership=True,
                                     approved_lineage_exists=False, mandatory_names_present=False,
                                     retirement_proof=proof | {field:bad})
        self.assertIsNone(approved_retirement(self.request, self.conn,
                        self.facts | {"historicalConnectionSha256":"f"*64}, registry, review))
        with self.assertRaisesRegex(BootstrapContractError,"OWNERSHIP_RECONCILIATION_REQUIRED"):
            validate_fresh_scope(self.request, self.conn, historical_ownership=True,
                                 approved_lineage_exists=True, mandatory_names_present=False,
                                 retirement_proof=proof)

    def test_existing_governed_lineage_always_blocks_even_if_registry_exists(self):
        self.assertIsNone(registered_retirement(self.db, self.request, self.conn,
                          self.facts | {"priorGovernedLineage": True}))
        self.db.execute.assert_not_called()
