"""Exercise the draft's offline target preview and destination policy boundaries."""
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from navigan.modules.migration_management import validation_target_preview as tp, validation_plans as vp
from navigan.modules.cluster_management import repository as cluster_repository
from navigan.modules.migration_management.artifact_workspace import canonical
from navigan.modules.migration_management.service import Service
from navigan.modules.migration_management.validation_preparation import PreparationError
from navigan.shared.errors import ApiError
from test_migration_validation_source_preparation_api import scenario, EXP
from test_migration_validation_registry_publication import REPO, SRC, SHA


def setup(monkeypatch, *, mock_registration=True, collected_reference=SRC):
    service,migration,context,workspace,client,key,objects,export=scenario(monkeypatch)
    identity=dict(cluster_id=context['targetClusterId'],cluster_name='target',customer_id=context['customerId'],
                  environment_id=context['environmentId'],environment_approved_version=1,platform=context['targetPlatform'],connectorId='connector')
    if mock_registration:
        monkeypatch.setattr(tp,'registered_target',lambda *a, **kw:identity)
    monkeypatch.setenv('MIGRATION_PLATFORM_INSTANCE_ID','platform-test')
    policy=dict(customerId=identity['customer_id'],environmentId=identity['environment_id'],targetClusterId=identity['cluster_id'],targetPlatform=identity['platform'],repositories=[REPO])
    monkeypatch.setenv('MIGRATION_TARGET_PREPARATION_POLICY',json.dumps([policy]))
    service.repo.get_source_inventory.return_value={'inventory':{'inventoryDigest':context['sourceInventoryDigest'],'resources':[]}}
    if collected_reference != SRC:
        for record in (workspace, export):
            image = next(a for a in record['artifacts'] if a['kind'] == 'IMAGE')
            image['source']['reference'] = collected_reference
        objects[key] = ('export-v1', canonical(export))
    selection=dict(retainSourceNamespaces=True,images=[dict(sourceImage=collected_reference,targetRepository=REPO)])
    return service,migration,context,workspace,client,selection,policy


def target_inventory_fixture(monkeypatch, service, migration, context):
    target = dict(cluster_id=context['targetClusterId'], cluster_name='target', customer_id=context['customerId'],
                  created_by='creator', environment_id=context['environmentId'], environment_approved_version=1,
                  platform='EKS', status='ACTIVE', workflow={})
    migration['target_configuration'] = dict(targetType='EXISTING_CLUSTER', clusterId=target['cluster_id'],
                                             clusterName=target['cluster_name'], environmentId=target['environment_id'],
                                             environmentApprovedVersion=1, platform='EKS')
    now = datetime.now(timezone.utc)
    live = dict(status='DEGRADED', connectorId='connector', sourceRevision=2, observedAt=now.isoformat(),
                expiresAt=(now + timedelta(minutes=5)).isoformat())
    prior = {**live, 'sourceRevision': 1, 'observedAt': (now - timedelta(minutes=1)).isoformat()}
    snapshot = Service._build_target_snapshot(target['cluster_id'], target, prior)
    context['targetInventoryDigest'] = tp.digest(snapshot)
    assessment = dict(targetClusterId=target['cluster_id'], assessmentVersion=context['assessmentVersion'],
                      evidenceLevel='CONNECTOR_RUNTIME_INVENTORY', snapshot=snapshot)
    service.repo.get_target_assessment.return_value = {'assessment': assessment}
    service.repo.save_target_assessment.side_effect = lambda _, __, observed: {
        'assessment': {**assessment, 'snapshot': observed},
    }
    service._build_target_snapshot.side_effect = Service._build_target_snapshot
    repository = Mock()
    repository.get.return_value = target
    repository.runtime_inventory.return_value = live
    monkeypatch.setattr(cluster_repository, 'Repository', Mock(return_value=repository))
    return target, live, repository


def test_real_pipeline_preview_persistable_and_private(monkeypatch):
    s,m,c,w,client,selection,_=setup(monkeypatch)
    result=vp.attach_source_preparation(s,m,c,EXP,selection)
    snapshot=result['sourcePreparation']['targetPreview']
    assert snapshot['status']=='OFFLINE_TARGET_PACKAGE_SNAPSHOT',snapshot
    assert snapshot['report']['renderedResourceCount']==1
    assert snapshot['report']['publicationRequestCount']==1
    assert snapshot['report']['targetResources']['counts']=={'PENDING_EVIDENCE':1}
    assert not snapshot['report']['executionReady'] and not snapshot['report']['targetReady']
    assert result['targetMappingSelection']['images']==selection['images']
    assert 'OFFLINE_TARGET_PREVIEW_REQUIRES_EXECUTION_REVIEW' in result['preparationBlockers']
    assert 'AUTHORIZED_TARGET_EXECUTOR_REQUIRED' in result['preparationBlockers']
    assert 'TRUSTED_EXPORT_AND_RENDER_REQUIRED' in result['preparationBlockers']
    assert client.get_object.call_count==2 # export and one unique bundle, not two downloads
    raw=json.dumps(result)
    for artifact in w['artifacts']:
        assert artifact['storage']['key'] not in raw
    assert 'contentBase64' not in raw and 'publicationPlan' not in raw and 'documents' not in snapshot['report']


