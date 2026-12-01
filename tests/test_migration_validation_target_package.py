"""Exercise the integrated pipeline with real manifest parsing and bound evidence."""
import base64
from copy import deepcopy
from datetime import timedelta
import hashlib
import json
from unittest.mock import Mock

import pytest

from navigan.modules.migration_management.validation_integration import (
    build_admission_plan, prepare_target_package,
)
from navigan.modules.migration_management.validation_preparation import PreparationError, digest
from test_migration_validation_contracts import binding, NOW
from test_migration_validation_registry_publication import fixtures, RAW, SHA, DST
from test_migration_validation_rendering import NS, plan


def inputs():
    _, b, export, docs, mappings, repositories = fixtures()
    d = docs[0]
    raw = json.dumps(d).encode()
    source = dict(repository='org/repo', commit='e'*40, filePath='app.yaml', format='MANIFESTS')
    pin = dict(bucket='private', key='scope/app', versionId='v1', sha256='a'*64, sizeBytes=100)
    artifact = dict(artifactId='ART-definition', kind='REPOSITORY_DEFINITION', status='COLLECTED',
                    source=source, workloads=[plan(d)], storage=pin, contentFormat='REPOSITORY_FILE_BUNDLE')
    export['artifacts'].append({**artifact, 'replayRequired':True, 'objectRole':'COLLECTED_ARTIFACT'})
    workspace = deepcopy(export['artifacts'])
    workspace[0]['validation']['digest'] = SHA
    # Export validation.digest is omitted in the real format.
    bundle = dict(schemaVersion=1, format='REPOSITORY_FILE_BUNDLE', repository=source['repository'],
                  commit=source['commit'], entrypoint=source['filePath'], files=[dict(path=source['filePath'],
                  contentBase64=base64.b64encode(raw).decode(), sha256=hashlib.sha256(raw).hexdigest(),
                  gitBlob=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest())])
    draft = dict(workflow='SOURCE_FIRST', mode='SELECTED_WORKLOADS', inventoryDigest=b.sourceInventoryDigest,
                 assessmentVersion=b.assessmentVersion, dataStrategy=b.dataStrategy, resources=[plan(d)])
    context = b.model_dump(mode='json')
    context.update(scopeDigest=digest(draft), workspaceArtifactDigest=digest(sorted([
        {k:a.get(k) for k in ('artifactId','kind','status','storage')} for a in workspace], key=lambda a:a['artifactId'])))
    return dict(export=export, context=context, workspace_artifacts=workspace, planning_draft=draft,
                read_bundle=Mock(return_value=bundle), namespace_mappings=[NS], storage_mappings=[],
                image_mappings=mappings, allowed_repositories=repositories, now=NOW)


def test_full_candidate_pipeline_and_private_payload_boundary():
    args=inputs(); result=prepare_target_package(**args)
    package, report = result['package'], result['report']
    args['read_bundle'].assert_called_once()
    assert report['packageDigest'] == digest(package)
    assert package['binding']['renderedManifestDigest'] == digest(package['documents'])
    assert package['binding']['exportManifestDigest'] == digest(args['export'])
    assert report['publicationRequestCount'] == 1
    assert report['controllerManagedClaims'] == package['controllerManagedClaims'] == []
    assert report['targetResources']['counts'] == {'PENDING_EVIDENCE':1}
    assert 'TARGET_REGISTRY_DIGEST_EVIDENCE_REQUIRED' in report['blockers']
    assert not report['targetReady'] and not report['executionReady']
    public=json.dumps(report)
    assert 'contentBase64' not in public and 'scope/image.tar' not in public and 'scope/app' not in public
    assert 'documents' not in report and 'publicationPlan' not in report


def test_prepare_target_package_accepts_digest_bound_legacy_data_strategy():
    args = inputs()
    args['planning_draft']['dataStrategy'] = 'NO_PERSISTENT_DATA'
    args['context']['scopeDigest'] = digest(args['planning_draft'])

    result = prepare_target_package(**args)

    assert result['package']['binding']['scopeDigest'] == args['context']['scopeDigest']
    assert result['package']['binding']['dataStrategy'] == 'DATA_MIGRATION_HANDLED_SEPARATELY'

    args['planning_draft']['dataStrategy'] = 'REPLICATION'
    with pytest.raises(PreparationError, match='PREPARATION_SCOPE_BINDING_MISMATCH'):
        prepare_target_package(**args)


