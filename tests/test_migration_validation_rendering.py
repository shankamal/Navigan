from copy import deepcopy
import pytest
from navigan.modules.migration_management.validation_preparation import PreparationError, digest
from navigan.modules.migration_management.validation_rendering import render_target_candidate

SHA = 'sha256:' + 'a'*64
SRC = 'nginx:1.2'
DST = 'registry.example/team/nginx@' + SHA
NS = {'sourceNamespace':'apps','targetNamespace':'apps','status':'REVIEWED'}
IMG = {'sourceImage':SRC,'sourceDigest':SHA,'targetImage':DST,'status':'REVIEWED'}
STORAGE = {'namespace':'apps','sourceClaim':'data','targetStorageClass':'gp3','targetCapacity':'2Gi','targetAccessMode':'ReadWriteOnce','status':'REVIEWED'}


def doc(kind='Deployment', name='app', api='apps/v1'):
    d={'apiVersion':api,'kind':kind,'metadata':{'namespace':'apps','name':name}}
    if kind in {'Deployment','StatefulSet','DaemonSet','Job','CronJob'}:
        spec={'template':{'spec':{'containers':[{'name':'app','image':SRC}],'initContainers':[{'name':'init','image':SRC}]}}}
        d['spec']={'jobTemplate':{'spec':spec}} if kind=='CronJob' else spec
    elif kind=='PersistentVolumeClaim':
        d['spec']={'storageClassName':'source','accessModes':['ReadWriteOnce'],'resources':{'requests':{'storage':'1Gi'}}}
    return d


def plan(d):
    return dict(apiVersion=d['apiVersion'],kind=d['kind'],**d['metadata'],treatment='RECREATE')


def render(docs, **changes):
    opts=dict(namespace_mappings=[NS],storage_mappings=[],image_mappings=[IMG],data_strategy='DATA_MIGRATION_HANDLED_SEPARATELY')
    opts.update(changes)
    selected=opts.pop('planned',[plan(d) for d in docs])
    return render_target_candidate(docs,selected,**opts)


@pytest.mark.parametrize('kind,api',[('Deployment','apps/v1'),('DaemonSet','apps/v1'),('StatefulSet','apps/v1'),('Job','batch/v1'),('CronJob','batch/v1')])
def test_render_containers_and_init_containers(kind,api):
    d=doc(kind,api=api); before=deepcopy(d)
    out=render([d]); result=out['documents'][0]
    spec=result['spec']['jobTemplate']['spec'] if kind=='CronJob' else result['spec']
    assert spec['template']['spec']['containers'][0]['image']==DST
    assert spec['template']['spec']['initContainers'][0]['image']==DST
    assert d==before and not out['targetReady'] and out['blockers']
    assert out['manifestDigest']==digest(out['documents'])


def test_reviewed_pvc_mapping_and_deterministic_hashes():
    claim=doc('PersistentVolumeClaim','data','v1'); app=doc()
    result=render([claim,app],storage_mappings=[STORAGE])
    rendered=next(d for d in result['documents'] if d['kind']=='PersistentVolumeClaim')
    assert rendered['spec']['storageClassName']=='gp3'
    assert rendered['spec']['resources']['requests']['storage']=='2Gi'
    assert claim['spec']['storageClassName']=='source'
    assert result==render([app,claim],storage_mappings=[STORAGE])


@pytest.mark.parametrize('changes,code',[
    ({'namespace_mappings':[]},'TARGET_NAMESPACE_MAPPING_SCOPE_MISMATCH'),
    ({'namespace_mappings':[{**NS,'targetNamespace':'other'}]},'CROSS_NAMESPACE_OR_UNREVIEWED_MAPPING_UNSUPPORTED'),
    ({'namespace_mappings':[{**NS,'status':'PROPOSED'}]},'CROSS_NAMESPACE_OR_UNREVIEWED_MAPPING_UNSUPPORTED'),
    ({'image_mappings':[]},'TARGET_IMAGE_MAPPING_REQUIRED'),
    ({'image_mappings':[IMG,IMG]},'TARGET_MAPPING_INVALID_OR_DUPLICATE'),
    ({'image_mappings':[{**IMG,'targetImage':'registry.example/team/nginx:latest'}]},'TARGET_IMAGE_DIGEST_OR_REFERENCE_INVALID'),
    ({'image_mappings':[{**IMG,'targetImage':'registry.example/team/nginx@sha256:'+'b'*64}]},'TARGET_IMAGE_DIGEST_OR_REFERENCE_INVALID'),
    ({'image_mappings':[{**IMG,'status':'PROPOSED'}]},'TARGET_IMAGE_MAPPING_UNVERIFIED'),
    ({'image_mappings':[IMG,{**IMG,'sourceImage':'unselected:1'}]},'UNUSED_TARGET_MAPPING'),
])
def test_reject_unreviewed_or_unbound_mappings(changes,code):
    with pytest.raises(PreparationError,match=code): render([doc()],**changes)


