from copy import deepcopy
import base64
import hashlib

import pytest
from pydantic import ValidationError
from navigan.shared.errors import ApiError
from navigan.modules.migration_management.artifact_workspace import plan_artifacts
from navigan.modules.migration_management.deployment_sources import DeploymentSourcesConfig, analyze_repository, config_digest
from navigan.modules.migration_management.dependency_artifact_planning import validate_dependency_confirmations
from navigan.modules.migration_management.validation_scope import resolve_scope
from test_migration_dependency_artifact_planning import report, resource, artifact, dependency_files, REPO, COMMIT, NS


def fixture():
    dep=resource(); raw={**dep,'namespace':None}
    a=artifact(raw,'settings.yaml'); a.pop('dependencyFileComplete'); a['dependencyFileNamespaceReviewable']=True
    r=report(deps=[dep],candidates=[a]); mapping={**dep,'repository':REPO,'commit':COMMIT,'filePath':'settings.yaml'}
    r['configuration']['confirmations']=[mapping]
    return dep,a,r,mapping


def test_pinned_standalone_namespace_confirmation_enrolls_and_resolves():
    dep,a,r,mapping=fixture()
    assert r['workloads'][0]['dependencies'][0]['sourceCandidates'][0]['namespaceConfirmationEligible'] is True
    before=deepcopy(r)
    file,=dependency_files(r)
    assert r==before and file['source']['filePath']=='settings.yaml'
    app={**file['workloads'][0],'treatment':'MIGRATE'}
    cfg={**dep,'dependency':True,'treatment':'RECREATE'}
    doc={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':dep['name']}}
    resolved,docs=resolve_scope([app,cfg],[(file,doc)],confirmations=[mapping])
    assert docs[0]['metadata']['namespace']==NS and 'namespace' not in doc['metadata']
    assert not any('NAMESPACE_CONFIRMATION_REQUIRED' in f['blockers'] for f in resolved['resourceFindings'] if f['kind']=='ConfigMap')
    assert not resolved['targetReady']


@pytest.mark.parametrize('mode',['missing','wrong_commit','wrong_path','wrong_kind','wrong_name','wrong_namespace','legacy','duplicate','conflict','stale','partial','unobserved','ambiguous','mixed_secret'])
def test_unverified_standalone_file_stays_blocked(mode):
    dep,a,r,mapping=fixture()
    config=r['configuration']; repo=r['repositories'][0]
    if mode=='missing':config['confirmations']=[]
    if mode=='wrong_commit':mapping['commit']='b'*40
    if mode=='wrong_path':mapping['filePath']='different.yaml'
    if mode=='wrong_kind':mapping['kind']='Secret'
    if mode=='wrong_name':mapping['name']='different'
    if mode=='wrong_namespace':mapping['namespace']='other'
    if mode=='legacy':repo['artifacts'][1].pop('dependencyFileNamespaceReviewable')
    if mode=='duplicate':config['confirmations'].append(deepcopy(mapping))
    if mode=='conflict':config['confirmations'].append({**mapping,'namespace':'other'})
    if mode=='stale':r['analysisCurrent']=False
    if mode=='partial':repo['status']='PARTIAL'
    if mode=='unobserved':r['workloads'][0]['dependencies'][0]['status']='NOT_OBSERVED'
    if mode=='ambiguous':
        extra=artifact(dep,'other.yaml'); repo['artifacts'].append(extra)
        r['workloads'][0]['dependencies'][0]['sourceCandidates'].append({**extra,'match':'RESOURCE_IDENTITY'})
    if mode=='mixed_secret':repo['artifacts'].append({**a,'resource':resource('Secret','secret',None)})
    assert dependency_files(r)==[]


def test_each_namespace_less_document_in_file_needs_confirmation():
    dep,a,r,mapping=fixture()
    second=resource('Service','api'); raw={**second,'namespace':None}
    extra={**a,'resource':raw}
    r=report(deps=[dep,second],candidates=[a,extra]); r['configuration']['confirmations']=[mapping]
    assert dependency_files(r)==[]
    r['configuration']['confirmations'].append({**second,'repository':REPO,'commit':COMMIT,'filePath':'settings.yaml'})
    assert len(dependency_files(r))==1


def test_workload_confirmation_does_not_override_conflicting_direct_mapping():
    dep,a,r,mapping=fixture(); file,=dependency_files(r)
    app={**file['workloads'][0],'treatment':'MIGRATE'}
    cfg={**dep,'dependency':True,'treatment':'RECREATE'}
    doc={'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':dep['name']}}
    coverage,docs=resolve_scope([app,cfg],[(file,doc)],confirmations=[{**app,**file['source']},{**mapping,'namespace':'other'}])
    assert not docs and coverage['blockers']['NAMESPACE_CONFIRMATION_REQUIRED']==1


