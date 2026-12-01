from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from navigan.modules.migration_management import validation_plans as vp
from navigan.shared.errors import ApiError


@pytest.mark.parametrize('strategy,treatment,expected', [
    ('NO_PERSISTENT_DATA', 'MIGRATE', True),
    ('NO_PERSISTENT_DATA', 'RECREATE', True),
    ('NO_PERSISTENT_DATA', 'RETIRE', False),
    ('DATA_MIGRATION_HANDLED_SEPARATELY', 'MIGRATE', False),
])
def test_context_flags_selected_persistent_claims(monkeypatch, strategy, treatment, expected):
    now = datetime.now(timezone.utc)
    sha = 'a' * 64
    service = Mock()
    service.repo.get_assessment.return_value = {'assessment': {'inventoryDigest': sha, 'assessmentVersion': 1}}
    service.repo.get_source_inventory.return_value = {'inventory': {'inventoryDigest': sha}}
    service.repo.get_target_assessment.return_value = {'assessment': {
        'targetClusterId': 'CLU-test', 'assessmentVersion': 1,
        'snapshot': {'observedAt': (now-timedelta(minutes=1)).isoformat(),
                     'expiresAt': (now+timedelta(minutes=1)).isoformat()}}}
    monkeypatch.setattr(vp, 'read', lambda *args: {'sourceClusterId': 'SRC-test', 'inventoryDigest': sha, 'artifacts': []})
    resources = [
        {'apiVersion':'apps/v1', 'kind':'Deployment', 'namespace':'apps', 'name':'app', 'treatment':'MIGRATE'},
        {'apiVersion':'v1', 'kind':'PersistentVolumeClaim', 'namespace':'apps', 'name':'claim', 'treatment':treatment, 'dependency':True},
    ]
    migration = {'migration_id':'MIG-test', 'customer_id':'CUS-test', 'status':'ASSESSMENT_READY', 'version':1,
                 'target_platform':'EKS', 'target_configuration':{'clusterId':'CLU-test'},
                 'source_configuration':{'sourceClusterId':'SRC-test'},
                 'planning_draft':{'workflow':'SOURCE_FIRST','mode':'SELECTED_WORKLOADS','inventoryDigest':sha,
                                   'assessmentVersion':1,'resources':resources,'dataStrategy':strategy}}
    result = vp.current_context(service, migration, 'AWS-test')
    assert ('PERSISTENT_DATA_STRATEGY_CONFLICT' in result['preparationBlockers']) is expected
    assert result['dataStrategy'] == strategy


def test_prepared_plan_rejects_persisted_conflict():
    from navigan.modules.migration_management.validation_contracts import ValidationBinding, ValidationPlan, ValidationTask
    now = datetime.now(timezone.utc)
    sha = 'a' * 64
    binding = ValidationBinding(platformInstanceId='test',customerId='CUS-test',environmentId='ENV-test',migrationId='MIG-test',migrationVersion=1,
        sourceClusterId='SRC-test',assessmentVersion=1,sourceInventoryDigest=sha,targetClusterId='CLU-test',targetPlatform='EKS',
        targetIdentityDigest=sha,targetInventoryDigest=sha,workspaceId='AWS-test',exportId='EXP-test',exportManifestDigest=sha,
        scopeDigest=sha,mappingDigest=sha,renderedManifestDigest=sha,dataStrategy='NO_PERSISTENT_DATA')
    plan = ValidationPlan(planId='VAL-test',version=1,binding=binding,tasks=[ValidationTask(taskId='storage',capability='STORAGE',inputDigest=sha,validationMode='ISOLATED')],
        createdAt=now-timedelta(minutes=1),validUntil=now+timedelta(minutes=1))
    row = {'plan_id':plan.planId,'migration_id':'MIG-test','prepared_plan':plan.model_dump(mode='json'),
           'plan_digest':plan.plan_digest(),'context':{'preparationBlockers':['PERSISTENT_DATA_STRATEGY_CONFLICT']}}
    with pytest.raises(ApiError) as caught:
        vp.require_prepared(row,plan.plan_digest(),now)
    assert caught.value.code == 'VALIDATION_DATA_STRATEGY_CONFLICT'
