"""Planning must never grant execution authority or resolve assessment findings."""

import copy
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from navigan.modules.migration_management.models import UpdateMigration
from navigan.modules.migration_management.repository import Repository as SqlRepository, serialize
from navigan.modules.migration_management.service import Service
from navigan.shared.errors import ApiError
from test_migration_service import Access, Repository, create_body


def draft():
    return {
        "mode": "SELECTED_WORKLOADS",
        "assessmentVersion": 2,
        "inventoryDigest": "a" * 64,
        "resources": [
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "namespace": "retailflow",
                "name": "retailflow-api",
                "treatment": "MIGRATE",
                "dependency": False,
            }
        ],
        "remediations": [
            {
                "findingIndex": 0,
                "owner": "App owner",
                "targetMapping": "EBS CSI",
                "evidenceReference": "artifact:restore-test",
                "status": "EVIDENCE_ATTACHED",
            }
        ],
    }


def setup_planning(status="APPROVED"):
    repo = Repository()
    service = Service(repo, Access("creator", {"migration.create", "migration.edit"}), "corr-plan")
    created = service.create(create_body())
    identifier = created["migrationId"]
    repo.rows[identifier]["status"] = status
    repo.get_assessment = MagicMock(
        return_value={
            "assessment": {
                "assessmentVersion": 2,
                "migrationVersion": 1,
                "inventoryDigest": "a" * 64,
                "findings": [{"severity": "BLOCKER", "message": "Storage mapping required"}],
            }
        }
    )
    repo.get_source_inventory = MagicMock(
        return_value={
            "inventory": {
                "inventoryDigest": "a" * 64,
                "resources": draft()["resources"],
            }
        }
    )
    repo.require_planning_configuration = MagicMock()
    body = UpdateMigration.model_validate(
        {"version": 1, "planningDraft": draft(), "changeReason": "Plan application migration"}
    ).model_dump(mode="json", exclude_none=True)
    return repo, service, identifier, body


@pytest.mark.parametrize("strategy", ["UNDECIDED", "DATA_MIGRATION_HANDLED_SEPARATELY"])
def test_planning_persists_without_changing_assessment_scope_or_approval(strategy):
    repo, service, identifier, body = setup_planning()
    body["planningDraft"]["dataStrategy"] = strategy
    body = UpdateMigration.model_validate(body).model_dump(mode="json", exclude_none=True)
    original = copy.deepcopy(repo.rows[identifier])
    report = copy.deepcopy(repo.get_assessment.return_value)
    result = service.update(identifier, body)
    assert result["planningDraft"]["dataStrategy"] == "DATA_MIGRATION_HANDLED_SEPARATELY"
    assert result["planningDraft"]["resources"][0]["name"] == "retailflow-api"
    assert result["planningDraft"]["remediations"][0]["status"] == "EVIDENCE_ATTACHED"
    assert result["version"] == 2
    for column in (
        "status",
        "migration_scope",
        "source_configuration",
        "target_configuration",
        "execution_mode",
    ):
        assert repo.rows[identifier][column] == original[column]
    assert result["executionMode"] == "ASSESSMENT_ONLY"
    assert repo.get_assessment.return_value == report
    assert repo.saved[-1] == ("MIGRATION_PLANNING_UPDATED", "corr-plan", False)


def test_unchanged_planning_save_keeps_version_and_skips_audit():
    repo, service, identifier, body = setup_planning()
    saved = service.update(identifier, body)
    writes = list(repo.saved)

    repeated = {
        **body, "version": saved["version"], "changeReason": "Continue to files",
    }
    assert service.update(identifier, repeated) == saved
    assert repo.saved == writes

    repeated["planningDraft"]["resources"][0]["treatment"] = "RECREATE"
    changed = service.update(identifier, repeated)
    assert changed["version"] == saved["version"] + 1
    assert len(repo.saved) == len(writes) + 1


