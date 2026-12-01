from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

from navigan.modules.migration_management import validation_results as vr
from navigan.modules.migration_management.validation_network import build_service_probe,evaluate_service_probe
from navigan.modules.migration_management.validation_core import CheckError
from navigan.modules.migration_management.validation_integration import run_nonpersisting_check,prepare_plain_export,inspect_plain_export
from navigan.modules.migration_management.validation_preparation import digest,PreparationError

A='a'*64
IMAGE='registry.example/probe@sha256:'+A
NS='navigan-validation-'+'b'*12
NAME='probe-'+'c'*12
RUN='RUN-'+'d'*32
SERVICE={'namespace':'apps','name':'api','port':8080}
OBS={'namespace':'apps','name':'api','type':'ClusterIP','clusterIP':'10.1.0.5','ports':[{'port':8080,'protocol':'TCP'}]}


def build(service=None, observed=None):
    return build_service_probe(NS,NAME,RUN,IMAGE,service or SERVICE,cluster_domain='cluster.local',observed_services=[OBS] if observed is None else observed)


def test_network_probe_is_fixed_and_isolated():
    probe=build(); pod=probe['objects'][0]
    assert pod['spec']['containers'][0]['command'][-2:]==['api.apps.svc.cluster.local','8080']
    assert pod['spec']['automountServiceAccountToken'] is False
    assert probe['mode']=='ISOLATED' and probe['targetReady'] is False
    assert digest(probe['objects'])==probe['inputDigest']


@pytest.mark.parametrize('service,observed', [
    ({**SERVICE,'name':'example.com'},[OBS]),
    ({**SERVICE,'port':443},[OBS]),
    ({**SERVICE,'namespace':'kube-system'},[OBS]),
    (SERVICE,[]),
    (SERVICE,[{**OBS,'type':'ExternalName'}]),
    (SERVICE,[{**OBS,'clusterIP':'None'}]),
    (SERVICE,[{**OBS,'ports':[{'port':8080,'protocol':'UDP'}]}]),
])
def test_network_probe_rejects_unverified_destination(service,observed):
    with pytest.raises(CheckError): build(service,observed)


def test_network_observation_requires_egress_verification():
    with pytest.raises(CheckError): evaluate_service_probe(build(),{},pod_uid='p1',egress_policy_verified=False)


def test_network_observation_does_not_claim_readiness():
    probe=build(); pod=deepcopy(probe['objects'][0]); pod['metadata']['uid']='p1'; pod['spec']['nodeName']='node1'
    pod['status']={'phase':'Succeeded','containerStatuses':[{'name':'probe','state':{'terminated':{'exitCode':0}}}]}
    result=evaluate_service_probe(probe,pod,pod_uid='p1',egress_policy_verified=True)
    assert result['outcome']=='PASSED' and result['mode']=='ISOLATED' and result['cleanupVerified'] is False
    assert result['check']=='SERVICE_DNS_TCP'


OWNED={'apiVersion':'v1','kind':'Pod','namespace':NS,'name':NAME,'uid':'p1'}
ABSENCE={**OWNED,'httpStatus':404,'absenceVerified':True}


def test_cleanup_requires_exact_owned_absence():
    assert vr.cleanup_status([OWNED],[ABSENCE],ledger_complete=True,provider_cleanup_verified=True)=='VERIFIED'


@pytest.mark.parametrize('observed,ledger,provider', [
    ([],True,True), ([{**ABSENCE,'uid':'replacement'}],True,True),
    ([{**ABSENCE,'httpStatus':403}],True,True), ([{**ABSENCE,'absenceVerified':False}],True,True),
    ([ABSENCE],False,True), ([ABSENCE],True,False), ([ABSENCE,ABSENCE],True,True),
])
def test_cleanup_not_inferred(observed,ledger,provider):
    assert vr.cleanup_status([OWNED],observed,ledger_complete=ledger,provider_cleanup_verified=provider)=='CLEANUP_REQUIRED'


def summarize(monkeypatch,*,rows='valid',cleanup='VERIFIED',terminal=True,outcome='PASSED'):
    task=SimpleNamespace(taskId='t1',capability='STORAGE',validationMode='ISOLATED',inputDigest=A)
    plan=SimpleNamespace(tasks=[task]); report={'outcome':outcome,'mode':'ISOLATED','inputDigest':A}
    evidence=SimpleNamespace(taskId='t1',outcome=outcome,validationMode='ISOLATED',reportDigest=digest(report))
    records=[(evidence,report)]
    if rows=='missing': records=[]
    if rows=='duplicate': records*=2
    if rows=='tampered': records=[(evidence,{**report,'outcome':'wrong'})]
    if rows=='unknown': records.append((SimpleNamespace(taskId='other'),{}))
    # This suite tests aggregation, independently of the separately tested
    # RV-01 identity, approval and freshness contract.
    monkeypatch.setattr(vr,'evaluate_evidence',Mock(return_value={'status':'EVIDENCE_MATCHED'}))
    return vr.summarize(plan,records,current_binding=None,approved_plan_digest=A,expected_run_id=RUN,
        expected_executor_id='EXEC-test',run_started_at=None,now=None,cleanup=cleanup,run_terminal=terminal)