@pytest.mark.parametrize('mapping,code',[(None,'REVIEWED_STORAGE_MAPPING_REQUIRED'),({**STORAGE,'targetCapacity':'1Mi'},'STORAGE_MAPPING_REQUIREMENTS_CONFLICT'),({**STORAGE,'targetAccessMode':'ReadWriteMany'},'STORAGE_MAPPING_REQUIREMENTS_CONFLICT')])
def test_invalid_pvc_mapping(mapping,code):
    with pytest.raises(PreparationError,match=code):
        render([doc('PersistentVolumeClaim','data','v1')],image_mappings=[],storage_mappings=[mapping] if mapping else [])


@pytest.mark.parametrize('field',['volumeName','dataSource','dataSourceRef','selector'])
def test_bound_pvc_never_silently_rewritten(field):
    d=doc('PersistentVolumeClaim','data','v1');d['spec'][field]='source-specific'
    with pytest.raises(PreparationError,match='SOURCE_BOUND_PVC_REQUIRES_REVIEW'):
        render([d],image_mappings=[],storage_mappings=[STORAGE])


def test_statefulset_claim_templates_need_separate_mapping():
    d=doc('StatefulSet');d['spec']['volumeClaimTemplates']=[{'metadata':{'name':'data'}}]
    with pytest.raises(PreparationError,match='STATEFULSET_TEMPLATE_MAPPING_REQUIRED'): render([d])


def test_statefulset_claim_selection_cannot_be_stateless():
    with pytest.raises(PreparationError,match='PERSISTENT_DATA_STRATEGY_CONFLICT'):
        render([doc('PersistentVolumeClaim','data','v1')],image_mappings=[],storage_mappings=[STORAGE],data_strategy='NO_PERSISTENT_DATA')


def test_exact_scope_and_prerequisites():
    d=doc(); selected=[plan(d),dict(apiVersion='v1',kind='Namespace',namespace=None,name='apps',treatment='RECREATE'),dict(apiVersion='v1',kind='Secret',namespace='apps',name='secret',treatment='RECREATE')]
    assert render([d],planned=selected)['targetReady'] is False
    with pytest.raises(PreparationError,match='MANIFEST_SCOPE_INCOMPLETE'):
        render([],planned=selected,image_mappings=[])
    with pytest.raises(PreparationError,match='MANIFEST_SCOPE_MISMATCH'):
        render([d,d],planned=selected)


@pytest.mark.parametrize('field,value',[('clusterIP','10.0.0.1'),('clusterIPs',['10.0.0.1']),('externalIPs',['10.0.0.1']),('ports',[{'nodePort':30001}])])
def test_service_source_bound_fields_blocked(field,value):
    d=doc('Service','app','v1');d['spec']={field:value}
    with pytest.raises(PreparationError,match='SOURCE_BOUND_SERVICE_REQUIRES_REVIEW'): render([d],image_mappings=[])


def collected(d):
    links=[{**plan(d),'containerName':name,'containerType':typ} for name,typ in [('app','APPLICATION'),('init','INIT')]]
    return {'kind':'IMAGE','status':'COLLECTED','source':{'reference':SRC,'digest':SHA},
            'validation':{'format':'OCI_ARCHIVE','integrity':'VERIFIED','content':'COMPLETE','digest':SHA},'workloads':links}


def test_verified_image_links_and_digest():
    from navigan.modules.migration_management.validation_rendering import verify_collected_images
    d=doc(); a=collected(d)
    verify_collected_images([d],[a],[IMG])
    for artifacts in ([],[a,a],[{**a,'workloads':a['workloads'][:1]}]):
        with pytest.raises(PreparationError,match='COLLECTED_IMAGE_IDENTITY_AMBIGUOUS_OR_MISSING'):
            verify_collected_images([d],artifacts,[IMG])
    for changed in ({**a,'status':'FAILED'}, {**a,'validation':{**a['validation'],'integrity':'NOT_VERIFIED'}}):
        with pytest.raises(PreparationError,match='COLLECTED_IMAGE_DIGEST_UNVERIFIED'):
            verify_collected_images([d],[changed],[IMG])
    with pytest.raises(PreparationError,match='COLLECTED_IMAGE_DIGEST_UNVERIFIED'):
        verify_collected_images([d],[a],[{**IMG,'sourceDigest':'sha256:'+'b'*64}])


