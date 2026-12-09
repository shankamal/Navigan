"""Deterministic target candidate rendering; no publication or cluster writes.

Inputs must be current server-owned reviewed mappings and verified source
manifests. A candidate is not an approved runtime task or execution package.
The first renderer intentionally retains source namespaces and rejects
unreviewed storage templates and source-bound object fields.
"""
from copy import deepcopy
import re

from .validation_preparation import DNS, digest, require, validate_admission_document
from .storage_evidence import ACCESS_MODES, storage_bytes, evaluate_mapping_requirements
from .validation_scope import data_strategy_conflict, resource_key, prerequisite_key
from .deployment_sources import image_parts
from .validation_stateful_storage import reviewed_claims

SHA = re.compile(r'sha256:[a-f0-9]{64}')
HOST = re.compile(r'[a-z0-9]+(?:[a-z0-9.-]*[a-z0-9])?')
REPO = re.compile(r'[a-z0-9]+(?:[._-]+[a-z0-9]+)*(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)*')
WORKLOADS = {'Deployment', 'StatefulSet', 'DaemonSet', 'Job', 'CronJob'}


def _index(entries, fields):
    result = {}
    for entry in entries:
        require(isinstance(entry, dict), 'TARGET_MAPPING_INVALID')
        key = tuple(entry.get(field) for field in fields)
        require(all(isinstance(v, str) and v for v in key) and key not in result,
                'TARGET_MAPPING_INVALID_OR_DUPLICATE')
        result[key] = entry
    return result


def _pod_spec(doc):
    spec = doc.get('spec')
    require(isinstance(spec, dict), 'WORKLOAD_SPEC_REQUIRED')
    if doc['kind'] == 'CronJob':
        spec = (spec.get('jobTemplate') or {}).get('spec')
    require(isinstance(spec, dict), 'WORKLOAD_SPEC_REQUIRED')
    pod = (spec.get('template') or {}).get('spec')
    require(isinstance(pod, dict), 'WORKLOAD_POD_SPEC_REQUIRED')
    return pod


def _render_image(source, mapping):
    require(isinstance(source, str) and 0 < len(source) <= 1024 and mapping is not None,
            'TARGET_IMAGE_MAPPING_REQUIRED')
    sha = mapping.get('sourceDigest')
    target = mapping.get('targetImage')
    require(mapping.get('status') == 'REVIEWED' and isinstance(sha, str) and SHA.fullmatch(sha)
            and isinstance(target, str) and len(target) <= 1024, 'TARGET_IMAGE_MAPPING_UNVERIFIED')
    src = image_parts(source)
    dst = image_parts(target)
    require(not src['digest'] or src['digest'] == sha, 'SOURCE_IMAGE_DIGEST_CONFLICT')
    # Require exact digest preservation; a changed OCI manifest needs a separate
    # trusted equivalence workflow, not a silent tag substitution.
    require(dst['digest'] == sha and dst['tag'] is None and HOST.fullmatch(dst['registry'])
            and dst['registry'] != 'localhost' and REPO.fullmatch(dst['repository'])
            and target == dst['registry']+'/'+dst['repository']+'@'+sha,
            'TARGET_IMAGE_DIGEST_OR_REFERENCE_INVALID')
    return target


def _image_containers(documents):
    for doc in documents:
        if doc['kind'] not in WORKLOADS:
            continue
        key = validate_admission_document(doc)
        pod = _pod_spec(doc)
        for field, container_type in (('containers', 'APPLICATION'), ('initContainers', 'INIT')):
            for container in pod.get(field, []):
                reference = container.get('image')
                name = container.get('name')
                require(isinstance(reference, str) and isinstance(name, str) and name,
                        'IMAGE_CONTAINER_IDENTITY_REQUIRED')
                yield key, container_type, container


def _linked_images(workspace_artifacts, key, container_type, name):
    return [artifact for artifact in workspace_artifacts if artifact.get('kind') == 'IMAGE'
            and any(tuple(w.get(f) for f in ('apiVersion', 'kind', 'namespace', 'name')) == key
                    and w.get('containerName') == name and w.get('containerType') == container_type
                    for w in artifact.get('workloads', []))]


def bind_collected_image_references(documents, workspace_artifacts):
    """Bind offline preview inputs to unique, export-verified container links."""
    documents = deepcopy(documents)
    for key, container_type, container in _image_containers(documents):
        matches = _linked_images(workspace_artifacts, key, container_type, container['name'])
        require(len(matches) == 1, 'COLLECTED_IMAGE_IDENTITY_AMBIGUOUS_OR_MISSING')
        artifact = matches[0]
        source = artifact.get('source') or {}
        reference, sha = source.get('reference'), source.get('digest')
        require(artifact.get('status') == 'COLLECTED' and isinstance(sha, str) and SHA.fullmatch(sha)
                and isinstance(reference, str) and 0 < len(reference) <= 1024,
                'COLLECTED_IMAGE_DIGEST_UNVERIFIED')
        declared_image = container['image']
        require(0 < len(declared_image) <= 1024, 'TARGET_IMAGE_MAPPING_REQUIRED')
        declared_digest = image_parts(declared_image)['digest']
        require(not declared_digest or declared_digest == sha, 'SOURCE_IMAGE_DIGEST_CONFLICT')
        container['image'] = reference
    return documents