@pytest.mark.parametrize('rows,cleanup,terminal,outcome,status',[
    ('valid','VERIFIED',True,'PASSED','CHECKS_PASSED'),
    ('missing','VERIFIED',True,'PASSED','PENDING_EVIDENCE'),
    ('duplicate','VERIFIED',True,'PASSED','PENDING_EVIDENCE'),
    ('tampered','VERIFIED',True,'PASSED','PENDING_EVIDENCE'),
    ('unknown','VERIFIED',True,'PASSED','PENDING_EVIDENCE'),
    ('valid','CLEANUP_REQUIRED',True,'PASSED','CLEANUP_REQUIRED'),
    ('valid','VERIFIED',False,'PASSED','PENDING_EVIDENCE'),
    ('valid','VERIFIED',True,'FAILED','FAILED'),
    ('valid','VERIFIED',True,'REMEDIATION_REQUIRED','REMEDIATION_REQUIRED'),
    ('valid','VERIFIED',True,'INCONCLUSIVE','PENDING_EVIDENCE'),
])
def test_aggregation_never_enables_migration(monkeypatch,rows,cleanup,terminal,outcome,status):
    result=summarize(monkeypatch,rows=rows,cleanup=cleanup,terminal=terminal,outcome=outcome)
    assert result['status']==status and result['executionReady'] is False


def test_dry_run_dispatch_and_no_persisted_apply():
    doc={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'cfg','namespace':'apps'}}
    task=SimpleNamespace(capability='KUBERNETES_ADMISSION',validationMode='TARGET_CONTEXT',inputDigest=digest(doc))
    plan=SimpleNamespace(tasks=[task]); transport=Mock(); transport.request.return_value=doc; guard=Mock()
    result=run_nonpersisting_check(plan,task,doc,transport,guard)
    assert result['outcome']=='PASSED'; guard.assert_called_once()
    assert transport.request.call_args.kwargs['query']=={'dryRun':'All','fieldValidation':'Strict'}


def test_unsupported_dispatch_fails_without_transport():
    value={'x':1}; task=SimpleNamespace(capability='STORAGE',validationMode='TARGET_CONTEXT',inputDigest=digest(value))
    transport=Mock()
    with pytest.raises(PreparationError): run_nonpersisting_check(SimpleNamespace(tasks=[task]),task,value,transport,Mock())
    transport.request.assert_not_called()


def test_export_preparation_checks_provenance_and_keeps_target_pending():
    import base64,hashlib,json
    doc={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'cfg','namespace':'apps'}}
    raw=json.dumps(doc).encode(); source={'repository':'org/repo','commit':'e'*40,'filePath':'cfg.yaml','format':'MANIFESTS'}
    pin={'bucket':'private','key':'scope/cfg','versionId':'1','sha256':A,'sizeBytes':1}
    artifact={'artifactId':'ART-test','kind':'REPOSITORY_DEFINITION','status':'COLLECTED','source':source,'workloads':[],'storage':pin}
    context={'migrationId':'MIG-test','customerId':'CUS-test','sourceClusterId':'SRC-test','workspaceId':'AWS-test','migrationVersion':1,'sourceInventoryDigest':A,
             'workspaceArtifactDigest':digest([{k:artifact[k] for k in ('artifactId','kind','status','storage')}])}
    export={k:v for k,v in context.items() if k in ('migrationId','customerId','sourceClusterId','workspaceId','migrationVersion')}
    export.update(schemaVersion=1,kind='MIGRATION_WORKSPACE_EXPORT',inventoryDigest=A,artifacts=[{**artifact,'replayRequired':True,'contentFormat':'REPOSITORY_FILE_BUNDLE'}])
    bundle={'schemaVersion':1,'format':'REPOSITORY_FILE_BUNDLE','repository':source['repository'],'commit':source['commit'],'entrypoint':source['filePath'],
            'files':[{'path':source['filePath'],'contentBase64':base64.b64encode(raw).decode(),'sha256':hashlib.sha256(raw).hexdigest(),'gitBlob':hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()}]}
    planned=[{'apiVersion':'v1','kind':'ConfigMap','namespace':'apps','name':'cfg','treatment':'RECREATE'}]
    reader=Mock(return_value=bundle)
    result=prepare_plain_export(export,context,[artifact],planned,read_bundle=reader)
    assert result['targetReady'] is False and result['documents']==[doc]
    reader.assert_called_once_with(pin)
    missing=[*planned,{'apiVersion':'v1','kind':'Secret','namespace':'apps','name':'app-secret','treatment':'RECREATE'}]
    report=inspect_plain_export(export,context,[artifact],missing,read_bundle=reader)
    assert report['blockers']=={'TARGET_SECRET_CONFIGURATION_REQUIRED':1}
    assert 'documents' not in report and report['targetReady'] is False
    with pytest.raises(PreparationError,match='DEPLOYMENT_PACKAGE_INCOMPLETE'):
        prepare_plain_export(export,context,[artifact],missing,read_bundle=reader)
    export['artifacts'][0]['source']={**source,'filePath':'other.yaml'}
    with pytest.raises(PreparationError): prepare_plain_export(export,context,[artifact],planned,read_bundle=reader)