def test_bind_collected_reference_to_application_and_init_container():
    from navigan.modules.migration_management.validation_rendering import bind_collected_image_references

    manifest = doc()
    image = collected(manifest)
    reference = f'mirror.example/team/nginx@{SHA}'
    image['source']['reference'] = reference
    bound, = bind_collected_image_references([manifest], [image])

    for field in ('containers', 'initContainers'):
        assert bound['spec']['template']['spec'][field][0]['image'] == reference
        assert manifest['spec']['template']['spec'][field][0]['image'] == SRC

    wrong_type = {**image, 'workloads': [image['workloads'][0]]}
    for artifacts in ([wrong_type], [image, {**image, 'source': {**image['source'], 'reference': SRC}}]):
        with pytest.raises(PreparationError, match='COLLECTED_IMAGE_IDENTITY_AMBIGUOUS_OR_MISSING'):
            bind_collected_image_references([manifest], artifacts)

    manifest['spec']['template']['spec']['containers'][0]['image'] = f'nginx@sha256:{"b" * 64}'
    with pytest.raises(PreparationError, match='SOURCE_IMAGE_DIGEST_CONFLICT'):
        bind_collected_image_references([manifest], [image])


def test_external_volume_and_stateless_claim_require_review():
    d=doc(); pod=d['spec']['template']['spec']
    pod['volumes']=[{'name':'data','hostPath':{'path':'/data'}}]
    with pytest.raises(PreparationError,match='SOURCE_VOLUME_TYPE_REQUIRES_REVIEW'): render([d])
    pod['volumes']=[{'name':'data','persistentVolumeClaim':{'claimName':'data'}}]
    with pytest.raises(PreparationError,match='PERSISTENT_DATA_STRATEGY_CONFLICT'): render([d],data_strategy='NO_PERSISTENT_DATA')


def test_candidate_integration_retains_source_blockers(monkeypatch):
    from navigan.modules.migration_management import validation_integration as vi
    d=doc(); selected=[plan(d)]
    args=dict(read_bundle=lambda pin:None,namespace_mappings=[NS],storage_mappings=[],image_mappings=[IMG])
    context={'dataStrategy':'DATA_MIGRATION_HANDLED_SEPARATELY'}
    monkeypatch.setattr(vi,'_resolve_plain_export',lambda *a,**kw:({'blockers':{'SELECTED_DEFINITION_MISSING':1}},[d],a[3]))
    with pytest.raises(PreparationError,match='DEPLOYMENT_PACKAGE_INCOMPLETE'):
        vi.render_plain_export_candidate({},context,[collected(d)],selected,**args)
    monkeypatch.setattr(vi,'_resolve_plain_export',lambda *a,**kw:({'blockers':{'TARGET_SECRET_CONFIGURATION_REQUIRED':1}},[d],a[3]))
    result=vi.render_plain_export_candidate({},context,[collected(d)],selected,**args)
    assert result['targetReady'] is False and result['sourceCoverage']['blockers']
    with pytest.raises(PreparationError,match='COLLECTED_IMAGE_IDENTITY_AMBIGUOUS_OR_MISSING'):
        vi.render_plain_export_candidate({},context,[],selected,**args)


def stateful_case(replicas=1):
    d=doc('StatefulSet','db')
    d['spec']['replicas']=replicas
    d['spec']['volumeClaimTemplates']=[{'metadata':{'name':'data'},'spec':deepcopy(doc('PersistentVolumeClaim','data','v1')['spec'])}]
    bindings=[]; storage=[]; claims=[]
    observed=[{**plan(d),'replicas':replicas,'volumeClaimTemplateNames':['data']}]
    for i in range(replicas):
        name=f'data-db-{i}'
        claim=plan(doc('PersistentVolumeClaim',name,'v1'))
        claims.append(claim)
        bindings.append({'namespace':'apps','statefulSet':'db','template':'data','sourceClaim':name,'ordinal':i,'status':'REVIEWED'})
        storage.append({**STORAGE,'sourceClaim':name})
        observed.append({**claim,'requestedStorage':'1Gi','accessModes':['ReadWriteOnce'],'volumeMode':'Filesystem'})
    return d,dict(planned=[plan(d),*claims],claim_bindings=bindings,storage_mappings=storage,source_resources=observed)


