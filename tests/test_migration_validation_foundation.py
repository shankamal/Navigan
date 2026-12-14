from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from navigan.modules.migration_management import validation_plans as vp
from navigan.modules.migration_management import validation_jobs as vj
from navigan.modules.migration_management.handler import route_of
from navigan.modules.migration_management.validation_contracts import (
    ValidationBinding, ValidationPlan, ValidationTask,
)
from navigan.shared.errors import ApiError

MIG = 'MIG-' + '1'*32
VAL = 'VAL-' + '2'*32
WS = 'AWS-' + '3'*32
A = 'a'*64
NOW = datetime.now(timezone.utc)


def prepared():
    binding = ValidationBinding(platformInstanceId='DEV',customerId='CUS-test',environmentId='ENV-test',
        migrationId=MIG,migrationVersion=1,sourceClusterId='SRC-test',assessmentVersion=1,sourceInventoryDigest=A,
        targetClusterId='CLU-test',targetPlatform='EKS',targetIdentityDigest=A,targetInventoryDigest=A,
        workspaceId=WS,exportId='EXP-test',exportManifestDigest=A,scopeDigest=A,mappingDigest=A,
        renderedManifestDigest=A,dataStrategy='DATA_MIGRATION_HANDLED_SEPARATELY')
    plan = ValidationPlan(planId=VAL,version=1,binding=binding,tasks=[ValidationTask(taskId='storage',capability='STORAGE',inputDigest=A,validationMode='ISOLATED')],
                          createdAt=NOW-timedelta(minutes=2),validUntil=NOW+timedelta(minutes=30))
    return dict(plan_id=VAL,status='DRAFT',prepared_plan=plan.model_dump(mode='json'),plan_digest=plan.plan_digest(),
                created_by='maker',submitted_by=None,approved_by=None,approved_plan_digest=None)


def assert_code(code, fn, *args, **kwargs):
    with pytest.raises(ApiError) as err:
        fn(*args, **kwargs)
    assert err.value.code == code


@pytest.mark.parametrize('method,suffix,route', [('POST','', 'validation_plan_create'),('GET','', 'validation_plan_list'),
    ('GET','/'+VAL,'validation_plan_get'),('POST','/'+VAL+'/submit','validation_plan_submit'),
    ('POST','/'+VAL+'/approve','validation_plan_approve'),('POST','/'+VAL+'/execute','validation_plan_execute'),
    ('POST','/'+VAL+'/cancel','validation_plan_cancel')])
def test_validation_routes(method,suffix,route):
    assert route_of(method,f'/api/v1/migrations/{MIG}/validation-plans{suffix}')[0] == route


def test_browser_cannot_supply_trusted_plan_or_evidence():
    with pytest.raises(ValidationError):
        vp.CreateValidationDraft(version=1,workspaceId=WS,prepared_plan={})
    with pytest.raises(ValidationError):
        vp.ValidationPlanAction(version=1,reason='submit',outcome='PASSED')


def test_unprepared_draft_cannot_submit():
    row = prepared()
    row.update(prepared_plan=None,plan_digest=None)
    assert_code('VALIDATION_PREPARATION_REQUIRED',vp.transition,row,'submit','maker',None,NOW)


def test_exact_plan_digest_required():
    row=prepared()
    assert_code('VALIDATION_PLAN_DIGEST_MISMATCH',vp.transition,row,'submit','maker',A,NOW)
    assert vp.transition(row,'submit','maker',row['plan_digest'],NOW)=='SUBMITTED'


