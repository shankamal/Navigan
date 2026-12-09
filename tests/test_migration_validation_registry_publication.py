from copy import deepcopy
from hashlib import sha256
from datetime import timedelta

import pytest
from navigan.modules.migration_management.validation_preparation import PreparationError, digest
from navigan.modules.migration_management.validation_registry_publication import prepare_publication, assess_publication, verify_archive_file
from test_migration_validation_contracts import binding, NOW
from test_migration_validation_rendering import doc, render, collected, SRC, IMG

RAW = b'{"schemaVersion":2}'
SHA = 'sha256:'+sha256(RAW).hexdigest()
REPO = 'registry.example/team/nginx'
DST = REPO+'@'+SHA
MAPPING = {**IMG,'targetImage':DST,'sourceDigest':SHA}


def fixtures():
    d=doc(); c=render([d],image_mappings=[MAPPING]); a=collected(d)
    a['source']['digest']=SHA; a['validation'].pop('digest')
    a.update(artifactId='ART-test',contentFormat='OCI_ARCHIVE',replayRequired=True,objectRole='COLLECTED_ARTIFACT',
             storage=dict(bucket='private',key='scope/image.tar',versionId='v1',sha256='a'*64,sizeBytes=100,
                          storageVerification='PINNED_VERSION_METADATA_VERIFIED'))
    e=dict(schemaVersion=1,kind='MIGRATION_WORKSPACE_EXPORT',exportId='EXP-test',workspaceId='AWS-test',migrationId='MIG-test',
           customerId='CUS-test',sourceClusterId='SRC-test',migrationVersion=1,inventoryDigest='a'*64,artifacts=[a])
    b=binding(renderedManifestDigest=c['manifestDigest'],mappingDigest=c['mappingDigest'],exportManifestDigest=digest(e))
    return c,b,e,[d],[MAPPING],[REPO]


def test_exact_plan_and_deduplication():
    args=fixtures(); before=deepcopy(args); p=prepare_publication(*args)
    assert len(p['requests'])==1 and p['requests'][0]['targetImage']==DST
    assert p['requests'][0]['archive']['versionId']=='v1'
    assert p['status']=='PUBLICATION_AUTHORIZATION_REQUIRED' and p['targetReady'] is False
    assert args==before and p==prepare_publication(*args)


@pytest.mark.parametrize('index,key,value,code',[
    (0,'mappingDigest','b'*64,'PUBLICATION_CANDIDATE_BINDING_MISMATCH'),
    (2,'workspaceId','OTHER','PUBLICATION_EXPORT_BINDING_MISMATCH'),
    (2,'customerId','OTHER','PUBLICATION_EXPORT_BINDING_MISMATCH'),
    (2,'inventoryDigest','b'*64,'PUBLICATION_EXPORT_BINDING_MISMATCH'),
])
def test_binding_mismatch(index,key,value,code):
    args=list(fixtures()); args[index][key]=value
    with pytest.raises(PreparationError,match=code): prepare_publication(*args)


@pytest.mark.parametrize('version', [2, 0, '1', True, None])
def test_reject_invalid_or_future_export_version_even_with_matching_hash(version):
    args = list(fixtures())
    args[2]['migrationVersion'] = version
    args[1] = args[1].model_copy(update={'exportManifestDigest': digest(args[2])})
    with pytest.raises(PreparationError, match='PUBLICATION_EXPORT_BINDING_MISMATCH'):
        prepare_publication(*args)


def test_destination_allowlist_is_exact():
    args=list(fixtures());args[-1]=['registry.example/team']
    with pytest.raises(PreparationError,match='PUBLICATION_DESTINATION_NOT_AUTHORIZED'): prepare_publication(*args)


@pytest.mark.parametrize('changes,code',[
    ({'replayRequired':False},'PUBLICATION_IMAGE_EXPORT_INVALID'),
    ({'storage':{}},'PUBLICATION_ARCHIVE_PIN_INVALID'),
    ({'workloads':[]},'COLLECTED_IMAGE_IDENTITY_AMBIGUOUS_OR_MISSING'),
    ({'status':'PENDING'},'COLLECTED_IMAGE_DIGEST_UNVERIFIED'),
])
def test_bad_artifact_even_with_matching_export_hash(changes,code):
    args=list(fixtures());args[2]['artifacts'][0].update(changes)
    args[1]=args[1].model_copy(update={'exportManifestDigest':digest(args[2])})
    with pytest.raises(PreparationError,match=code): prepare_publication(*args)