def verify_collected_images(documents, workspace_artifacts, image_mappings):
    """Require exact source workload/container links in trusted collection evidence."""
    images = _index(image_mappings, ('sourceImage',))
    for key, container_type, container in _image_containers(documents):
        reference = container['image']
        matches = [a for a in _linked_images(workspace_artifacts, key, container_type, container['name'])
                   if (a.get('source') or {}).get('reference') == reference]
        require(len(matches) == 1, 'COLLECTED_IMAGE_IDENTITY_AMBIGUOUS_OR_MISSING')
        artifact = matches[0]
        validation = artifact.get('validation') or {}
        mapping = images.get((reference,)) or {}
        sha = artifact['source'].get('digest')
        require(artifact.get('status') == 'COLLECTED' and validation.get('format') == 'OCI_ARCHIVE'
                and validation.get('integrity') == 'VERIFIED' and validation.get('content') == 'COMPLETE'
                and isinstance(sha, str) and SHA.fullmatch(sha)
                and validation.get('digest') == sha == mapping.get('sourceDigest'),
                'COLLECTED_IMAGE_DIGEST_UNVERIFIED')


def _render_pvc(doc, mapping):
    require(mapping is not None and mapping.get('status') == 'REVIEWED', 'REVIEWED_STORAGE_MAPPING_REQUIRED')
    spec = doc.get('spec')
    require(isinstance(spec, dict), 'PVC_SPEC_REQUIRED')
    require(not any(k in spec for k in ('volumeName', 'dataSource', 'dataSourceRef', 'selector')),
            'SOURCE_BOUND_PVC_REQUIRES_REVIEW')
    cls = mapping.get('targetStorageClass')
    requested = ((spec.get('resources') or {}).get('requests') or {}).get('storage')
    modes = spec.get('accessModes')
    require(isinstance(cls, str) and len(cls) <= 253 and DNS.fullmatch(cls)
            and storage_bytes(requested) is not None and isinstance(modes, list) and modes
            and all(isinstance(m, str) and m in ACCESS_MODES for m in modes), 'STORAGE_MAPPING_REQUIREMENTS_INVALID')
    require(evaluate_mapping_requirements(requested, modes, mapping) is None, 'STORAGE_MAPPING_REQUIREMENTS_CONFLICT')
    spec['storageClassName'] = cls
    if mapping.get('targetCapacity'):
        spec['resources']['requests']['storage'] = mapping['targetCapacity']
    if mapping.get('targetAccessMode'):
        spec['accessModes'] = [mapping['targetAccessMode']]