def test_preview_renders_git_image_using_linked_collected_reference(monkeypatch):
    reference = f'mirror.example/team/nginx@{SHA}'
    service, migration, context, _, _, selection, _ = setup(monkeypatch, collected_reference=reference)

    result, package = vp.prepare_draft_context(service, migration, context, EXP, selection)

    snapshot = result['sourcePreparation']['targetPreview']
    assert snapshot['status'] == 'OFFLINE_TARGET_PACKAGE_SNAPSHOT', snapshot
    assert snapshot['report']['publicationRequestCount'] == 1
    assert not snapshot['report']['executionReady']
    assert package['documents'][0]['spec']['template']['spec']['containers'][0]['image'] == f'{REPO}@{SHA}'
    assert package['publicationPlan']['requests'][0]['digest'] == SHA


def test_preview_can_reuse_pinned_export_after_target_review_advances_version(monkeypatch):
    service, migration, context, _, _, selection, _ = setup(monkeypatch)
    migration['version'] += 1
    context['migrationVersion'] = migration['version']

    result, package = vp.prepare_draft_context(service, migration, context, EXP, selection)

    snapshot = result['sourcePreparation']['targetPreview']
    assert snapshot['status'] == 'OFFLINE_TARGET_PACKAGE_SNAPSHOT', snapshot
    assert package['binding']['migrationVersion'] == migration['version']
    assert package['publicationPlan']['requests'][0]['archive']['versionId'] == 'v1'


def test_preview_rejects_reviewed_storage_when_target_class_is_absent(monkeypatch):
    service, migration, context, _, _, selection, _ = setup(monkeypatch)
    claim = dict(apiVersion='v1', kind='PersistentVolumeClaim', namespace='apps', name='data')
    draft = migration['planning_draft']
    draft['resources'].append({**claim, 'treatment': 'RECREATE'})
    draft['storageMappings'] = [dict(namespace='apps', sourceClaim='data', targetStorageClass='missing-class',
                                     targetCapacity='8Gi', targetAccessMode='ReadWriteOnce', status='REVIEWED')]
    context['scopeDigest'] = tp.digest(draft)
    service.repo.get_source_inventory.return_value['inventory']['resources'] = [
        {**claim, 'requestedStorage': '8Gi', 'accessModes': ['ReadWriteOnce']},
    ]
    snapshot = {'storageClasses': ['different-class']}
    context['targetInventoryDigest'] = tp.digest(snapshot)
    service.repo.get_target_assessment.return_value = {'assessment': {'snapshot': snapshot}}

    result, package = vp.prepare_draft_context(service, migration, context, EXP, selection)

    assert package is None
    assert result['sourcePreparation']['targetPreview'] == {
        'status': 'OFFLINE_TARGET_PACKAGE_BLOCKED', 'reason': 'STORAGE_MAPPING_EVIDENCE_INSUFFICIENT',
    }