def observation(p, **kw):
    return dict(targetImage=DST,bindingDigest=p['bindingDigest'],publicationPlanDigest=p['publicationPlanDigest'],
                authenticated=True,httpStatus=200,registryDigest=SHA,manifestBytes=RAW,observedAt=NOW.isoformat(),**kw)


def test_registry_digest_observed_not_runtime_readiness():
    args=fixtures(); p=prepare_publication(*args); r=assess_publication(p,args[1],[observation(p)],now=NOW)
    assert r['allManifestDigestsObserved'] and not r['targetReady']
    assert r['workloadPullAuthorization']=='NOT_VERIFIED' and 'manifestBytes' not in str(r)


@pytest.mark.parametrize('change,expected',[
    ({'authenticated':False},'PENDING_EVIDENCE'),({'httpStatus':404},'PENDING_EVIDENCE'),
    ({'bindingDigest':'b'*64},'PENDING_EVIDENCE'),({'publicationPlanDigest':'b'*64},'PENDING_EVIDENCE'),
    ({'observedAt':(NOW-timedelta(minutes=6)).isoformat()},'PENDING_EVIDENCE'),
    ({'manifestBytes':b'wrong'},'DIGEST_MISMATCH'),({'registryDigest':'sha256:'+'b'*64},'DIGEST_MISMATCH'),
])
def test_unverified_registry_evidence(change,expected):
    args=fixtures();p=prepare_publication(*args);o=observation(p);o.update(change)
    r=assess_publication(p,args[1],[o],now=NOW)
    assert r['findings'][0]['status']==expected and not r['allManifestDigestsObserved']


def test_missing_and_duplicate_observations_pending():
    args=fixtures();p=prepare_publication(*args);o=observation(p)
    for rows in ([],[o,o]):
        assert not assess_publication(p,args[1],rows,now=NOW)['allManifestDigestsObserved']


def test_tampered_plan_rejected():
    args=fixtures();p=prepare_publication(*args);p['requests'][0]['archive']['versionId']='other'
    with pytest.raises(PreparationError,match='PUBLICATION_PLAN_BINDING_MISMATCH'):
        assess_publication(p,args[1],[],now=NOW)


def test_archive_preflight_size_and_full_hash(tmp_path,monkeypatch):
    path=tmp_path/'image.tar';path.write_bytes(b'archive')
    r={'archive':{'sizeBytes':7,'sha256':sha256(b'archive').hexdigest()},'digest':SHA}
    monkeypatch.setattr('navigan.modules.migration_management.validation_registry_publication.validate_archive',lambda p,s,check: {'digest':s})
    assert verify_archive_file(path,r)=={'digest':SHA}
    for bad,code in ((b'bad','PUBLICATION_ARCHIVE_SIZE_MISMATCH'),(b'badxxxx','PUBLICATION_ARCHIVE_CHECKSUM_MISMATCH')):
        path.write_bytes(bad)
        with pytest.raises(PreparationError,match=code): verify_archive_file(path,r)


def test_string_is_not_repository_allowlist():
    args=list(fixtures());args[-1]=REPO+'-other'
    with pytest.raises(PreparationError,match='PUBLICATION_DESTINATION_POLICY_INVALID'):
        prepare_publication(*args)


def test_real_oci_archive_preflight(tmp_path):
    import io
    import json
    import tarfile
    def encoded(value):
        return json.dumps(value,separators=(',',':')).encode()
    def descriptor(raw):
        return {'digest':'sha256:'+sha256(raw).hexdigest(),'size':len(raw)}
    config=encoded({'architecture':'amd64','os':'linux'})
    layer=b'layer bytes'
    manifest=encoded({'schemaVersion':2,'config':descriptor(config),'layers':[descriptor(layer)]})
    index=encoded({'schemaVersion':2,'manifests':[descriptor(manifest)]})
    files={'oci-layout':encoded({'imageLayoutVersion':'1.0.0'}),'index.json':index}
    for blob in (config,layer,manifest):
        files['blobs/sha256/'+sha256(blob).hexdigest()]=blob
    path=tmp_path/'image.tar'
    with tarfile.open(path,'w') as archive:
        for name,raw in files.items():
            entry=tarfile.TarInfo(name);entry.size=len(raw);archive.addfile(entry,io.BytesIO(raw))
    raw=path.read_bytes()
    result=verify_archive_file(path,{'archive':{'sizeBytes':len(raw),'sha256':sha256(raw).hexdigest()},'digest':descriptor(manifest)['digest']})
    assert result['integrity']=='VERIFIED' and result['platforms']==['linux/amd64'] and not result['targetReady']