@pytest.mark.parametrize("state, blocker", [
    ("fresh", None),
    ("historical", "VALIDATION_CONTEXT_CHANGED"),
    ("expired_plan", "VALIDATION_PLAN_EXPIRED"),
    ("stale_evidence", "VALIDATION_TARGET_STALE"),
    ("reassessed", "VALIDATION_TARGET_EVIDENCE_CHANGED"),
    ("worker_unavailable", "VALIDATION_EXECUTOR_UNAVAILABLE"),
])
def test_list_only_offers_dry_run_for_current_actionable_plan(monkeypatch, state, blocker):
    monkeypatch.delenv("MIGRATION_TARGET_VALIDATOR_REGISTRY_ENABLED", raising=False)
    monkeypatch.setenv("MIGRATION_RUNTIME_VALIDATION_ENABLED", "true")
    monkeypatch.setenv("MIGRATION_EKS_ADMISSION_ENABLED", "true")
    monkeypatch.setenv("MIGRATION_EKS_ADMISSION_TARGET_ID", "CLU-test")
    migration = {"version": 1, "target_configuration": {"clusterId": "CLU-test"}}
    snapshot = {
        "observedAt": (NOW - timedelta(minutes=1)).isoformat(),
        "inventoryExpiresAt": (NOW + timedelta(minutes=5)).isoformat(),
    }
    row = prepared()
    row.update(status="APPROVED", migration_id=MIG, version=3, context_digest=A,
               submitted_by="maker", approved_by="reviewer", approved_plan_digest=row["plan_digest"],
               context={"migrationVersion": 1, "targetClusterId": "CLU-test", "targetPlatform": "EKS",
                        "targetInventoryDigest": vp.digest(snapshot), "assessmentVersion": 1,
                        "targetMappingSelection": {}})
    assessment = {"targetClusterId": "CLU-test", "assessmentVersion": 1, "snapshot": snapshot}
    if state == "historical":
        migration["version"] += 1
    elif state == "expired_plan":
        row["prepared_plan"]["validUntil"] = (NOW - timedelta(seconds=1)).isoformat()
    elif state == "stale_evidence":
        snapshot["inventoryExpiresAt"] = (NOW - timedelta(seconds=1)).isoformat()
    elif state == "reassessed":
        snapshot["storageClasses"] = ["other-class"]
    elif state == "worker_unavailable":
        monkeypatch.setenv("MIGRATION_EKS_ADMISSION_ENABLED", "false")

    monkeypatch.setattr(vp, "authorize", lambda *args, **kwargs: migration)
    service = Mock()
    service.access.has.return_value = True
    service.repo.get_target_assessment.return_value = {"assessment": assessment}
    service.repo.db.execute.return_value.fetchall.return_value = [row]

    result, = vp.retrieve(service, MIG)["items"]

    assert result["admissionReadiness"]["blocker"] == blocker
    assert result["admissionReadiness"]["planExpiresAt"] == row["prepared_plan"]["validUntil"]
    assert result.get("admissionAction") == (None if blocker else "execute")
    assert result["status"] == "APPROVED"
    service.repo.get_target_assessment.assert_called_once_with(MIG)


def test_registration_binding_preserves_existing_plan_digests():
    row = prepared()
    plan = ValidationPlan.model_validate_json(vp.json_text(row['prepared_plan']))
    assert 'executorRegistrationDigest' not in plan.model_dump(mode='json')
    assert plan.plan_digest() == vp.digest(row['prepared_plan'])

    bound = plan.model_copy(update={'executorRegistrationDigest': 'b' * 64})
    assert bound.plan_digest() != plan.plan_digest()
    assert ValidationPlan.model_validate_json(bound.model_dump_json()).plan_digest() == bound.plan_digest()


def test_expired_plan_rejected():
    row=prepared()
    assert_code('VALIDATION_PLAN_EXPIRED',vp.transition,row,'submit','maker',row['plan_digest'],NOW+timedelta(hours=1))


@pytest.mark.parametrize('actor',['maker','submitter'])
def test_separation_of_duties(actor):
    row=prepared(); row.update(status='SUBMITTED',submitted_by='submitter')
    assert_code('SEPARATION_OF_DUTIES_REQUIRED',vp.transition,row,'approve',actor,row['plan_digest'],NOW)
    assert vp.transition(row,'approve','architect',row['plan_digest'],NOW)=='APPROVED'


def test_approved_plan_cannot_execute_without_adapter():
    row=prepared(); row.update(status='APPROVED',submitted_by='maker',approved_by='architect',approved_plan_digest=row['plan_digest'])
    assert_code('VALIDATION_EXECUTOR_UNAVAILABLE',vp.transition,row,'execute','maker',row['plan_digest'],NOW)