def test_controller_claims_render_once_with_reviewed_bindings():
    d,opts=stateful_case(2); before=deepcopy(d)
    result=render([d],**opts)
    assert d==before and len(result['documents'])==1
    assert result['documents'][0]['spec']['volumeClaimTemplates'][0]['spec']['storageClassName']=='gp3'
    assert result['documents'][0]['spec']['volumeClaimTemplates'][0]['spec']['resources']['requests']['storage']=='2Gi'
    assert [c['name'] for c in result['controllerManagedClaims']]==['data-db-0','data-db-1']
    assert not result['targetReady']
    assert result==render([d],**{**opts,'claim_bindings':list(reversed(opts['claim_bindings']))})


@pytest.mark.parametrize('case,code',[
    ('unreviewed','STATEFULSET_BINDING_UNREVIEWED'),
    ('wrong-name','STATEFULSET_BINDING_INVALID'),
    ('missing-ordinal','STATEFULSET_CLAIM_ORDINAL_COVERAGE_INCOMPLETE'),
    ('missing-inventory','STATEFULSET_SOURCE_INVENTORY_REQUIRED'),
    ('wrong-template','STATEFULSET_SOURCE_TEMPLATE_UNVERIFIED'),
    ('replicas','STATEFULSET_REPLICA_EVIDENCE_MISMATCH'),
    ('claim-capacity','STATEFULSET_CLAIM_REQUIREMENTS_CONFLICT'),
    ('claim-mode','STATEFULSET_CLAIM_REQUIREMENTS_CONFLICT'),
    ('different-mappings','STATEFULSET_TEMPLATE_MAPPING_CONFLICT'),
    ('duplicate-definition','STATEFULSET_CLAIM_SCOPE_OR_DUPLICATE'),
    ('independent-reference','STATEFULSET_CLAIM_INDEPENDENT_REFERENCE'),
    ('unselected-claim','STATEFULSET_CLAIM_SCOPE_OR_DUPLICATE'),
    ('stateless','PERSISTENT_DATA_STRATEGY_CONFLICT'),
])
def test_controller_claim_conflicts_remain_blocked(case,code):
    d,opts=stateful_case(2); docs=[d]
    if case=='unreviewed': opts['claim_bindings'][0]['status']='PROPOSED'
    elif case=='wrong-name': opts['claim_bindings'][0]['sourceClaim']='unrelated'
    elif case=='missing-ordinal': opts['claim_bindings'].pop()
    elif case=='missing-inventory': opts['source_resources'].pop()
    elif case=='wrong-template': opts['source_resources'][0]['volumeClaimTemplateNames']=[]
    elif case=='replicas': opts['source_resources'][0]['replicas']=1
    elif case=='claim-capacity': opts['source_resources'][1]['requestedStorage']='3Gi'
    elif case=='claim-mode': opts['source_resources'][1]['volumeMode']='Block'
    elif case=='different-mappings': opts['storage_mappings'][0]['targetStorageClass']='other'
    elif case=='duplicate-definition': docs.append(doc('PersistentVolumeClaim','data-db-0','v1'))
    elif case=='independent-reference': d['spec']['template']['spec']['volumes']=[{'name':'existing','persistentVolumeClaim':{'claimName':'data-db-0'}}]
    elif case=='unselected-claim': opts['planned'].pop()
    elif case=='stateless': opts['data_strategy']='NO_PERSISTENT_DATA'
    with pytest.raises(PreparationError,match=code): render(docs,**opts)


def test_controller_claim_integration_only_allows_exact_missing_claims(monkeypatch):
    from navigan.modules.migration_management import validation_integration as vi
    d,opts=stateful_case(); planned=opts.pop('planned')
    coverage={'blockers':{'SELECTED_DEFINITION_MISSING':1},'resourceFindings':[
        {**planned[1],'blockers':['SELECTED_DEFINITION_MISSING']}]}
    monkeypatch.setattr(vi,'_resolve_plain_export',lambda *a,**kw:(coverage,[d],a[3]))
    args=dict(read_bundle=lambda pin:None,namespace_mappings=[NS],image_mappings=[IMG],**opts)
    result=vi.render_plain_export_candidate({}, {'dataStrategy':'DATA_MIGRATION_HANDLED_SEPARATELY'},[collected(d)],planned,**args)
    assert result['controllerManagedClaims'][0]['name']=='data-db-0' and result['targetReady'] is False
    coverage['resourceFindings'][0]['name']='unrelated'
    with pytest.raises(PreparationError,match='DEPLOYMENT_PACKAGE_INCOMPLETE'):
        vi.render_plain_export_candidate({}, {'dataStrategy':'DATA_MIGRATION_HANDLED_SEPARATELY'},[collected(d)],planned,**args)
