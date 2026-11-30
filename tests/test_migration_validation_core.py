import base64
import copy
import hashlib
import io
import json
from unittest.mock import Mock

import pytest

from navigan.modules.migration_management.validation_preparation import (
    PreparationError, digest, load_bundle, prepare_admission_documents,
    read_pinned_json, verify_export,
)
from navigan.modules.migration_management.validation_core import (
    CheckError, KubernetesCoreChecks, build_probe, evaluate_probe_observation,
    registry_observation,
)

A = 'a' * 64
IMAGE = 'registry.example/probe@sha256:' + A
NS = 'navigan-validation-' + 'b' * 12
NAME = 'probe-' + 'c' * 12
RUN = 'RUN-' + 'd' * 32
DOC = {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'config','namespace':'apps'},'data':{'key':'value'}}
PLAN = [{'apiVersion':'v1','kind':'ConfigMap','name':'config','namespace':'apps','treatment':'RECREATE'}]


def bundle(raw=None):
    raw = raw if raw is not None else json.dumps(DOC).encode()
    source = {'repository':'org/repo','commit':'e'*40,'filePath':'config.yaml','format':'MANIFESTS'}
    a = {'kind':'REPOSITORY_DEFINITION','status':'COLLECTED','contentFormat':'REPOSITORY_FILE_BUNDLE','source':source}
    b = {'schemaVersion':1,'format':'REPOSITORY_FILE_BUNDLE','repository':source['repository'],'commit':source['commit'],
         'entrypoint':source['filePath'],'files':[{'path':source['filePath'],'contentBase64':base64.b64encode(raw).decode(),
         'sha256':hashlib.sha256(raw).hexdigest(),'gitBlob':hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()}]}
    return b,a


def test_plain_manifest_and_exact_scope():
    b,a=bundle()
    assert load_bundle(b,a)==[DOC]
    assert prepare_admission_documents([DOC],PLAN)['manifestDigest']==digest([DOC])


@pytest.mark.parametrize('raw', [b'a: 1\na: 2', b'a: &x [1]\nb: *x', b'a: !!python/object:foo {}', b'a: 2026-11-27', b'a: .nan'])
def test_unsafe_or_non_json_yaml_rejected(raw):
    b,a=bundle(raw)
    with pytest.raises(PreparationError): load_bundle(b,a)


def test_tampered_bundle_rejected():
    b,a=bundle(); b['files'][0]['sha256']='0'*64
    with pytest.raises(PreparationError): load_bundle(b,a)


@pytest.mark.parametrize('fmt',['HELM','KUSTOMIZE','TEMPLATE'])
def test_unrendered_templates_rejected(fmt):
    b,a=bundle(); a['source']['format']=fmt
    with pytest.raises(PreparationError,match='RENDERING_REQUIRED'): load_bundle(b,a)


@pytest.mark.parametrize('change', ['extra','missing','duplicate','secret','system','managed'])
def test_scope_and_sensitive_resource_guards(change):
    docs=[copy.deepcopy(DOC)]
    if change=='extra': docs[0]['metadata']['name']='other'
    elif change=='missing': docs=[]
    elif change=='duplicate': docs*=2
    elif change=='secret': docs[0]['kind']='Secret'
    elif change=='system': docs[0]['metadata']['namespace']='kube-system'
    else: docs[0]['metadata']['uid']='old'
    with pytest.raises(PreparationError): prepare_admission_documents(docs, PLAN)


def test_pinned_artifact_and_tampered_content():
    raw=b'{"ok":true}'
    pin={'bucket':'private','key':'workspace/x','versionId':'v1','sha256':hashlib.sha256(raw).hexdigest(),'sizeBytes':len(raw)}
    client=Mock()
    def response(content):
        return {'Body':io.BytesIO(content),'VersionId':'v1','ContentLength':len(raw),'ServerSideEncryption':'aws:kms','SSEKMSKeyId':'key'}
    client.get_object.return_value=response(raw)
    kwargs=dict(bucket='private',prefix='workspace/',owner='123456789012',kms_key='key')
    assert read_pinned_json(client,pin,**kwargs)=={'ok':True}
    client.get_object.return_value=response(b'x'*len(raw))
    with pytest.raises(PreparationError,match='CHECKSUM'): read_pinned_json(client,pin,**kwargs)
    with pytest.raises(PreparationError,match='PIN_INVALID'): read_pinned_json(client,{**pin,'key':'other/x'},**kwargs)


def test_export_bound_to_current_workspace():
    pin={'bucket':'private','key':'workspace/x','versionId':'v1','sha256':A,'sizeBytes':1}
    artifact={'artifactId':'ART-x','kind':'IMAGE','status':'COLLECTED','storage':pin}
    context={'migrationId':'MIG-x','customerId':'CUS-x','sourceClusterId':'SRC-x','workspaceId':'AWS-x','migrationVersion':1,'sourceInventoryDigest':A,'workspaceArtifactDigest':digest([artifact])}
    export={'schemaVersion':1,'kind':'MIGRATION_WORKSPACE_EXPORT',**{k:context[k] for k in ('migrationId','customerId','sourceClusterId','workspaceId','migrationVersion')},'inventoryDigest':A,'artifacts':[{**artifact,'replayRequired':True}]}
    assert verify_export(export,context,[artifact])==export['artifacts']
    with pytest.raises(PreparationError): verify_export({**export,'customerId':'CUS-other'},context,[artifact])
    with pytest.raises(PreparationError): verify_export(export,context,[{**artifact,'storage':{**pin,'versionId':'v2'}}])


