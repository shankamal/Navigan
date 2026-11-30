"""Review controller-generated claim bindings, not inferred ownership or data transfer.

Only offline candidates. Inputs are exact current server-owned source inventory,
reviewed binding records and draft storage mappings. No live cluster operation.
"""
from collections import defaultdict
from .validation_preparation import DNS, require, validate_admission_document
from .validation_scope import resource_key
from .storage_evidence import ACCESS_MODES, VOLUME_MODES, storage_bytes


def reviewed_claims(documents, planned, bindings, source_resources):
    """Return reviewed claim groups and identities represented by templates.

    A generated name is a consistency check, never independent ownership proof.
    Explicit bindings must be reviewed against current source inventory. All
    active ordinals must be covered; ambiguous or duplicate definitions fail.
    """
    require(isinstance(bindings, (list, tuple)) and len(bindings) <= 2000,
            'STATEFULSET_BINDING_INVALID')
    selected = {resource_key(r): r for r in planned if r.get('treatment') in {'MIGRATE','RECREATE'}}
    docs = {validate_admission_document(d): d for d in documents}
    groups = defaultdict(list)
    represented = set()
    if bindings:
        require(isinstance(source_resources, (list, tuple)), 'STATEFULSET_SOURCE_INVENTORY_REQUIRED')
        observed = defaultdict(list)
        for r in source_resources:
            if isinstance(r, dict):
                observed[tuple(r.get(f) for f in ('apiVersion','kind','namespace','name'))].append(r)
        for binding in bindings:
            require(isinstance(binding, dict) and set(binding) == {'namespace','statefulSet','template','sourceClaim','ordinal','status'}
                    and binding.get('status') == 'REVIEWED', 'STATEFULSET_BINDING_UNREVIEWED')
            ns, sts, template, claim = (binding[k] for k in ('namespace','statefulSet','template','sourceClaim'))
            ordinal = binding['ordinal']
            require(all(isinstance(v,str) and 0 < len(v) <= 253 and DNS.fullmatch(v)
                        for v in (ns,sts,template,claim)) and type(ordinal) is int and 0 <= ordinal <= 2147483647
                    and claim == f'{template}-{sts}-{ordinal}', 'STATEFULSET_BINDING_INVALID')
            owner = ('apps/v1','StatefulSet',ns,sts)
            key = ('v1','PersistentVolumeClaim',ns,claim)
            require(owner in selected and owner in docs and key in selected and key not in represented
                    and key not in docs, 'STATEFULSET_CLAIM_SCOPE_OR_DUPLICATE')
            require(len(observed[owner]) == len(observed[key]) == 1, 'STATEFULSET_SOURCE_INVENTORY_REQUIRED')
            owner_evidence, claim_evidence = observed[owner][0], observed[key][0]
            require(template in (owner_evidence.get('volumeClaimTemplateNames') or []),
                    'STATEFULSET_SOURCE_TEMPLATE_UNVERIFIED')
            require(storage_bytes(claim_evidence.get('requestedStorage')) is not None
                    and isinstance(claim_evidence.get('accessModes'),list) and claim_evidence['accessModes']
                    and all(isinstance(m,str) and m in ACCESS_MODES for m in claim_evidence['accessModes'])
                    and (claim_evidence.get('volumeMode') or 'Filesystem') in VOLUME_MODES
                    and not claim_evidence.get('dataSourceKind'), 'STATEFULSET_SOURCE_CLAIM_REQUIREMENTS_UNVERIFIED')
            groups[(owner,template)].append((binding,claim_evidence,owner_evidence))
            represented.add(key)
    used = set()
    for key, doc in docs.items():
        if key[1] != 'StatefulSet':
            continue
        spec = doc.get('spec') or {}
        templates = spec.get('volumeClaimTemplates') or []
        require(isinstance(templates,list), 'STATEFULSET_TEMPLATE_MAPPING_REQUIRED')
        if not templates:
            continue
        replicas = spec.get('replicas',1)
        ordinals = spec.get('ordinals') or {}
        require(isinstance(ordinals,dict) and set(ordinals) <= {'start'}, 'STATEFULSET_ORDINALS_UNSUPPORTED')
        start = ordinals.get('start',0)
        require(type(replicas) is int and 1 <= replicas <= 2000 and type(start) is int
                and 0 <= start <= 2147483647 and start+replicas-1 <= 2147483647,
                'STATEFULSET_ORDINALS_UNSUPPORTED')
        for template in templates:
            require(isinstance(template,dict) and isinstance(template.get('metadata'),dict), 'STATEFULSET_TEMPLATE_MAPPING_REQUIRED')
            name = template['metadata'].get('name')
            require(isinstance(name,str) and name and DNS.fullmatch(name), 'STATEFULSET_TEMPLATE_MAPPING_REQUIRED')
            group_key=(key,name)
            require(group_key not in used and group_key in groups, 'STATEFULSET_TEMPLATE_MAPPING_REQUIRED')
            group=groups[group_key]
            require({b['ordinal'] for b,_,_ in group} == set(range(start,start+replicas))
                    and len(group)==replicas, 'STATEFULSET_CLAIM_ORDINAL_COVERAGE_INCOMPLETE')
            require(all(o.get('replicas')==replicas for _,_,o in group), 'STATEFULSET_REPLICA_EVIDENCE_MISMATCH')
            used.add(group_key)
    require(used==set(groups), 'STATEFULSET_UNUSED_BINDING')
    # Independently referenced claims must not be omitted as controller-created.
    for key, doc in docs.items():
        if key[1] not in {'Deployment','StatefulSet','DaemonSet','Job','CronJob'}:
            continue
        spec=doc.get('spec') or {}
        if key[1]=='CronJob':
            spec=(spec.get('jobTemplate') or {}).get('spec') or {}
        pod=(spec.get('template') or {}).get('spec') or {}
        for volume in pod.get('volumes') or []:
            claim=(volume.get('persistentVolumeClaim') or {}).get('claimName')
            require(('v1','PersistentVolumeClaim',key[2],claim) not in represented,
                    'STATEFULSET_CLAIM_INDEPENDENT_REFERENCE')
    return groups, represented
