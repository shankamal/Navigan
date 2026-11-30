from copy import deepcopy
import base64
import hashlib
import pytest
from navigan.modules.migration_management.artifact_workspace import plan_artifacts
from navigan.modules.migration_management.deployment_sources import analyze_repository, build_report, config_digest

COMMIT='a'*40
REPO='example/app'
NS='shop'

def resource(kind='ConfigMap', name='settings', namespace=NS, api='v1'):
    return dict(apiVersion=api, kind=kind, name=name, namespace=namespace)

def artifact(r, path):
    return dict(repository=REPO, commit=COMMIT, filePath=path, format='MANIFESTS', resource=r, dependencyFileComplete=True)

def report(*, deps=None, candidates=None, second=False, status='ANALYZED'):
    deps = deps if deps is not None else [resource()]
    candidates = candidates if candidates is not None else [artifact(r,'settings.yaml') for r in deps]
    app = resource('Deployment','app',api='apps/v1')
    refs = [{'kind':r['kind'],'name':r['name']} for r in deps]
    resources = [{**app,'dependencyReferences':refs}, *deps]
    artifacts = [artifact(app,'app.yaml'), *candidates]
    if second:
        other = resource('Deployment','second',api='apps/v1')
        resources.append({**other,'dependencyReferences':refs})
        artifacts.append(artifact(other,'second.yaml'))
    config = {'repositories':[{'repository':REPO,'revision':'main'}],'registries':[]}
    source = {'source_cluster_id':'SRC-test','delivery_configuration':{'deploymentDiscovery':config,
        'deploymentAnalysis':{'configurationDigest':config_digest(config),'inventoryDigest':'digest',
        'analyzedAt':'2026-11-27T00:00:00Z','repositories':[{'repository':REPO,'commit':COMMIT,'status':status,'artifacts':artifacts}]}}}
    return build_report({'migration_id':'MIG-test'},{'inventoryDigest':'digest','resources':resources},source)

def dependency_files(r, namespaces=(NS,)):
    return [a for a in plan_artifacts(r,namespaces) if a['kind']=='REPOSITORY_DEFINITION' and a['source']['filePath'] not in ('app.yaml','second.yaml')]

@pytest.mark.parametrize('kind',['ConfigMap','Service','ServiceAccount','PersistentVolumeClaim'])
def test_exact_dependency_file_enrolled(kind):
    r=report(deps=[resource(kind)])
    before=deepcopy(r)
    a,=dependency_files(r)
    assert a['source']==dict(repository=REPO,commit=COMMIT,filePath='settings.yaml',format='MANIFESTS')
    assert a['status']=='PENDING_COLLECTION' and a['validationStatus']=='NOT_VALIDATED'
    assert a['workloads']==[resource('Deployment','app',api='apps/v1')]
    assert r==before

@pytest.mark.parametrize('kind',['Secret','Namespace','Role','ClusterRole'])
def test_unsupported_dependency_not_enrolled(kind):
    assert dependency_files(report(deps=[resource(kind)]))==[]

def test_dedup_multiple_workloads_and_dependency_documents():
    r=report(deps=[resource(),resource('Service','api')],second=True)
    a,=dependency_files(r)
    assert len(a['workloads'])==2
    assert dependency_files(r)==dependency_files(r)

@pytest.mark.parametrize('mode',['stale','partial','outside','not_observed','namespace_missing','ambiguous','mixed_secret','unrelated','duplicate','wrong_api','bad_path','wrong_commit','legacy_analysis'])
def test_unverified_dependency_not_auto_enrolled(mode):
    d=resource(); candidates=[artifact(d,'settings.yaml')]; status='ANALYZED'
    if mode=='namespace_missing': candidates=[artifact({**d,'namespace':None},'settings.yaml')]
    if mode=='ambiguous': candidates.append(artifact(d,'other.yaml'))
    if mode=='mixed_secret': candidates.append(artifact(resource('Secret','password'),'settings.yaml'))
    if mode=='unrelated': candidates.append(artifact(resource('ConfigMap','unrelated'),'settings.yaml'))
    if mode=='duplicate': candidates.append(deepcopy(candidates[0]))
    if mode=='wrong_api': candidates=[artifact({**d,'apiVersion':'custom/v1'},'settings.yaml')]
    if mode=='bad_path': candidates=[artifact(d,'../settings.yaml')]
    if mode=='wrong_commit': candidates[0]['commit']='b'*40
    if mode=='legacy_analysis': candidates[0].pop('dependencyFileComplete')
    if mode=='partial': status='PARTIAL'
    r=report(candidates=candidates,status=status)
    if mode=='stale': r['analysisCurrent']=False
    if mode=='not_observed': r['workloads'][0]['dependencies'][0]['status']='NOT_OBSERVED'
    assert dependency_files(r,('other',) if mode=='outside' else (NS,))==[]