@pytest.mark.parametrize(
    "edit,code",
    [
        (lambda b: b.update(version=99), "CONCURRENT_UPDATE"),
        (lambda b: b.update(name="Changed request"), "PLANNING_UPDATE_ONLY"),
        (lambda b: b["planningDraft"].update(assessmentVersion=1), "PLANNING_EVIDENCE_CHANGED"),
        (lambda b: b["planningDraft"].update(inventoryDigest="b" * 64), "PLANNING_EVIDENCE_CHANGED"),
        (
            lambda b: b["planningDraft"]["resources"][0].update(namespace="another-customer"),
            "RESOURCE_OUTSIDE_INVENTORY",
        ),
        (lambda b: b["planningDraft"]["remediations"][0].update(findingIndex=5), "FINDING_NOT_FOUND"),
    ],
)
def test_rejects_unsafe_planning_updates(edit, code):
    repo, service, identifier, body = setup_planning()
    edit(body)
    with pytest.raises(ApiError) as error:
        service.update(identifier, body)
    assert error.value.code == code
    assert repo.rows[identifier]["version"] == 1


@pytest.mark.parametrize("status", ["DRAFT", "DISCOVERING", "ASSESSING", "CANCELLED"])
def test_planning_requires_completed_assessment(status):
    _, service, identifier, body = setup_planning(status)
    with pytest.raises(ApiError) as error:
        service.update(identifier, body)
    assert error.value.code == "ASSESSMENT_REQUIRED"


def test_planning_still_requires_edit_permission_and_customer_access():
    repo, _, identifier, body = setup_planning()
    with pytest.raises(ApiError) as error:
        Service(repo, Access("creator", set()), "corr").update(identifier, body)
    assert error.value.status == 403
    repo.rows[identifier]["customer_id"] = "CUS-other"
    with pytest.raises(ApiError) as error:
        Service(repo, Access("creator", {"migration.edit"}), "corr").update(identifier, body)
    assert error.value.status == 403


@pytest.mark.parametrize('change,code', [
    ('none', None),
    ('expired', 'STORAGE_MAPPING_EVIDENCE_STALE'),
    ('wrong-target', 'STORAGE_MAPPING_EVIDENCE_STALE'),
    ('wrong-assessment', 'STORAGE_MAPPING_EVIDENCE_STALE'),
    ('unknown-class', 'STORAGE_MAPPING_EVIDENCE_INSUFFICIENT'),
    ('no-driver', 'STORAGE_MAPPING_EVIDENCE_INSUFFICIENT'),
    ('small-capacity', 'STORAGE_MAPPING_EVIDENCE_INSUFFICIENT'),
    ('retired-claim', 'STORAGE_MAPPING_EVIDENCE_INSUFFICIENT'),
])
def test_storage_review_requires_current_target_and_supported_claim(monkeypatch, change, code):
    monkeypatch.setenv('MIGRATION_SOURCE_FIRST_ENABLED', 'true')
    repo, service, identifier, body = setup_planning()
    target = 'CLU-test'
    repo.rows[identifier]['target_configuration'] = {'clusterId': target}
    now = datetime.now(timezone.utc)
    snapshot = dict(naviganClusterId=target, source='CLUSTER_MANAGEMENT_CONNECTOR',
                    observedAt=(now - timedelta(minutes=2)).isoformat(),
                    expiresAt=(now + timedelta(minutes=1)).isoformat(),
                    storageClasses=['target-storage'], csiDrivers=['ebs.csi.aws.com'],
                    storageClassDetails=[dict(name='target-storage', provisioner='ebs.csi.aws.com',
                                              volumeBindingMode='WaitForFirstConsumer')])
    assessment = dict(targetClusterId=target, assessmentVersion=2, snapshot=snapshot)
    repo.get_target_assessment = MagicMock(return_value={'assessment': assessment})
    claim = dict(apiVersion='v1', kind='PersistentVolumeClaim', namespace='retailflow', name='data-postgres-0')
    repo.get_source_inventory.return_value['inventory']['resources'].append({
        **claim, 'requestedStorage': '8Gi', 'accessModes': ['ReadWriteOnce'],
    })
    draft = body['planningDraft']
    planned_claim = {**claim, 'dependency': True, 'treatment': 'RECREATE'}
    mapping = dict(namespace='retailflow', sourceClaim=claim['name'], targetStorageClass='target-storage',
                   targetCapacity='8Gi', targetAccessMode='ReadWriteOnce', status='REVIEWED')
    draft.update(workflow='SOURCE_FIRST', resources=[*draft['resources'], planned_claim], storageMappings=[mapping])
    if change == 'expired':
        snapshot['expiresAt'] = (now - timedelta(minutes=1)).isoformat()
    elif change == 'wrong-target':
        snapshot['naviganClusterId'] = 'CLU-other'
    elif change == 'wrong-assessment':
        assessment['assessmentVersion'] = 1
    elif change == 'unknown-class':
        mapping['targetStorageClass'] = 'unobserved'
    elif change == 'no-driver':
        snapshot['csiDrivers'] = []
    elif change == 'small-capacity':
        mapping['targetCapacity'] = '4Gi'
    elif change == 'retired-claim':
        planned_claim['treatment'] = 'RETIRE'

    if code:
        with pytest.raises(ApiError) as error:
            service.update(identifier, body)
        assert error.value.code == code
        assert repo.rows[identifier]['version'] == 1
    else:
        result = service.update(identifier, body)
        assert result['planningDraft']['storageMappings'] == [mapping]
        assert result['executionMode'] == 'ASSESSMENT_ONLY'