@pytest.mark.parametrize('registration_state', ['legacy', 'ready', 'missing', 'other_namespace'])
def test_enabled_draft_seals_inputs_with_new_inventory_on_the_same_connector(monkeypatch, registration_state):
    service, migration, context, _, _, selection, _ = setup(monkeypatch, mock_registration=False)
    target, live, repository = target_inventory_fixture(monkeypatch, service, migration, context)
    original_digest = context['targetInventoryDigest']
    monkeypatch.setenv('MIGRATION_RUNTIME_VALIDATION_ENABLED', 'true')
    monkeypatch.setenv('MIGRATION_EKS_ADMISSION_ENABLED', 'true')
    monkeypatch.setenv('MIGRATION_EKS_ADMISSION_TARGET_ID', context['targetClusterId'])
    monkeypatch.setattr(vp, 'authorize', lambda *args, **kwargs: migration)
    monkeypatch.setattr(vp, 'current_context', lambda *args: context)
    monkeypatch.setattr(vp, 'audit', Mock())
    service.principal.user_id = service.access.user_id = 'maker'
    service.access.has.return_value = True
    registered = {
        'target_cluster_id': context['targetClusterId'], 'customer_id': context['customerId'],
        'environment_id': context['environmentId'], 'environment_approved_version': 1,
        'adapter': 'EKS', 'revision': 1, 'executor_identity_digest': 'b' * 64,
        'binding_digest': 'c' * 64,
        'allowed_namespaces': ['other' if registration_state == 'other_namespace' else 'apps'],
        'status': 'ENABLED', 'evidence_current': True,
    }
    if registration_state != 'legacy':
        monkeypatch.setenv('MIGRATION_TARGET_VALIDATOR_REGISTRY_ENABLED', 'true')

    def insert(sql, params):
        if "ORDER BY created_at DESC LIMIT 1 FOR UPDATE" in sql:
            return Mock(fetchone=lambda: None)
        if 'FROM migration_management.target_validator_registrations' in sql:
            return Mock(fetchone=lambda: None if registration_state == 'missing' else registered)
        if sql.startswith('INSERT INTO ' + vp.TABLE):
            return Mock(fetchone=lambda: {
                'plan_id': params[0], 'migration_id': params[1], 'version': 1, 'status': 'DRAFT',
                'context': json.loads(params[3]), 'context_digest': params[4],
                'created_by': params[5], 'plan_digest': params[7], 'approved_plan_digest': None,
                'submitted_by': None, 'approved_by': None,
            })
        return Mock()

    service.repo.db.execute.side_effect = insert
    result = vp.create(service, migration['migration_id'], {
        'version': migration['version'], 'workspaceId': context['workspaceId'],
        'exportId': EXP, 'targetPreview': selection,
    })

    writes = [call for call in service.repo.db.execute.call_args_list if call.args[0].startswith('INSERT')]
    if registration_state in {'missing', 'other_namespace'}:
        expected = ('VALIDATION_EXECUTOR_NOT_REGISTERED' if registration_state == 'missing'
                    else 'VALIDATION_EXECUTOR_NAMESPACE_SCOPE_MISMATCH')
        assert result['context']['admissionPreparationBlocker'] == expected
        assert result['context']['sourcePreparation']['targetPreview']['status'] == 'OFFLINE_TARGET_PACKAGE_SNAPSHOT'
        assert result['planDigest'] is None and 'admissionAction' not in result
        assert len(writes) == 1
        return
    seal, inputs = writes
    prepared = vp.ValidationPlan.model_validate_json(seal.args[1][6])
    expected_binding = vp.registration_digest(registered) if registration_state == 'ready' else None
    assert prepared.executorRegistrationDigest == result['context'].get('executorRegistrationDigest') == expected_binding
    documents = json.loads(inputs.args[1][1])
    snapshot = Service._build_target_snapshot(target['cluster_id'], target, live)
    expected_digest = tp.digest(snapshot)
    assert expected_digest != original_digest
    assert prepared.binding.targetInventoryDigest == result['context']['targetInventoryDigest'] == expected_digest
    repository.runtime_inventory.assert_called_once_with(target['cluster_id'], cluster=target)
    service.repo.save_target_assessment.assert_called_once_with(migration['migration_id'], target['cluster_id'], snapshot)
    assert result['planDigest'] == prepared.plan_digest()
    assert result['admissionAction'] == 'submit'
    assert not result['executionReady']
    assert 'validation_plan_inputs' in inputs.args[0]
    assert list(documents) == [task.taskId for task in prepared.tasks]
    assert all(tp.digest(documents[task.taskId]) == task.inputDigest for task in prepared.tasks)
    assert all('spec' in document and document not in result.values() for document in documents.values())

    if registration_state == 'ready':
        row = {
            'plan_id': result['planId'], 'migration_id': result['migrationId'],
            'context': result['context'], 'context_digest': result['contextDigest'],
            'prepared_plan': prepared.model_dump(mode='json'), 'plan_digest': result['planDigest'],
            'version': 1, 'status': 'DRAFT', 'created_by': 'maker',
            'submitted_by': None, 'approved_by': None, 'approved_plan_digest': None,
        }
        service.repo.get_target_assessment.return_value = {
            'assessment': {
                'targetClusterId': target['cluster_id'], 'assessmentVersion': context['assessmentVersion'],
                'evidenceLevel': 'CONNECTOR_RUNTIME_INVENTORY', 'snapshot': snapshot,
            },
        }
        monkeypatch.setattr(vp, 'get_row', lambda *args, **kwargs: row)
        monkeypatch.setattr(vp, 'current_context', lambda *args: deepcopy(context))

        def update(sql, params):
            if sql.startswith('UPDATE ' + vp.TABLE):
                row.update(status=params[0], version=row['version'] + 1, submitted_by=params[1],
                           approved_by=params[2], approved_plan_digest=params[3])
                return Mock(fetchone=lambda: row)
            if 'lock_registered_validation_dispatch' in sql:
                assert params == [row['plan_id'], registered['binding_digest']]
                return Mock(fetchone=lambda: {'ready': True})
            return insert(sql, params)

        service.repo.db.execute.side_effect = update
        live['sourceRevision'] += 1
        live['resources'] = [{'kind': 'StorageClass', 'name': 'new-class'}]
        with pytest.raises(ApiError) as error:
            vp.change(service, row['migration_id'], row['plan_id'], 'submit',
                      {'version': row['version'], 'planDigest': prepared.plan_digest()})
        assert error.value.code == 'VALIDATION_CONTEXT_CHANGED'
        assert row['status'] == 'DRAFT'
        del live['resources']

        for action, status, actor in (('submit', 'SUBMITTED', 'maker'), ('approve', 'APPROVED', 'reviewer'),
                                      ('execute', 'QUEUED', 'maker')):
            service.principal.user_id = service.access.user_id = actor
            live['sourceRevision'] += 1
            live['observedAt'] = datetime.now(timezone.utc).isoformat()
            changed = vp.change(service, row['migration_id'], row['plan_id'], action,
                                {'version': row['version'], 'planDigest': prepared.plan_digest()})
            assert changed['status'] == status
            assert changed['context']['targetInventoryDigest'] == expected_digest
            assert changed['planDigest'] == prepared.plan_digest()
        service.repo.save_target_assessment.assert_called_once_with(migration['migration_id'], target['cluster_id'], snapshot)
        job_writes = [call.args[1] for call in service.repo.db.execute.call_args_list
                      if call.args[0].startswith('INSERT INTO migration_management.validation_jobs')]
        assert len(job_writes) == 1
        assert job_writes[0][1:3] == [row['plan_id'], prepared.plan_digest()]