def test_existing_workload_file_not_enrolled_twice():
    d=resource(); r=report(candidates=[artifact(d,'app.yaml')])
    a=plan_artifacts(r,[NS]); assert len(a)==1
    assert a[0]['source']['filePath']=='app.yaml'


def test_mixed_exact_and_namespace_less_candidates_need_review():
    d=resource(); r=report(candidates=[artifact(d,'settings.yaml'),artifact({**d,'namespace':None},'other.yaml')])
    assert dependency_files(r)==[]


def test_cross_namespace_candidate_and_unreferenced_file_are_not_added():
    d=resource(); r=report(candidates=[artifact({**d,'namespace':'another'},'foreign.yaml'),
                                      artifact(resource('ConfigMap','unreferenced'),'unused.yaml')])
    assert dependency_files(r)==[]


def test_candidate_metadata_cannot_expand_provenance():
    r=report(); c=r['workloads'][0]['dependencies'][0]['sourceCandidates'][0]
    c.update(token='NOT_IN_INDEX', content='NOT_IN_INDEX')
    a,=dependency_files(r)
    assert 'NOT_IN_INDEX' not in repr(a)


def test_file_shared_by_exact_and_ambiguous_dependency_is_not_added():
    d=resource(); svc=resource('Service','api')
    r=report(deps=[d,svc], candidates=[artifact(d,'settings.yaml'),artifact(svc,'settings.yaml'),artifact(svc,'other.yaml')])
    assert dependency_files(r)==[]


@pytest.mark.parametrize('extra,eligible', [('', True),
    ('---\napiVersion: v1\nkind: Secret\nmetadata: {name: password, namespace: shop}\nstringData: {password: NEVER_RETURN}\n', False),
    ('---\napiVersion: v1\nkind: ConfigMap\nmetadata: {name: other}\n', False),
    ('---\nunknown: document\n', False),
    ('---\napiVersion: v1\nkind: ConfigMap\nmetadata: {name: settings, namespace: shop}\n', False),
    ('---\n# empty document\n' * 101, False)])
def test_repository_analysis_marks_only_complete_plain_dependency_file(extra, eligible):
    raw=('apiVersion: v1\nkind: ConfigMap\nmetadata: {name: settings, namespace: shop}\n' + extra).encode()
    blob=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
    def fetch(url, token=None):
        if '/commits/' in url: return {'sha':COMMIT}
        if '/trees/' in url: return {'tree':[dict(type='blob',mode='100644',path='settings.yaml',size=len(raw),sha=blob)]}
        assert url.endswith(blob)
        return {'content':base64.b64encode(raw).decode()}
    analyzed=analyze_repository({'repository':REPO,'revision':'main'},fetch=fetch)
    settings=next(a for a in analyzed['artifacts'] if a['resource']['name']=='settings')
    assert settings.get('dependencyFileComplete', False) is eligible
    assert 'NEVER_RETURN' not in repr(analyzed)


def test_unverified_blob_cannot_mark_dependency_file_complete():
    raw=b'apiVersion: v1\nkind: ConfigMap\nmetadata: {name: settings, namespace: shop}\n'
    def fetch(url, token=None):
        if '/commits/' in url: return {'sha':COMMIT}
        if '/trees/' in url: return {'tree':[dict(type='blob',mode='100644',path='settings.yaml',size=len(raw),sha='b'*40)]}
        return {'content':base64.b64encode(raw).decode()}
    analyzed=analyze_repository({'repository':REPO,'revision':'main'},fetch=fetch)
    assert not analyzed['artifacts'][0].get('dependencyFileComplete',False)
