from copy import deepcopy
from datetime import timedelta

import pytest

from navigan.modules.migration_management.validation_preparation import PreparationError, digest
from navigan.modules.migration_management.validation_target_resources import assess_target_resources
from test_migration_validation_contracts import NOW, binding

DOC = {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'settings','namespace':'apps'},'data':{'key':'value'}}
KEY = {'apiVersion':'v1','kind':'ConfigMap','name':'settings','namespace':'apps'}
CANDIDATE = {'documents':[DOC],'manifestDigest':digest([DOC]),'mappingDigest':'a'*64,'preparationStatus':'TARGET_CANDIDATE_RENDERED'}
BINDING = binding(renderedManifestDigest=CANDIDATE['manifestDigest'])
CONTEXT = digest(BINDING.model_dump(mode='json'))
ABSENT = {'apiVersion':'v1','kind':'Status','status':'Failure','code':404,'reason':'NotFound','details':{'name':'settings','kind':'configmaps'}}
ACTUAL = deepcopy(DOC)
ACTUAL['metadata'].update(uid='uid-1',resourceVersion='123',creationTimestamp='2026-11-27T07:00:00Z')
ACTUAL['status'] = {'ignored':True}
REVIEW = {**KEY,'bindingDigest':CONTEXT,'decision':'REUSE_REVIEWED','uid':'uid-1','resourceVersion':'123',
          'observedConfigurationDigest':digest(DOC),'desiredManifestDigest':digest(DOC)}


def obs(resource=ABSENT,status=404,**overrides):
    return {**KEY,'bindingDigest':CONTEXT,'requestPath':'/api/v1/namespaces/apps/configmaps/settings',
            'apiServed':True,'namespaceActive':True,'observedAt':NOW.isoformat(),
            'httpStatus':status,'resource':deepcopy(resource),**overrides}


def assess(observations=(), reviews=(), candidate=CANDIDATE, b=BINDING):
    result = assess_target_resources(candidate,b,observations,reviews,now=NOW)
    assert result['targetReady'] is False
    assert 'documents' not in result
    return result['findings'][0]


def test_inventory_omission_is_not_absence():
    assert assess()['action'] == 'PENDING_EVIDENCE'


def test_exact_get_not_found_is_create_candidate():
    assert assess([obs()])['action'] == 'CREATE_CANDIDATE'


@pytest.mark.parametrize('changes',[
    {'bindingDigest':'b'*64},{'requestPath':'/other'}, {'namespaceActive':False}, {'apiServed':False},
    {'observedAt':(NOW-timedelta(minutes=6)).isoformat()}, {'observedAt':(NOW+timedelta(seconds=1)).isoformat()},
    {'observedAt':'invalid'},{'observedAt':'2026-11-27T08:00:00'}, {'httpStatus':403}, {'httpStatus':500},
    {'resource':{'kind':'Status','reason':'NotFound'}},
    {'resource':{**ABSENT,'details':{'name':'apps','kind':'namespaces'}}},
    {'resource':{**ABSENT,'details':{'name':'settings','kind':'configmaps','group':'apps'}}},
])
def test_incomplete_or_stale_absence_remains_pending(changes):
    assert assess([obs(**changes)])['action']=='PENDING_EVIDENCE'


def test_duplicate_evidence_is_pending():
    assert assess([obs(),obs()])['reason']=='AMBIGUOUS_TARGET_RESOURCE_EVIDENCE'


def test_existing_exact_match_requires_review():
    assert assess([obs(ACTUAL,200)])['reason']=='TARGET_OWNERSHIP_REVIEW_REQUIRED'
    assert assess([obs(ACTUAL,200)],[REVIEW])['action']=='REUSE_CANDIDATE'


@pytest.mark.parametrize('field,value',[
    ('resourceVersion','124'),('uid','other'),('observedConfigurationDigest','b'*64),
    ('desiredManifestDigest','b'*64),('bindingDigest','b'*64),('decision','CREATE'),
])
def test_reuse_approval_must_match_exact_current_object(field,value):
    assert assess([obs(ACTUAL,200)],[{**REVIEW,field:value}])['action']=='REVIEW_REQUIRED'


def test_object_identity_mismatch():
    actual=deepcopy(ACTUAL); actual['metadata']['namespace']='other'
    assert assess([obs(actual,200)],[REVIEW])['action']=='PENDING_EVIDENCE'


def test_conflict_does_not_leak_values_or_allow_reuse():
    actual=deepcopy(ACTUAL); actual['data']['key']='confidential-value'
    row=assess([obs(actual,200)],[REVIEW])
    assert row['action']=='CONFLICT' and 'confidential-value' not in str(row)


def test_additional_fields_require_review():
    actual=deepcopy(ACTUAL); actual['metadata']['annotations']={'injected':'value'}
    assert assess([obs(actual,200)],[REVIEW])['reason']=='TARGET_DEFAULTS_OR_ADDITIONAL_CONFIGURATION_REVIEW'


@pytest.mark.parametrize('field,value',[('ownerReferences',[{'uid':'parent'}]),('deletionTimestamp','now')])
def test_lifecycle_or_controller_ownership_requires_review(field,value):
    actual=deepcopy(ACTUAL); actual['metadata'][field]=value
    assert assess([obs(actual,200)],[REVIEW])['reason']=='TARGET_LIFECYCLE_OR_CONTROLLER_OWNERSHIP_REVIEW'


def test_candidate_binding_mismatch_fails_closed():
    with pytest.raises(PreparationError,match='TARGET_CANDIDATE_BINDING_MISMATCH'):
        assess(candidate={**CANDIDATE,'mappingDigest':'b'*64})


def test_out_of_scope_observation_or_review_rejected():
    for observations,reviews in [([obs(name='other')],[]),([],[{**REVIEW,'namespace':'other'}])]:
        with pytest.raises(PreparationError,match='TARGET_RESOURCE_EVIDENCE_OUTSIDE_SCOPE'):
            assess(observations,reviews)


def test_changed_migration_context_cannot_reuse_evidence():
    assert assess([obs(ACTUAL,200)],[REVIEW],b=binding(renderedManifestDigest=CANDIDATE['manifestDigest'],migrationVersion=2))['action']=='PENDING_EVIDENCE'


def test_removed_previously_reviewed_object_requires_new_review():
    assert assess([obs()],[REVIEW])['reason']=='PREVIOUS_REUSE_REVIEW_NO_LONGER_MATCHES'

def test_grouped_api_not_found_must_match_group_and_plural():
    doc={'apiVersion':'apps/v1','kind':'Deployment','metadata':{'name':'settings','namespace':'apps'}}
    candidate={**CANDIDATE,'documents':[doc],'manifestDigest':digest([doc])}
    b=binding(renderedManifestDigest=candidate['manifestDigest'])
    evidence=obs({**ABSENT,'details':{'name':'settings','kind':'deployments','group':'apps'}},
                 bindingDigest=digest(b.model_dump(mode='json')),apiVersion='apps/v1',kind='Deployment',
                 requestPath='/apis/apps/v1/namespaces/apps/deployments/settings')
    assert assess([evidence],candidate=candidate,b=b)['action']=='CREATE_CANDIDATE'
    evidence['resource']['details']['group']='other'
    assert assess([evidence],candidate=candidate,b=b)['action']=='PENDING_EVIDENCE'
