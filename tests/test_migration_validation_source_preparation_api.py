"""Exercise the existing draft API's scoped, version-pinned source inspection."""
import base64
from copy import deepcopy
import hashlib
import io
import json
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from navigan.modules.migration_management import validation_plans as vp
from navigan.modules.migration_management.artifact_workspace import canonical, storage_prefix
from navigan.modules.migration_management.validation_preparation import digest
from navigan.shared.errors import ApiError
from test_migration_validation_target_package import inputs

EXP = 'EXP-' + '1'*32
WS = 'AWS-' + '2'*32
BUCKET = 'private'
KMS = 'test-key'
OWNER = '123456789012'


def scenario(monkeypatch):
    args = inputs()
    context = deepcopy(args['context'])
    draft = args['planning_draft']
    context.update(workspaceId=WS, preparationBlockers=['TRUSTED_EXPORT_AND_RENDER_REQUIRED', 'AUTHORIZED_TARGET_EXECUTOR_REQUIRED'])
    migration = dict(migration_id=context['migrationId'], customer_id=context['customerId'],
                     target_platform=context['targetPlatform'], version=context['migrationVersion'], planning_draft=draft)
    prefix = storage_prefix(context['customerId'], context['migrationId'], WS)
    export = deepcopy(args['export'])
    export.update(exportId=EXP, workspaceId=WS, inventoryVersion=1)
    artifacts = deepcopy(args['workspace_artifacts'])
    bundle_bytes = canonical(args['read_bundle'].return_value)
    for a in artifacts:
        a['storage']['key'] = prefix + a['artifactId']
        if a['kind'] != 'IMAGE':
            a['storage'].update(sha256=hashlib.sha256(bundle_bytes).hexdigest(), sizeBytes=len(bundle_bytes))
    for a in export['artifacts']:
        a['storage'] = next(x['storage'] for x in artifacts if x['artifactId']==a['artifactId'])
    context['workspaceArtifactDigest'] = digest(sorted([{k:a.get(k) for k in ('artifactId','kind','status','storage')} for a in artifacts],key=lambda a:a['artifactId']))
    workspace = dict(workspaceId=WS,migrationId=context['migrationId'],customerId=context['customerId'],
                     sourceClusterId=context['sourceClusterId'],inventoryDigest=context['sourceInventoryDigest'],inventoryVersion=1,artifacts=artifacts,stale=False,jobs=[])
    service = Mock()
    service.deployment_context.return_value = (migration, dict(source_cluster_id=context['sourceClusterId'],customer_id=context['customerId'],delivery_configuration={'deploymentDiscovery':{'confirmations':[]}}))
    monkeypatch.setattr(vp,'read',lambda *a: workspace)
    monkeypatch.setattr(vp,'storage_configuration',lambda: (BUCKET,KMS,OWNER))
    client = Mock()
    key = prefix+'exports/'+EXP+'.json'
    export_bytes = canonical(export)
    objects = {key:('export-v1',export_bytes)}
    for a in artifacts:
        if a['kind'] != 'IMAGE': objects[a['storage']['key']] = (a['storage']['versionId'],bundle_bytes)
    def metadata(key):
        v,b = objects[key]
        return dict(VersionId=v,ContentLength=len(b),ServerSideEncryption='aws:kms',SSEKMSKeyId=KMS,ChecksumSHA256=base64.b64encode(hashlib.sha256(b).digest()).decode())
    def head(**kwargs):
        assert kwargs['Bucket']==BUCKET and kwargs['ExpectedBucketOwner']==OWNER and kwargs['ChecksumMode']=='ENABLED'
        return metadata(kwargs['Key'])
    def get(**kwargs):
        assert kwargs['Bucket']==BUCKET and kwargs['ExpectedBucketOwner']==OWNER
        v,b=objects[kwargs['Key']]
        assert kwargs['VersionId']==v
        return {**metadata(kwargs['Key']),'Body':io.BytesIO(b)}
    client.head_object.side_effect=head
    client.get_object.side_effect=get
    monkeypatch.setattr(vp,'s3_client',lambda **kw: client)
    return service,migration,context,workspace,client,key,objects,export


