"""No AWS calls: operator receipt and transaction scope checks."""
import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import Mock
from datetime import datetime, timezone

spec = importlib.util.spec_from_file_location("retirement", Path(__file__).resolve().parents[1] / "scripts/register-bootstrap-retirement.py")
reg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reg)


def receipt():
    return dict(accountId="123456789012", archivedStateSha256="a"*64, awsWrites=0,
                custodianConfirmedNoOtherActiveStateOrAutomation=True, legacyManagedRolesAbsent=True,
                managedResourceCount=2, operation="LEGACY_LOCAL_WORKSPACE_ARCHIVED_FOR_REVIEW", originalWorkspaceAbsent=True,
                recordedAt=datetime.now(timezone.utc).isoformat(), region="ap-south-1", retainedKmsAlias="alias/test",
                retainedKmsKeyId="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", retainedKmsVerifiedEnabled=True,
                reviewRequired=True, schemaVersion=1, stateLineage="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                stateSerial=1, stateSha256="a"*64, terraformOperations=0, verifiedAwsPrincipalSha256="c"*64)


def raw(d):
    return (json.dumps(d, sort_keys=True, indent=2)+"\n").encode()


class RegistrationTests(unittest.TestCase):
    def test_receipt_exact_digest_and_certified_flags(self):
        d = receipt()
        self.assertEqual(reg.parse_receipt(raw(d), reg.sha(raw(d))), d)
        with self.assertRaisesRegex(ValueError, "DIGEST_MISMATCH"):
            reg.parse_receipt(raw(d), "f"*64)
        d["awsWrites"] = 1
        with self.assertRaisesRegex(ValueError, "RETIREMENT_INCOMPLETE"):
            reg.parse_receipt(raw(d), reg.sha(raw(d)))

    def test_preview_does_not_write_and_rejects_other_lineage(self):
        row = dict(request_id="BRQ-"+"a"*32, account_id="123456789012", customer_id="CUS-test",
                   region="ap-south-1", connection_id="CAC-new", version=2, previous_connection_id="CAC-old")
        actor="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        def check(query, execute):
            return reg.registration(query, execute, receipt(), "d"*64, row["request_id"], actor)
        write=Mock()
        result=check(Mock(side_effect=[[row], [{"installed": False}]]), write)
        self.assertEqual(result["request_version"], 2)
        write.assert_not_called()
        with self.assertRaisesRegex(ValueError, "EXISTING_GOVERNED_LINEAGE"):
            check(Mock(side_effect=[[row], [{"installed": True}], [{"lineage_id":"existing"}]]), write)
        with self.assertRaisesRegex(ValueError, "NOT_VERIFIED"):
            check(Mock(return_value=[]), write)
        write.assert_not_called()

    def test_write_denies_runtime_registry_mutation_privilege(self):
        row = dict(request_id="BRQ-"+"a"*32, account_id="123456789012", customer_id="CUS-test",
                   region="ap-south-1", connection_id="CAC-new", version=2, previous_connection_id="CAC-old")
        write=Mock()
        query=Mock(side_effect=[[row], [dict(owner_insert=True, api_insert=False, api_select=True, prod_write=True, prod_select=True)]])
        with self.assertRaisesRegex(ValueError, "REGISTRY_PRIVILEGES"):
            reg.registration(query, write, receipt(), "d"*64, row["request_id"],
                             "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", commit=True)
        self.assertEqual(write.call_count,1)
        self.assertIn("pg_advisory_xact_lock",write.call_args.args[0])
