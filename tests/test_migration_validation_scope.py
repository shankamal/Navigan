from copy import deepcopy
import pytest
from navigan.modules.migration_management.validation_scope import resolve_scope, data_strategy_conflict
from navigan.modules.migration_management.validation_preparation import PreparationError

SOURCE = {'repository':'org/repo','commit':'a'*40,'filePath':'app.yaml'}

def res(kind='Deployment', name='app', ns='apps', api='apps/v1', **kw):
    return dict(apiVersion=api,kind=kind,name=name,namespace=ns,treatment='MIGRATE',**kw)

def document(r, missing=True):
    meta={'name':r['name']}
    if not missing: meta['namespace']=r['namespace']
    return {'apiVersion':r['apiVersion'],'kind':r['kind'],'metadata':meta}

def resolve(planned, docs, links, confirmations=()):
    artifact={'source':SOURCE,'workloads':links}
    return resolve_scope(planned,[(artifact,d) for d in docs],confirmations=confirmations)

def test_confirmed_namespace_and_dependency_resolved_without_mutation():
    app=res(); svc=res('Service',api='v1',dependency=True)
    docs=[document(app),document(svc)]; before=deepcopy(docs)
    report, rendered=resolve([app,svc],docs,[app],[{**app,**SOURCE}])
    assert docs==before and report['resolvedIdentities']==2 and report['admissionShapeVerified']==2
    assert report['blockers']=={} and report['targetReady'] is False
    assert all(d['metadata']['namespace']=='apps' for d in rendered)

@pytest.mark.parametrize('confirmation',[[],[{**res(),**SOURCE,'commit':'b'*40}],[{**res(),**SOURCE,'filePath':'other.yaml'}]])
def test_missing_or_stale_confirmation(confirmation):
    app=res(); report,_=resolve([app],[document(app)],[app],confirmation)
    assert report['blockers']['NAMESPACE_CONFIRMATION_REQUIRED']==1


def test_ambiguous_namespace_not_guessed():
    app, other = res(), res(ns='other')
    report, rendered = resolve([app, other], [document(app)], [app], [{**app, **SOURCE}])

    assert report['blockers']['AMBIGUOUS_NAMESPACE'] == 1
    assert rendered == []
    assert {
        finding['namespace']
        for finding in report['resourceFindings']
        if 'AMBIGUOUS_NAMESPACE' in finding['blockers']
    } == {'apps', 'other'}


def test_cross_namespace_linkage_rejected():
    app=res(); other=res(name='other',ns='other'); report,_=resolve([app,other],[document(app)],[app,other],[{**app,**SOURCE}])
    assert report['blockers']['NAMESPACE_LINKAGE_UNVERIFIED']==1


def test_explicit_wrong_namespace_never_rewritten():
    app=res(); report,_=resolve([app],[document(res(ns='wrong'),False)],[app],[{**app,**SOURCE}])
    assert report['blockers']['DOCUMENT_OUTSIDE_EXACT_SCOPE']==1


def test_extra_and_missing_dependencies_are_blockers():
    app=res(); cfg=res('ConfigMap','settings',api='v1',dependency=True); extra=res('Job','job',api='batch/v1')
    report,_=resolve([app,cfg],[document(app),document(extra)],[app],[{**app,**SOURCE}])
    assert report['blockers']=={'DOCUMENT_OUTSIDE_EXACT_SCOPE':1,'SELECTED_DEFINITION_MISSING':1}
    assert report['missingByKind']=={'ConfigMap':1}


def test_duplicate_and_secret_are_not_usable():
    app=res(); secret=res('Secret','secret',api='v1',dependency=True)
    report,docs=resolve([app,secret],[document(app,False),document(app,False),document(secret,False)],[app])
    assert report['blockers']['DUPLICATE_SELECTED_DEFINITION']==1
    assert report['blockers']['TARGET_SECRET_CONFIGURATION_REQUIRED']==1 and not docs