def test_prepared_eks_job_is_queued_with_exact_approved_digest(monkeypatch):
    monkeypatch.setenv('MIGRATION_RUNTIME_VALIDATION_ENABLED', 'true')
    monkeypatch.setenv('MIGRATION_EKS_ADMISSION_ENABLED', 'true')
    monkeypatch.setenv('MIGRATION_EKS_ADMISSION_TARGET_ID', 'CLU-test')
    row = prepared()
    context = {'workspaceId': WS, 'targetPlatform': 'EKS', 'targetClusterId': 'CLU-test',
               'targetMappingSelection': {'retainSourceNamespaces': True, 'images': []}}
    row.update(status='APPROVED', version=3, context=context, context_digest=vp.digest(context),
               submitted_by='maker', approved_by='architect', approved_plan_digest=row['plan_digest'])
    sealed = ValidationPlan.model_validate_json(vp.json_text(row['prepared_plan']))
    monkeypatch.setattr(vp, 'authorize', lambda *args, **kwargs: {})
    monkeypatch.setattr(vp, 'get_row', lambda *args, **kwargs: row)
    monkeypatch.setattr(vp, 'current_context', lambda *args: context)
    monkeypatch.setattr(vp, 'attach_source_preparation', lambda *args: context)
    monkeypatch.setattr(vp, 'require_prepared', lambda *args: sealed)
    monkeypatch.setattr(vp, 'public', lambda updated, access, registration=None: updated)
    monkeypatch.setattr(vp, 'audit', Mock())
    service = Mock()
    service.repo.db.execute.return_value.fetchone.side_effect = [
        {'plan_id': VAL}, {**row, 'status': 'QUEUED', 'version': 4},
    ]

    result = vp.change(service, MIG, VAL, 'execute', {'version': 3, 'planDigest': row['plan_digest']})

    assert result['status'] == 'QUEUED'
    inputs, update, enqueue = service.repo.db.execute.call_args_list
    assert 'validation_plan_inputs' in inputs.args[0]
    assert update.args[1][0] == 'QUEUED'
    assert enqueue.args[1][1:] == [VAL, sealed.plan_digest(), sealed.validUntil]


def test_cancel_draft_and_reject_wrong_transition():
    row=prepared()
    assert vp.transition(row,'cancel','maker',None,NOW)=='CANCELLED'
    assert_code('INVALID_VALIDATION_TRANSITION',vp.transition,row,'approve','architect',row['plan_digest'],NOW)


def test_feature_disabled_by_default(monkeypatch):
    monkeypatch.delenv('MIGRATION_RUNTIME_VALIDATION_ENABLED',raising=False)
    service=Mock()
    assert_code('ROUTE_NOT_FOUND',vp.authorize,service,MIG,'create')
    service.repo.get.assert_not_called()


def test_scope_rechecked_for_approval(monkeypatch):
    monkeypatch.setenv('MIGRATION_RUNTIME_VALIDATION_ENABLED','true')
    service=Mock(); service.repo.get.return_value={'customer_id':'CUS-test','created_by':'maker'}
    vp.authorize(service,MIG,'approve',lock=True)
    service.access.require.assert_called_once_with('migration.approve')
    service.access.require_customer.assert_called_once_with('CUS-test','maker')
    service.repo.get.assert_called_once_with(MIG,lock=True)


def test_no_adapter_no_claim():
    db=Mock()
    assert vj.claim(db) is None
    db.execute.assert_not_called()


def test_claim_uses_fenced_lease_and_only_queued_jobs():
    db=Mock()
    vj.claim(db,{'EKS':object()})
    sql,params=db.execute.call_args.args
    assert 'SKIP LOCKED' in sql and "j.status='QUEUED'" in sql
    assert 'approved_plan_digest=j.plan_digest' in sql
    assert params[0]==['EKS'] and len(params[1])==32


def test_lease_expiry_requires_cleanup_not_replay():
    db=Mock(); vj.require_reconciliation(db)
    sql,_=db.execute.call_args.args
    assert "status='CLEANUP_REQUIRED'" in sql
    assert 'lease_until<=now()' in sql
    assert "status='QUEUED'" not in sql


def test_prepared_plan_cannot_cross_migration_context():
    row=prepared()
    row.update(migration_id=MIG, context={'customerId':'CUS-other'})
    assert_code('VALIDATION_PLAN_BINDING_MISMATCH',vp.transition,row,'submit','maker',row['plan_digest'],NOW)