@pytest.mark.parametrize('change', ['connector', 'expired', 'same_revision', 'older_revision', 'complete', 'storage', 'status'])
def test_refresh_rejects_untrusted_or_materially_changed_inventory(monkeypatch, change):
    service, migration, context, _, _, _, _ = setup(monkeypatch, mock_registration=False)
    _, live, _ = target_inventory_fixture(monkeypatch, service, migration, context)
    if change == 'connector':
        live['connectorId'] = 'replacement'
    elif change == 'expired':
        live['expiresAt'] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    elif change in {'same_revision', 'older_revision'}:
        live['sourceRevision'] = 1 if change == 'same_revision' else 0
    elif change == 'complete':
        assessment = service.repo.get_target_assessment.return_value['assessment']
        assessment['snapshot']['coverageComplete'] = True
        context['targetInventoryDigest'] = tp.digest(assessment['snapshot'])
    elif change == 'storage':
        live['resources'] = [{'kind': 'StorageClass', 'name': 'another-class'}]
    elif change == 'status':
        live['status'] = 'READY'

    with pytest.raises(PreparationError, match='TARGET_REGISTERED_INVENTORY_CHANGED'):
        tp.registered_target(service, migration, context, refresh_target=change not in {'storage', 'status'})
    service.repo.save_target_assessment.assert_not_called()


@pytest.mark.parametrize('change,reason', [('policy','TARGET_PREPARATION_POLICY_REQUIRED'),('customer','TARGET_PREPARATION_POLICY_REQUIRED'),('repo','PUBLICATION_DESTINATION_NOT_AUTHORIZED'),('image','COLLECTED_IMAGE_DIGEST_UNVERIFIED'),('inventory','TARGET_PREPARATION_SOURCE_INVENTORY_CHANGED')])
def test_blocked_snapshot_preserves_source_coverage(monkeypatch,change,reason):
    s,m,c,w,client,selection,policy=setup(monkeypatch)
    if change=='policy': monkeypatch.delenv('MIGRATION_TARGET_PREPARATION_POLICY')
    if change=='customer': monkeypatch.setenv('MIGRATION_TARGET_PREPARATION_POLICY',json.dumps([{**policy,'customerId':'another'}]))
    if change=='repo': selection['images'][0]['targetRepository']='other.example/repo'
    if change=='image': selection['images'][0]['sourceImage']='uncollected:tag'
    if change=='inventory': s.repo.get_source_inventory.return_value={'inventory':{'inventoryDigest':'x','resources':[]}}
    result=vp.attach_source_preparation(s,m,c,EXP,selection)
    assert result['sourcePreparation']['coverage']['admissionShapeVerified']==1
    assert result['sourcePreparation']['targetPreview']=={'status':'OFFLINE_TARGET_PACKAGE_BLOCKED','reason':reason}