def test_exact_export_and_bundle_pins_and_redacted_coverage(monkeypatch):
    service,migration,context,_,client,key,_,_=scenario(monkeypatch)
    result=vp.attach_source_preparation(service,migration,context,EXP)
    report=result['sourcePreparation']
    assert report['coverage']['admissionShapeVerified']==1
    assert report['status']=='SOURCE_COVERAGE_SNAPSHOT'
    assert not report['coverage']['targetReady']
    assert result['preparationBlockers']==context['preparationBlockers']
    assert client.head_object.call_count==1
    assert client.get_object.call_count==2
    assert client.get_object.call_args_list[0].kwargs['Key']==key
    assert client.get_object.call_args_list[0].kwargs['VersionId']=='export-v1'
    public=json.dumps(result)
    assert key not in public and 'contentBase64' not in public and 'versionId' not in public
    assert 'sourcePreparation' not in context


def test_current_source_export_survives_migration_version_advance(monkeypatch):
    service, migration, context, _, _, _, _, _ = scenario(monkeypatch)
    migration['version'] += 1
    context['migrationVersion'] = migration['version']

    report = vp.source_preparation(service, migration, context, EXP)

    assert report['coverage']['admissionShapeVerified'] == 1
    assert report['coverage']['targetReady'] is False


def test_missing_dependency_visible_and_gate_preserved(monkeypatch):
    service,migration,context,_,_,_,_,_=scenario(monkeypatch)
    migration['planning_draft']['resources'].append(dict(apiVersion='v1',kind='ConfigMap',namespace='apps',name='missing',treatment='RECREATE'))
    context['scopeDigest']=digest(migration['planning_draft'])
    result=vp.attach_source_preparation(service,migration,context,EXP)
    assert result['sourcePreparation']['coverage']['missingByKind']=={'ConfigMap':1}
    assert 'SOURCE_PREPARATION_REVIEW_REQUIRED' in result['preparationBlockers']
    assert 'AUTHORIZED_TARGET_EXECUTOR_REQUIRED' in result['preparationBlockers']


@pytest.mark.parametrize('change,code', [('workspace','VALIDATION_WORKSPACE_STALE'),('job','VALIDATION_WORKSPACE_STALE'),('incomplete','VALIDATION_ARTIFACTS_INCOMPLETE'),('exportid','VALIDATION_EXPORT_INVALID')])
def test_scope_failures_before_s3(monkeypatch,change,code):
    service,migration,context,workspace,client,*_=scenario(monkeypatch)
    eid=EXP
    if change=='workspace': workspace['customerId']='other'
    if change=='job': workspace['jobs']=[{'status':'RUNNING'}]
    if change=='incomplete': context['preparationBlockers'].append('ARTIFACT_COLLECTION_INCOMPLETE')
    if change=='exportid': eid='../other'
    with pytest.raises(ApiError) as e: vp.source_preparation(service,migration,context,eid)
    assert e.value.code==code
    client.head_object.assert_not_called()


@pytest.mark.parametrize('field,value,code', [('migrationVersion',999,'VALIDATION_SOURCE_PREPARATION_FAILED'),('customerId','other','VALIDATION_SOURCE_PREPARATION_FAILED'),('exportId','EXP-other','VALIDATION_EXPORT_IDENTITY_MISMATCH'),('inventoryVersion',2,'VALIDATION_EXPORT_IDENTITY_MISMATCH')])
def test_export_binding_mismatch(monkeypatch,field,value,code):
    service,migration,context,_,client,key,objects,export=scenario(monkeypatch)
    export[field]=value
    objects[key]=('export-v1',canonical(export))
    with pytest.raises(ApiError) as e: vp.source_preparation(service,migration,context,EXP)
    assert e.value.code==code
    assert client.get_object.call_count==1


@pytest.mark.parametrize(('change', 'code'), [
    ('inventory', 'VALIDATION_EXPORT_INVENTORY_MISMATCH'),
    ('artifacts', 'VALIDATION_WORKSPACE_ARTIFACTS_CHANGED'),
])
def test_source_preparation_reports_stale_evidence_without_exposing_storage(monkeypatch, change, code):
    service, migration, context, workspace, client, key, objects, export = scenario(monkeypatch)
    if change == 'inventory':
        export['inventoryDigest'] = 'different-inventory'
        objects[key] = ('export-v1', canonical(export))
    else:
        workspace['artifacts'][0]['storage']['versionId'] = 'different-version'

    with pytest.raises(ApiError) as error:
        vp.source_preparation(service, migration, context, EXP)

    assert error.value.code == code
    assert key not in str(error.value)
    assert client.get_object.call_count == 1