def test_exact_target_and_registry_observation_do_not_authorize_execution():
    args=inputs(); before=prepare_target_package(**args); package=before['package']; report=before['report']
    doc=package['documents'][0]; key=dict(apiVersion=doc['apiVersion'],kind=doc['kind'],namespace='apps',name='app')
    observation={**key,'bindingDigest':report['bindingDigest'], 'requestPath':'/apis/apps/v1/namespaces/apps/deployments/app',
                 'apiServed':True,'namespaceActive':True,'observedAt':NOW.isoformat(),'httpStatus':404,
                 'resource':{'apiVersion':'v1','kind':'Status','status':'Failure','code':404,'reason':'NotFound',
                             'details':{'name':'app','kind':'deployments','group':'apps'}}}
    registry=dict(targetImage=DST,bindingDigest=report['bindingDigest'],
                  publicationPlanDigest=package['publicationPlan']['publicationPlanDigest'],observedAt=NOW.isoformat(),
                  authenticated=True,httpStatus=200,manifestBytes=RAW,registryDigest=SHA)
    result=prepare_target_package(**args,target_observations=[observation],registry_observations=[registry])
    r=result['report']
    assert r['packageDigest']==report['packageDigest']
    assert r['targetResources']['counts']=={'CREATE_CANDIDATE':1}
    assert r['registry']['allManifestDigestsObserved']
    assert 'TARGET_RESOURCE_REVIEW_REQUIRED' not in r['blockers']
    assert 'TARGET_REGISTRY_DIGEST_EVIDENCE_REQUIRED' not in r['blockers']
    assert 'WORKLOAD_IMAGE_PULL_AUTHORIZATION_REQUIRED' in r['blockers']
    assert 'AUTHORIZED_TARGET_EXECUTOR_REQUIRED' in r['blockers'] and not r['executionReady']


@pytest.mark.parametrize('change,code',[
    ('scope','PREPARATION_SCOPE_BINDING_MISMATCH'),('identity','PREPARATION_TARGET_CONTEXT_INCOMPLETE'),
    ('export','PREPARATION_EXPORT_BINDING_MISMATCH'),('platform','PREPARATION_PLATFORM_UNSUPPORTED'),
])
def test_context_failures_before_artifact_read(change,code):
    args=inputs()
    if change=='scope': args['planning_draft']['resources'][0]['name']='other'
    if change=='identity': del args['context']['targetIdentityDigest']
    if change=='export': args['context']['exportId']='EXP-other'
    if change=='platform': args['context']['targetPlatform']='ECS'
    with pytest.raises(PreparationError,match=code): prepare_target_package(**args)
    args['read_bundle'].assert_not_called()


def test_separate_namespace_secret_prerequisites_remain_pending():
    args=inputs(); draft=args['planning_draft']
    draft['resources'] += [dict(apiVersion='v1',kind='Namespace',namespace=None,name='apps',treatment='RECREATE'),
                           dict(apiVersion='v1',kind='Secret',namespace='apps',name='secret',treatment='RECREATE')]
    args['context']['scopeDigest']=digest(draft)
    report=prepare_target_package(**args)['report']
    assert report['sourceCoverage']['targetPrerequisiteCount']==2
    assert 'TARGET_PREREQUISITES_REQUIRED' in report['blockers']


def test_missing_ordinary_definition_and_unapproved_registry_fail_closed():
    args=inputs(); draft=args['planning_draft'];draft['resources'].append(dict(apiVersion='v1',kind='ConfigMap',namespace='apps',name='missing',treatment='RECREATE'))
    args['context']['scopeDigest']=digest(draft)
    with pytest.raises(PreparationError,match='DEPLOYMENT_PACKAGE_INCOMPLETE'): prepare_target_package(**args)
    args=inputs(); args['allowed_repositories']=[]
    with pytest.raises(PreparationError,match='PUBLICATION_DESTINATION_NOT_AUTHORIZED'): prepare_target_package(**args)


def admission_plan(package, package_digest):
    return build_admission_plan(
        package, package_digest, plan_id="VAL-test", version=1,
        created_at=NOW, valid_until=NOW + timedelta(minutes=10),
    )


def test_admission_plan_binds_each_task_to_its_exact_rendered_input():
    result = prepare_target_package(**inputs())
    package = result["package"]
    plan, task_inputs = admission_plan(package, result["report"]["packageDigest"])

    assert plan.binding.renderedManifestDigest == digest(package["documents"])
    assert len(plan.tasks) == len(package["documents"])
    assert list(task_inputs.values()) == package["documents"]
    for task in plan.tasks:
        assert task.capability == "KUBERNETES_ADMISSION"
        assert task.validationMode == "TARGET_CONTEXT"
        assert task.inputDigest == digest(task_inputs[task.taskId])
    assert "documents" not in plan.model_dump()


def test_admission_plan_rejects_modified_package_and_inconsistent_manifest_binding():
    result = prepare_target_package(**inputs())
    modified = deepcopy(result["package"])
    modified["documents"][0]["metadata"]["name"] = "changed"

    with pytest.raises(PreparationError, match="VALIDATION_PACKAGE_CHANGED"):
        admission_plan(modified, result["report"]["packageDigest"])
    with pytest.raises(PreparationError, match="VALIDATION_RENDERED_MANIFESTS_CHANGED"):
        admission_plan(modified, digest(modified))