def test_selection_contract_no_client_supplied_evidence():
    valid=dict(retainSourceNamespaces=True,images=[dict(sourceImage=SRC,targetRepository=REPO)])
    assert tp.TargetPreviewSelection.model_validate(valid).images[0].sourceImage==SRC
    for change in ({'targetIdentityDigest':'a'*64},{'allowedRepositories':[REPO]},{'targetObservations':[]},{'retainSourceNamespaces':False},{'images':[{'sourceImage':SRC,'targetRepository':REPO,'sourceDigest':SHA}]},{'images':valid['images']*2}):
        with pytest.raises(ValidationError): tp.TargetPreviewSelection.model_validate({**valid,**change})


def test_preview_needs_export(monkeypatch):
    s,m,c,_,_,selection,_=setup(monkeypatch)
    with pytest.raises(ApiError) as e: vp.attach_source_preparation(s,m,c,None,selection)
    assert e.value.code=='VALIDATION_EXPORT_REQUIRED'


def test_preview_cannot_transition_to_execution(monkeypatch):
    s,m,c,_,_,selection,_=setup(monkeypatch)
    monkeypatch.setattr(vp,'authorize',lambda *a,**kw:m)
    monkeypatch.setattr(vp,'get_row',lambda *a,**kw:dict(version=1,context={'targetMappingSelection':selection}))
    with pytest.raises(ApiError) as e: vp.change(s,m['migration_id'],'VAL-test','execute',{'version':1})
    assert e.value.code=='VALIDATION_PREPARATION_REQUIRED'


@pytest.mark.parametrize('change', [None,'customer','environment','approvedVersion','archived','connector','revision','snapshot'])
def test_registered_target_is_bound_to_current_registration_and_connector(monkeypatch,change):
    import sys
    from types import ModuleType
    from datetime import datetime, timezone, timedelta
    s=Mock()
    c=dict(targetClusterId='CLU-test',customerId='CUS-test',targetPlatform='EKS',assessmentVersion=1)
    m=dict(migration_id='MIG-test',target_configuration=dict(targetType='EXISTING_CLUSTER',clusterId='CLU-test',clusterName='target',environmentId='ENV-test',environmentApprovedVersion=1,platform='EKS'))
    target=dict(cluster_id='CLU-test',cluster_name='target',customer_id='CUS-test',created_by='creator',environment_id='ENV-test',environment_approved_version=1,platform='EKS',status='ACTIVE',workflow={})
    now=datetime.now(timezone.utc)
    live=dict(status='READY',connectorId='CON-test',sourceRevision=2,observedAt=now.isoformat(),expiresAt=(now+timedelta(minutes=10)).isoformat())
    snapshot=dict(source='CLUSTER_MANAGEMENT_CONNECTOR',naviganClusterId='CLU-test',platform='EKS',clusterName='target',**{k:v for k,v in live.items() if k!='status'})
    c['targetInventoryDigest']=tp.digest(snapshot)
    s.repo.get_target_assessment.return_value={'assessment':dict(targetClusterId='CLU-test',assessmentVersion=1,snapshot=snapshot)}
    repository=Mock();repository.get.return_value=target;repository.runtime_inventory.return_value=live
    module=ModuleType('navigan.modules.cluster_management.repository');module.Repository=Mock(return_value=repository)
    monkeypatch.setitem(sys.modules,module.__name__,module)
    if change=='customer': target['customer_id']='other'
    if change=='environment': target['environment_id']='other'
    if change=='approvedVersion': target['environment_approved_version']=2
    if change=='archived': target['workflow']['ownershipStatus']='ARCHIVED'
    if change=='connector': live['connectorId']='other'
    if change=='revision': live['sourceRevision']=3
    if change=='snapshot': snapshot['clusterName']='other'
    if change:
        with pytest.raises(PreparationError,match='TARGET_REGIST'): tp.registered_target(s,m,c)
    else:
        identity=tp.registered_target(s,m,c)
        assert identity['connectorId']=='CON-test' and identity['environment_id']=='ENV-test'
        s.access.require_customer.assert_called_once_with('CUS-test','creator')
        repository.get.assert_called_once_with('CLU-test')
        repository.runtime_inventory.assert_called_once_with('CLU-test',cluster=target)
