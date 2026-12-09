"""Provider-neutral image publication preparation, not a registered writer.

All inputs must be resolved by the backend from trusted reviewed records. This
module never obtains credentials, contacts a registry, or authorizes a push.
"""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from .image_collector import MAX_ARCHIVE, validate_archive
from .validation_preparation import HEX, digest, export_version_compatible, require, validate_admission_document
from .validation_rendering import WORKLOADS, _pod_spec, _render_image, verify_collected_images
from .deployment_sources import image_parts


def _containers(documents):
    result = {}
    for doc in documents:
        key = validate_admission_document(doc)
        if doc['kind'] not in WORKLOADS:
            continue
        for field, typ in (('containers', 'APPLICATION'), ('initContainers', 'INIT')):
            for container in _pod_spec(doc).get(field, []):
                name, image = container.get('name'), container.get('image')
                identity = (*key, typ, name)
                require(isinstance(name, str) and name and isinstance(image, str) and image
                        and identity not in result, 'PUBLICATION_CONTAINER_SCOPE_INVALID')
                result[identity] = image
    return result


def _pin(pin):
    require(isinstance(pin, dict) and all(isinstance(pin.get(k), str) and pin[k]
            for k in ('bucket', 'key', 'versionId', 'sha256'))
            and pin['versionId'] != 'null' and HEX.fullmatch(pin['sha256'])
            and type(pin.get('sizeBytes')) is int and 0 < pin['sizeBytes'] <= MAX_ARCHIVE
            and pin.get('storageVerification') == 'PINNED_VERSION_METADATA_VERIFIED',
            'PUBLICATION_ARCHIVE_PIN_INVALID')
    return {k: pin[k] for k in ('bucket', 'key', 'versionId', 'sha256', 'sizeBytes')}


def prepare_publication(candidate, binding, export, source_documents, image_mappings, allowed_repositories):
    """Prepare exact, immutable requests from a verified export and reviewed mappings.

    allowed_repositories is the exact server-authorized repository allowlist for
    this destination; it is not a list supplied by a UI or derived from images.
    The caller must verify the binding and export against live backend state.
    """
    require(candidate.get('preparationStatus') == 'TARGET_CANDIDATE_RENDERED'
            and digest(candidate['documents']) == candidate.get('manifestDigest') == binding.renderedManifestDigest
            and candidate.get('mappingDigest') == binding.mappingDigest,
            'PUBLICATION_CANDIDATE_BINDING_MISMATCH')
    require(export.get('schemaVersion') == 1 and export.get('kind') == 'MIGRATION_WORKSPACE_EXPORT'
            and digest(export) == binding.exportManifestDigest, 'PUBLICATION_EXPORT_BINDING_MISMATCH')
    for field in ('exportId', 'workspaceId', 'migrationId', 'customerId', 'sourceClusterId'):
        require(export.get(field) == getattr(binding, field), 'PUBLICATION_EXPORT_BINDING_MISMATCH')
    require(export_version_compatible(export.get('migrationVersion'), binding.migrationVersion),
            'PUBLICATION_EXPORT_BINDING_MISMATCH')
    require(export.get('inventoryDigest') == binding.sourceInventoryDigest, 'PUBLICATION_EXPORT_BINDING_MISMATCH')
    require(isinstance(allowed_repositories, (list, tuple, set, frozenset))
            and all(isinstance(r, str) and r for r in allowed_repositories),
            'PUBLICATION_DESTINATION_POLICY_INVALID')
    source, target = _containers(source_documents), _containers(candidate['documents'])
    require(set(source) == set(target), 'PUBLICATION_CONTAINER_SCOPE_MISMATCH')
    mappings = {m.get('sourceImage'): m for m in image_mappings}
    require(len(mappings) == len(image_mappings) and set(mappings) == set(source.values()),
            'PUBLICATION_MAPPING_SCOPE_MISMATCH')
    artifacts = export.get('artifacts')
    require(isinstance(artifacts, list) and 0 < len(artifacts) <= 100, 'PUBLICATION_EXPORT_ARTIFACTS_INVALID')
    images = [a for a in artifacts if a.get('kind') == 'IMAGE']
    require(len({a.get('artifactId') for a in images}) == len(images)
            and all(isinstance(a.get('artifactId'), str) and a['artifactId'] for a in images),
            'PUBLICATION_ARTIFACT_ID_INVALID')
    # The export format intentionally omits validation.digest. Its creation
    # already checks source/validation digest equality; the immutable export
    # digest binds that verified source digest here. Recheck bytes before push.
    normalized = []
    for a in images:
        v = a.get('validation') or {}
        require(a.get('contentFormat') == 'OCI_ARCHIVE' and a.get('replayRequired') is True
                and a.get('objectRole') == 'COLLECTED_ARTIFACT'
                and v.get('digest', a['source']['digest']) == a['source']['digest'],
                'PUBLICATION_IMAGE_EXPORT_INVALID')
        normalized.append({**a, 'validation': {**v, 'digest': a['source']['digest']}})
    verify_collected_images(source_documents, normalized, image_mappings)
    requests = {}
    for identity, reference in sorted(source.items()):
        mapping = mappings[reference]
        destination = _render_image(reference, mapping)
        require(target[identity] == destination, 'PUBLICATION_RENDERED_IMAGE_MISMATCH')
        parts = image_parts(destination)
        repository = parts['registry'] + '/' + parts['repository']
        require(repository in allowed_repositories, 'PUBLICATION_DESTINATION_NOT_AUTHORIZED')
        key, typ, name = identity[:4], identity[4], identity[5]
        matches = [a for a in normalized if a['source']['reference'] == reference
                   and any(tuple(w.get(k) for k in ('apiVersion','kind','namespace','name')) == key
                           and w.get('containerType') == typ and w.get('containerName') == name
                           for w in a.get('workloads', []))]
        require(len(matches) == 1, 'PUBLICATION_ARTIFACT_AMBIGUOUS')
        artifact = matches[0]
        request = {'artifactId': artifact['artifactId'], 'archive': _pin(artifact['storage']),
                   'targetImage': destination, 'digest': mapping['sourceDigest']}
        previous = requests.get(destination)
        require(previous is None or previous == request, 'PUBLICATION_DESTINATION_ARTIFACT_CONFLICT')
        requests[destination] = request
    plan = {'schemaVersion': 1, 'bindingDigest': digest(binding.model_dump(mode='json')),
            'requests': [requests[k] for k in sorted(requests)]}
    return {**plan, 'publicationPlanDigest': digest(plan), 'targetReady': False,
            'status': 'PUBLICATION_AUTHORIZATION_REQUIRED' if requests else 'NO_IMAGES_REQUIRED'}