def test_admission_uses_only_dry_run_and_authorization():
    transport=Mock(); guard=Mock(); transport.request.return_value=DOC
    result=KubernetesCoreChecks(transport,guard).admission(DOC,digest(DOC))
    assert result['outcome']=='PASSED'
    guard.assert_called_once_with('KUBERNETES_ADMISSION',digest(DOC))
    transport.request.assert_called_once_with('POST','/api/v1/namespaces/apps/configmaps',body=DOC,query={'dryRun':'All','fieldValidation':'Strict'})
    assert 'data' not in result


def test_denied_guard_prevents_request():
    transport=Mock(); guard=Mock(side_effect=PermissionError)
    with pytest.raises(PermissionError): KubernetesCoreChecks(transport,guard).admission(DOC,digest(DOC))
    transport.request.assert_not_called()


def test_digest_change_prevents_request():
    transport=Mock()
    with pytest.raises(CheckError): KubernetesCoreChecks(transport,Mock()).admission(DOC,A)
    transport.request.assert_not_called()


@pytest.mark.parametrize('status,expected',[({'allowed':True},'PASSED'),({'allowed':False},'REMEDIATION_REQUIRED'),({'allowed':True,'evaluationError':'unknown'},'INCONCLUSIVE'),({},'INCONCLUSIVE')])
def test_authorization_result(status,expected):
    transport=Mock()
    transport.request.side_effect=lambda method,path,body,query: {**body,'status':status}
    request={'namespace':'apps','serviceAccount':'api','verb':'get','group':'','resource':'configmaps','name':'config'}
    result=KubernetesCoreChecks(transport,Mock()).authorization(request,digest(request))
    assert result['outcome']==expected
    assert transport.request.call_args.args[1]=='/apis/authorization.k8s.io/v1/subjectaccessreviews'


def probe(storage=True):
    return build_probe(NS,NAME,RUN,IMAGE,storage={'storageClassName':'gp3','capacityGi':1,'accessMode':'ReadWriteOnce'} if storage else None)


def observations(p):
    pod=copy.deepcopy(p['objects'][-1]); pod['metadata']['uid']='pod-uid';pod['spec']['nodeName']='node-a'
    pod['status']={'phase':'Succeeded','containerStatuses':[{'name':'probe','state':{'terminated':{'exitCode':0}}}]}
    pvc=copy.deepcopy(p['objects'][0]) if len(p['objects'])==2 else None
    if pvc: pvc['metadata']['uid']='pvc-uid';pvc['status']={'phase':'Bound'};pvc['spec']['volumeName']='pv-x'
    return pod,pvc


def test_storage_probe_is_bounded_and_not_application_ready():
    p=probe(); pod,pvc=observations(p)
    assert not p['targetReady']
    assert pod['spec']['automountServiceAccountToken'] is False
    assert pod['spec']['containers'][0]['securityContext']['allowPrivilegeEscalation'] is False
    assert 'dataSource' not in pvc['spec']
    result=evaluate_probe_observation(p,pod,pod_uid='pod-uid',pvc=pvc,pvc_uid='pvc-uid')
    assert result['outcome']=='PASSED' and result['cleanupVerified'] is False and result['mode']=='ISOLATED'


def test_scheduling_probe_is_only_smoke_test():
    p=probe(False); pod,_=observations(p)
    assert evaluate_probe_observation(p,pod,pod_uid='pod-uid')['check']=='SCHEDULING_SMOKE'


@pytest.mark.parametrize('change',['uid','image','sidecar','init','capacity','input'])
def test_probe_mutation_or_mismatch_rejected(change):
    p=probe();pod,pvc=observations(p)
    if change=='uid': pod['metadata']['uid']='different'
    elif change=='image': pod['spec']['containers'][0]['image']='different'
    elif change=='sidecar': pod['spec']['containers'].append({'name':'sidecar'})
    elif change=='init': pod['spec']['initContainers']=[{'name':'init'}]
    elif change=='capacity': pvc['spec']['resources']['requests']['storage']='2Gi'
    else: p['objects'][0]['spec']['storageClassName']='other'
    with pytest.raises(CheckError): evaluate_probe_observation(p,pod,pod_uid='pod-uid',pvc=pvc,pvc_uid='pvc-uid')


@pytest.mark.parametrize('storage',[{'storageClassName':'gp3','capacityGi':100,'accessMode':'ReadWriteOnce'},{'storageClassName':'gp3','capacityGi':1,'accessMode':'ReadWriteMany'}])
def test_out_of_scope_probe_rejected(storage):
    with pytest.raises(CheckError): build_probe(NS,NAME,RUN,IMAGE,storage=storage)


def test_registry_requires_exact_digest_and_independent_pull_evidence():
    assert registry_observation('sha256:'+A,IMAGE,pull_verified=True)['outcome']=='PASSED'
    assert registry_observation('sha256:'+A,IMAGE,pull_verified=False)['outcome']=='INCONCLUSIVE'
    assert registry_observation('sha256:'+A,'sha256:'+'b'*64,pull_verified=True)['outcome']=='INCONCLUSIVE'