@pytest.mark.parametrize(
    "field,value", [("status", "VERIFIED"), ("status", "RESOLVED"), ("treatment", "EXECUTE")]
)
def test_planning_cannot_self_verify(field, value):
    value_draft = draft()
    value_draft["remediations"][0][field] = value
    with pytest.raises(ValidationError):
        UpdateMigration.model_validate(
            {"version": 1, "planningDraft": value_draft, "changeReason": "Update draft"}
        )


def test_evidence_status_requires_reference_and_duplicate_entries_are_rejected():
    value = draft()
    value["remediations"][0]["evidenceReference"] = ""
    with pytest.raises(ValidationError, match="evidence reference"):
        UpdateMigration.model_validate({"version": 1, "planningDraft": value, "changeReason": "Update draft"})
    value = draft()
    value["resources"].append(value["resources"][0])
    with pytest.raises(ValidationError, match="unique"):
        UpdateMigration.model_validate({"version": 1, "planningDraft": value, "changeReason": "Update draft"})


def test_rejects_migrating_source_nodes():
    repo, service, identifier, body = setup_planning()
    node = {
        "apiVersion": "v1",
        "kind": "Node",
        "name": "source-node",
        "treatment": "MIGRATE",
        "dependency": False,
    }
    body["planningDraft"]["resources"] = [node]
    repo.get_source_inventory.return_value["inventory"]["resources"] = [node]
    with pytest.raises(ApiError) as error:
        service.update(identifier, body)
    assert error.value.code == "SOURCE_NODE_NOT_PORTABLE"


def test_configuration_comparison_rejects_stale_target_even_with_matching_inventory():
    db = MagicMock()
    repo = SqlRepository(db, MagicMock())
    current = {
        "source_configuration": {"sourceClusterId": "SRC-demo"},
        "target_configuration": {"clusterId": "CLU-target"},
        "migration_scope": {"namespaces": ["retailflow"]},
    }
    db.execute.return_value.fetchone.return_value = {"snapshot": serialize(current)}
    repo.require_planning_configuration("MIG-demo", 3, current)
    current["target_configuration"] = {"clusterId": "CLU-different"}
    with pytest.raises(ApiError) as error:
        repo.require_planning_configuration("MIG-demo", 3, current)
    assert error.value.code == "PLANNING_REASSESSMENT_REQUIRED"