def test_source_confirmation_contract_accepts_supported_dependencies_but_not_secrets():
    _,_,r,mapping=fixture()
    config=r['configuration']
    assert DeploymentSourcesConfig.model_validate(config).confirmations[0].kind=='ConfigMap'
    with pytest.raises(ValidationError):DeploymentSourcesConfig.model_validate({**config,'confirmations':[{**mapping,'kind':'Secret'}]})


@pytest.mark.parametrize('mode',['valid','stale','partial','wrong_name','wrong_ns','wrong_pin','wrong_api','not_reviewable','duplicate','conflict','alternate_file','saved_stale'])
def test_save_gate(mode):
    _,_,r,mapping=fixture(); config=r['configuration']; previous={}
    analysis={'configurationDigest':config_digest(config),'repositories':r['repositories'],'analyzedAt':'2026-11-27T00:00:00Z'}
    if mode in {'stale','saved_stale'}:analysis['configurationDigest']='wrong'
    if mode=='saved_stale':previous=deepcopy(config)
    if mode=='partial':analysis['repositories'][0]['status']='PARTIAL'
    if mode=='wrong_name':mapping['name']='other'
    if mode=='wrong_ns':mapping['namespace']='kube-system'
    if mode=='wrong_pin':mapping['filePath']='unknown.yaml'
    if mode=='wrong_api':mapping['apiVersion']='other/v1'
    if mode=='not_reviewable':analysis['repositories'][0]['artifacts'][1].pop('dependencyFileNamespaceReviewable')
    if mode=='duplicate':config['confirmations'].append(deepcopy(mapping))
    if mode=='conflict':config['confirmations'].append({**mapping,'namespace':'other'})
    if mode=='alternate_file':config['confirmations'].append({**mapping,'filePath':'another.yaml'})
    if mode in {'valid','saved_stale'}:validate_dependency_confirmations(config,previous,analysis,configuration_digest=config_digest(config))
    else:
        with pytest.raises(ApiError) as error:validate_dependency_confirmations(config,previous,analysis,configuration_digest=config_digest(config))
        assert error.value.code=='DEPENDENCY_NAMESPACE_CONFIRMATION_INVALID'


@pytest.mark.parametrize('extra,valid',[('',True),('---\napiVersion: v1\nkind: Secret\nmetadata: {name: secret}\n',False),('---\napiVersion: v1\nkind: ConfigMap\nmetadata: {name: settings}\n',False)])
def test_analysis_marks_namespace_reviewable_only_for_complete_pinned_dependency_file(extra,valid):
    raw=('apiVersion: v1\nkind: ConfigMap\nmetadata: {name: settings}\n'+extra).encode()
    blob=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
    def fetch(url, token=None):
        if '/commits/' in url:return {'sha':COMMIT}
        if '/trees/' in url:return {'tree':[dict(type='blob',mode='100644',path='settings.yaml',size=len(raw),sha=blob)]}
        return {'content':base64.b64encode(raw).decode()}
    result=analyze_repository({'repository':REPO,'revision':'main'},fetch=fetch)
    assert result['artifacts'][0].get('dependencyFileNamespaceReviewable',False) is valid
    assert not result['artifacts'][0].get('dependencyFileComplete',False)


@pytest.mark.parametrize('content',["apiVersion: v1\nkind: Secret\nkind: ConfigMap\nmetadata: {name: settings}\n", "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: settings}\ndata: {key: a, key: b}\n"])
def test_duplicate_yaml_keys_are_not_reviewable(content):
    raw=content.encode()
    blob=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
    def fetch(url, token=None):
        if '/commits/' in url:return {'sha':COMMIT}
        if '/trees/' in url:return {'tree':[dict(type='blob',mode='100644',path='settings.yaml',size=len(raw),sha=blob)]}
        return {'content':base64.b64encode(raw).decode()}
    result=analyze_repository({'repository':REPO,'revision':'main'},fetch=fetch)
    assert not result['artifacts'][0].get('dependencyFileNamespaceReviewable',False)
    assert not result['artifacts'][0].get('dependencyFileComplete',False)