def test_composite_or_bad_checksum_rejected(monkeypatch):
    service,migration,context,_,client,*_=scenario(monkeypatch)
    head=client.head_object.side_effect
    client.head_object.side_effect=lambda **kw:{**head(**kw),'ChecksumType':'COMPOSITE'}
    with pytest.raises(ApiError) as e: vp.source_preparation(service,migration,context,EXP)
    assert e.value.code=='VALIDATION_EXPORT_UNAVAILABLE'
    client.get_object.assert_not_called()


def test_draft_creation_stores_snapshot_without_sealing_plan(monkeypatch):
    service,migration,context,_,_,_,_,_=scenario(monkeypatch)
    monkeypatch.setattr(vp,'authorize',lambda *a,**kw:migration)
    monkeypatch.setattr(vp,'current_context',lambda *a:context)
    service.principal.user_id='maker'
    def insert(sql,params):
        if sql.startswith('INSERT INTO '+vp.TABLE):
            assert 'prepared_plan' not in sql.split('RETURNING')[0]
            saved=json.loads(params[3]); assert params[4]==digest(saved)
            row=dict(plan_id=params[0],migration_id=params[1],version=1,status='DRAFT',context=saved,context_digest=params[4],plan_digest=None,approved_plan_digest=None,created_by='maker',submitted_by=None,approved_by=None)
            return Mock(fetchone=lambda:row)
        return Mock()
    service.repo.db.execute.side_effect=insert
    result=vp.create(service,migration['migration_id'],dict(version=migration['version'],workspaceId=WS,exportId=EXP))
    assert result['context']['sourcePreparation']['exportId']==EXP
    assert not result['executionReady'] and result['planDigest'] is None


def test_old_draft_contract_and_browser_cannot_supply_evidence():
    assert vp.CreateValidationDraft(version=1,workspaceId=WS).exportId is None
    for fields in ({'exportId':'../x'},{'storage':{}},{'sourcePreparation':{}},{'exportManifestDigest':'a'*64}):
        with pytest.raises(ValidationError): vp.CreateValidationDraft(version=1,workspaceId=WS,**fields)


def test_scope_digest_mismatch_rejected_before_s3(monkeypatch):
    service,migration,context,_,client,*_=scenario(monkeypatch)
    migration['planning_draft']['resources'][0]['name']='changed'
    with pytest.raises(ApiError) as e: vp.source_preparation(service,migration,context,EXP)
    assert e.value.code=='VALIDATION_CONTEXT_CHANGED'
    client.head_object.assert_not_called()


def test_prepared_plan_must_match_saved_export(monkeypatch):
    from datetime import timedelta
    from navigan.modules.migration_management.validation_contracts import ValidationBinding, ValidationPlan, ValidationTask
    from test_migration_validation_contracts import NOW
    service,migration,context,_,_,_,_,_=scenario(monkeypatch)
    context=vp.attach_source_preparation(service,migration,context,EXP)
    values={k:context[k] for k in ValidationBinding.model_fields}
    values.update(exportId=EXP,exportManifestDigest='f'*64)
    plan=ValidationPlan(planId='VAL-test',version=1,binding=ValidationBinding(**values),
        tasks=[ValidationTask(taskId='admission',capability='KUBERNETES_ADMISSION',inputDigest='a'*64,validationMode='TARGET_CONTEXT')],
        createdAt=NOW-timedelta(minutes=1),validUntil=NOW+timedelta(minutes=1))
    row=dict(plan_id=plan.planId,migration_id=migration['migration_id'],prepared_plan=plan.model_dump(mode='json'),plan_digest=plan.plan_digest(),context=context)
    with pytest.raises(ApiError) as e: vp.require_prepared(row,plan.plan_digest(),NOW)
    assert e.value.code=='VALIDATION_PLAN_BINDING_MISMATCH'