def render_target_candidate(documents, planned, *, namespace_mappings, storage_mappings,
                            image_mappings, data_strategy, claim_bindings=(), source_resources=()):
    """Render a complete ordinary-manifest set or fail without partial output.

    Namespace/Secret preparation is separate and always remains outstanding.
    Review status is not publication or authorization evidence. Caller must bind
    mapping inputs to the current migration and verify registry publication.
    """
    require(data_strategy in {'NO_PERSISTENT_DATA', 'DATA_MIGRATION_HANDLED_SEPARATELY'}
            and not data_strategy_conflict(planned, data_strategy), 'PERSISTENT_DATA_STRATEGY_CONFLICT')
    require(all(r.get('treatment') in {'MIGRATE', 'RECREATE', 'RETIRE'} for r in planned), 'UNRESOLVED_TREATMENT')
    all_keys = [resource_key(r) for r in planned]
    require(len(set(all_keys)) == len(all_keys), 'PLANNED_SCOPE_INVALID')
    selected = {resource_key(r) for r in planned if r['treatment'] != 'RETIRE'}
    groups, represented = reviewed_claims(documents, planned, claim_bindings, source_resources)
    expected = {key for key in selected if not prerequisite_key(key)} - represented
    require(expected, 'PLANNED_SCOPE_INVALID')
    ns_map = _index(namespace_mappings, ('sourceNamespace',))
    storage = _index(storage_mappings, ('namespace', 'sourceClaim'))
    images = _index(image_mappings, ('sourceImage',))
    require(set(ns_map) == {(key[2],) for key in expected}, 'TARGET_NAMESPACE_MAPPING_SCOPE_MISMATCH')
    for (ns,), mapping in ns_map.items():
        require(mapping.get('status') == 'REVIEWED' and mapping.get('targetNamespace') == ns,
                'CROSS_NAMESPACE_OR_UNREVIEWED_MAPPING_UNSUPPORTED')
    seen = set()
    rendered = []
    used_storage, used_images = set(), set()
    for source in documents:
        key = validate_admission_document(source)
        require(key in expected and key not in seen, 'MANIFEST_SCOPE_MISMATCH')
        seen.add(key)
        doc = deepcopy(source)
        api, kind, ns, name = key
        if kind == 'PersistentVolumeClaim':
            mapping_key = (ns, name)
            _render_pvc(doc, storage.get(mapping_key))
            used_storage.add(mapping_key)
        elif kind in WORKLOADS:
            if kind == 'StatefulSet':
                templates = (doc.get('spec') or {}).get('volumeClaimTemplates') or []
                for template in templates:
                    require(data_strategy == 'DATA_MIGRATION_HANDLED_SEPARATELY', 'PERSISTENT_DATA_STRATEGY_CONFLICT')
                    meta = template['metadata']
                    require(set(meta) <= {'name','labels','annotations'} and 'status' not in template
                            and template.get('apiVersion','v1') == 'v1'
                            and template.get('kind','PersistentVolumeClaim') == 'PersistentVolumeClaim',
                            'STATEFULSET_TEMPLATE_FIELDS_REQUIRE_REVIEW')
                    group = groups[(key,meta['name'])]
                    candidates = []
                    for binding, evidence, _ in group:
                        mapping_key = (ns,binding['sourceClaim'])
                        mapping = storage.get(mapping_key)
                        claim = deepcopy(template)
                        _render_pvc(claim,mapping)
                        spec = claim['spec']
                        require(evaluate_mapping_requirements(evidence['requestedStorage'],evidence['accessModes'],
                                                              {'targetCapacity':spec['resources']['requests']['storage'],
                                                               'targetAccessMode':mapping.get('targetAccessMode')}) is None
                                and set(spec['accessModes']) == set(evidence['accessModes'])
                                and (spec.get('volumeMode') or 'Filesystem') == (evidence.get('volumeMode') or 'Filesystem'),
                                'STATEFULSET_CLAIM_REQUIREMENTS_CONFLICT')
                        candidates.append(spec)
                        used_storage.add(mapping_key)
                    require(all(c == candidates[0] for c in candidates), 'STATEFULSET_TEMPLATE_MAPPING_CONFLICT')
                    template['spec'] = candidates[0]
            pod = _pod_spec(doc)
            require(not pod.get('ephemeralContainers'), 'EPHEMERAL_CONTAINER_REQUIRES_REVIEW')
            require(not pod.get('nodeName'), 'SOURCE_NODE_BINDING_REQUIRES_REVIEW')
            for field in ('containers', 'initContainers'):
                containers = pod.get(field, [])
                require(isinstance(containers, list) and (field != 'containers' or containers), 'WORKLOAD_CONTAINERS_INVALID')
                for container in containers:
                    require(isinstance(container, dict), 'WORKLOAD_CONTAINERS_INVALID')
                    image = container.get('image')
                    require(isinstance(image, str), 'TARGET_IMAGE_MAPPING_REQUIRED')
                    mapping_key = (image,)
                    container['image'] = _render_image(image, images.get(mapping_key))
                    used_images.add(mapping_key)
            volumes = pod.get('volumes', [])
            require(isinstance(volumes, list) and all(isinstance(v, dict) for v in volumes), 'WORKLOAD_VOLUMES_INVALID')
            for volume in volumes:
                types = set(volume) - {'name'}
                require(len(types) == 1 and types <= {'configMap', 'secret', 'projected', 'downwardAPI', 'emptyDir', 'persistentVolumeClaim'},
                        'SOURCE_VOLUME_TYPE_REQUIRES_REVIEW')
                if data_strategy == 'NO_PERSISTENT_DATA':
                    require('persistentVolumeClaim' not in types, 'PERSISTENT_DATA_STRATEGY_CONFLICT')
        elif kind == 'Service':
            spec = doc.get('spec') or {}
            require(not any(k in spec for k in ('clusterIPs', 'healthCheckNodePort', 'externalIPs'))
                    and spec.get('clusterIP') in (None, '', 'None')
                    and not any('nodePort' in p for p in spec.get('ports', [])), 'SOURCE_BOUND_SERVICE_REQUIRES_REVIEW')
        rendered.append(doc)
    require(seen == expected, 'MANIFEST_SCOPE_INCOMPLETE')
    require(used_storage == set(storage) and used_images == set(images), 'UNUSED_TARGET_MAPPING')
    rendered.sort(key=validate_admission_document)
    return {'documents': rendered, 'manifestDigest': digest(rendered),
            'mappingDigest': digest({'namespaces': [ns_map[k] for k in sorted(ns_map)],
                                     'storage': [storage[k] for k in sorted(storage)],
                                     'images': [images[k] for k in sorted(images)],
                                     'dataStrategy': data_strategy, 'claimBindings': sorted(claim_bindings,key=lambda b:(b['namespace'],b['sourceClaim']))}),
            'controllerManagedClaims': [dict(zip(('apiVersion','kind','namespace','name'),k)) for k in sorted(represented)],
            'preparationStatus': 'TARGET_CANDIDATE_RENDERED', 'targetReady': False,
            'blockers': ['TARGET_PREREQUISITE_AND_RESOURCE_OWNERSHIP_REVIEW_REQUIRED',
                         'TARGET_REGISTRY_PUBLICATION_VERIFICATION_REQUIRED',
                         'AUTHORIZED_TARGET_EXECUTOR_REQUIRED']}