def verify_archive_file(path, request, check=lambda: None):
    """Verify an already downloaded, private worker file, before any push.

    The separate worker must enforce the approved object version, storage
    access, lease, private filesystem and cleanup. No download occurs here.
    """
    path = Path(path)
    pin = request['archive']
    require(path.is_file() and not path.is_symlink() and path.stat().st_size == pin['sizeBytes']
            and 0 < pin['sizeBytes'] <= MAX_ARCHIVE, 'PUBLICATION_ARCHIVE_SIZE_MISMATCH')
    h = sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            check()
            h.update(chunk)
    require(h.hexdigest() == pin['sha256'], 'PUBLICATION_ARCHIVE_CHECKSUM_MISMATCH')
    return validate_archive(path, request['digest'], check=check)


def assess_publication(plan, binding, observations, *, now):
    """Assess fresh authenticated digest GET evidence, not a push receipt.

    Observations are trusted server transport records with raw manifest bytes.
    Registry availability is not evidence of workload pull authorization,
    complete blob availability, architecture compatibility or readiness.
    """
    require(isinstance(now, datetime) and now.utcoffset() is not None, 'PUBLICATION_TIME_INVALID')
    core = {k: plan[k] for k in ('schemaVersion','bindingDigest','requests')}
    require(plan['schemaVersion'] == 1 and digest(core) == plan.get('publicationPlanDigest')
            and plan['bindingDigest'] == digest(binding.model_dump(mode='json')), 'PUBLICATION_PLAN_BINDING_MISMATCH')
    expected = {r['targetImage']: r for r in plan['requests']}
    require(len(expected) == len(plan['requests']), 'PUBLICATION_PLAN_SCOPE_INVALID')
    observations = list(observations)
    require(len(observations) <= 2*len(expected) and all(o.get('targetImage') in expected for o in observations),
            'PUBLICATION_OBSERVATION_SCOPE_INVALID')
    findings = []
    for image, request in sorted(expected.items()):
        rows = [o for o in observations if o['targetImage'] == image]
        status = 'PENDING_EVIDENCE'
        if len(rows) == 1:
            o = rows[0]
            try:
                stamp = datetime.fromisoformat(o['observedAt'].replace('Z','+00:00'))
                fresh = stamp.utcoffset() is not None and now-timedelta(minutes=5) <= stamp <= now
            except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
                fresh = False
            raw = o.get('manifestBytes')
            if (fresh and o.get('bindingDigest') == plan['bindingDigest']
                    and o.get('publicationPlanDigest') == plan['publicationPlanDigest']
                    and o.get('authenticated') is True and o.get('httpStatus') == 200
                    and isinstance(raw, bytes) and 0 < len(raw) <= 8*1024*1024):
                actual = 'sha256:' + sha256(raw).hexdigest()
                status = ('DIGEST_OBSERVED' if actual == request['digest'] == o.get('registryDigest')
                          else 'DIGEST_MISMATCH')
        findings.append({'targetImage': image, 'status': status})
    return {'findings': findings, 'allManifestDigestsObserved': all(f['status']=='DIGEST_OBSERVED' for f in findings),
            'targetReady': False, 'workloadPullAuthorization': 'NOT_VERIFIED'}