def test_namespace_is_not_namespaced_or_implicitly_created():
    app=res(); ns=res('Namespace','apps',None,'v1',dependency=True)
    report,_=resolve([app,ns],[document(app,False),document(ns)],[app])
    assert report['blockers']['TARGET_NAMESPACE_PREPARATION_REQUIRED']==1


def test_second_workload_requires_its_own_review():
    app=res(); other=res(name='second'); report,_=resolve([app,other],[document(other)],[app,other],[{**app,**SOURCE}])
    assert report['blockers']['NAMESPACE_CONFIRMATION_REQUIRED']==1


@pytest.mark.parametrize('present',[False,True])
def test_namespace_and_secret_are_explicit_prerequisites_not_missing_manifests(present):
    app=res(); ns=res('Namespace','apps',None,'v1',dependency=True); secret=res('Secret','secret',api='v1',dependency=True)
    docs=[document(app,False)]
    if present:
        docs.extend([{'apiVersion':'v1','kind':'Namespace','metadata':{'name':'apps'}},
                     {**document(secret,False),'stringData':{'password':'NEVER_RETURN_THIS'}}])
    report,usable=resolve([app,ns,secret],docs,[app])
    assert report['targetPrerequisiteCount']==2 and report['missingByKind']=={}
    assert report['blockers']=={'TARGET_NAMESPACE_PREPARATION_REQUIRED':1,'TARGET_SECRET_CONFIGURATION_REQUIRED':1}
    assert usable==[docs[0]] and report['targetReady'] is False
    assert 'NEVER_RETURN_THIS' not in repr(report) and 'NEVER_RETURN_THIS' not in repr(usable)
    assert all(f['sourceDefinitionObserved']==present for f in report['resourceFindings'] if f['kind'] in {'Secret','Namespace'})


def test_only_exact_explicit_retirement_is_excluded():
    app=res(); job=res('Job','old',api='batch/v1'); job['treatment']='RETIRE'
    report,usable=resolve([app,job],[document(app,False),document(job,False)],[app])
    assert report['blockers']=={} and report['decisions']['EXPLICITLY_RETIRED_DEFINITION']==1
    assert len(usable)==1
    report,_=resolve([app,job],[document(app,False),document(job)],[app])
    assert report['blockers']['DOCUMENT_OUTSIDE_EXACT_SCOPE']==1


def test_namespace_ambiguity_includes_retired_resources():
    app=res(); other=res(ns='other'); other['treatment']='RETIRE'
    report,_=resolve([app,other],[document(app)],[app],[{**app,**SOURCE}])
    assert report['blockers']['AMBIGUOUS_NAMESPACE']==1


def test_duplicate_identity_across_treatments_is_rejected():
    app=res()
    with pytest.raises(PreparationError,match='PLANNED_SCOPE_INVALID'):
        resolve([app,{**app,'treatment':'RETIRE'}],[document(app,False)],[app])


@pytest.mark.parametrize('kind,ns,name',[('Namespace',None,'kube-system'),('Secret','kube-system','secret'),('Namespace','apps','apps')])
def test_invalid_prerequisite_identity_rejected(kind,ns,name):
    with pytest.raises(PreparationError,match='RESOURCE_IDENTITY_INVALID'):
        resolve([res(kind,name,ns,'v1')],[],[])


@pytest.mark.parametrize('strategy,treatment,expected',[
    ('NO_PERSISTENT_DATA','MIGRATE',True),('NO_PERSISTENT_DATA','RECREATE',True),
    ('NO_PERSISTENT_DATA','RETIRE',False),('DATA_MIGRATION_HANDLED_SEPARATELY','MIGRATE',False)])
def test_persistent_claim_strategy_conflict(strategy,treatment,expected):
    claim=res('PersistentVolumeClaim','data',api='v1'); claim['treatment']=treatment
    assert data_strategy_conflict([claim],strategy) is expected


def test_resource_level_blocker_identifies_missing_confirmation():
    app=res(); report,_=resolve([app],[document(app)],[app])
    assert report['resourceFindings'][0]['blockers']==['NAMESPACE_CONFIRMATION_REQUIRED','SELECTED_DEFINITION_MISSING']
