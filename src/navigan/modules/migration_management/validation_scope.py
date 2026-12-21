"""Resolve selected source identities using reviewed, version-pinned artifact associations.
No target rendering, resource creation, secret retrieval, or scope expansion.
"""
from collections import Counter
from copy import deepcopy

from .validation_preparation import NAMESPACED, DNS, identity, digest, require, validate_admission_document, PreparationError
from .dependency_artifact_planning import DEPENDENCIES

FIELDS = ('apiVersion', 'kind', 'namespace', 'name')
PROVENANCE = ('repository', 'commit', 'filePath')
PREREQUISITES = {
    ('v1', 'Namespace'): 'TARGET_NAMESPACE_PREPARATION_REQUIRED',
    ('v1', 'Secret'): 'TARGET_SECRET_CONFIGURATION_REQUIRED',
}


def data_strategy_conflict(resources, strategy):
    # A selected claim is sufficient to disprove NO_PERSISTENT_DATA.
    # Its absence is not proof that a workload is stateless.
    return strategy == 'NO_PERSISTENT_DATA' and any(
        r.get('kind') == 'PersistentVolumeClaim'
        and r.get('treatment') in {'MIGRATE', 'RECREATE'}
        for r in resources
    )


def prerequisite_key(key):
    api, kind, namespace, name = key
    if (api, kind) not in PREREQUISITES:
        return False
    require(len(name) <= 253 and DNS.fullmatch(name), 'RESOURCE_IDENTITY_INVALID')
    if kind == 'Namespace':
        require(namespace is None and len(name) <= 63 and '.' not in name
                and name not in {'kube-system', 'kube-public', 'kube-node-lease'}, 'RESOURCE_IDENTITY_INVALID')
    else:
        require(isinstance(namespace, str) and len(namespace) <= 63 and DNS.fullmatch(namespace)
                and '.' not in namespace and namespace not in {'kube-system', 'kube-public', 'kube-node-lease'},
                'RESOURCE_IDENTITY_INVALID')
    return True



def resource_key(value):
    key = tuple(value.get(f) for f in FIELDS)
    require(all(isinstance(key[i], str) and bool(key[i]) for i in (0, 1, 3))
            and (key[2] is None or isinstance(key[2], str) and bool(key[2])), 'RESOURCE_IDENTITY_INVALID')
    return key


def reviewed_job_keys(planned, exclusions):
    """Only explicit, in-scope batch Jobs with a retained CronJob can leave replay."""
    workloads = {resource_key(r) for r in planned
                 if r.get('treatment') == 'MIGRATE' and not r.get('dependency')}
    keys = set()
    for entry in exclusions:
        job, parent = resource_key(entry['job']), resource_key(entry['parent'])
        require(job in workloads and job[:2] == ('batch/v1', 'Job') and job not in keys
                and parent in workloads and parent[:2] == ('batch/v1', 'CronJob')
                and job[2] and job[2] == parent[2], 'HISTORICAL_JOB_REVIEW_INVALID')
        keys.add(job)
    return keys


def replay_mapping_digest(mapping_digest, exclusions):
    # Seal the exact decisions into the approved plan. Legacy plans keep their original digest.
    return digest({'mappingDigest': mapping_digest, 'historicalJobExclusions': exclusions})


def resolve_scope(planned, artifact_documents, *, confirmations=(), excluded_jobs=()):
    """Inputs must be loaded from the current server-owned scope/index/config.

    A namespace omission is resolved only with a unique exact API/kind/name
    candidate, a single linked namespace and a saved matching repository/commit/
    path confirmation. A linked workload itself must have its own confirmation;
    linked dependencies may use a confirmed deployment namespace, but this
    establishes source identity only, not deployed content or target readiness.
    """
    require(all(r.get('treatment') in {'MIGRATE','RECREATE','RETIRE'} for r in planned), 'UNRESOLVED_TREATMENT')
    all_keys = [resource_key(r) for r in planned]
    selected = [resource_key(r) for r in planned if r.get('treatment') in {'MIGRATE', 'RECREATE'}]
    require(selected and len(set(all_keys)) == len(all_keys), 'PLANNED_SCOPE_INVALID')
    retired = set(all_keys) - set(selected)
    # Keep all_keys for namespace ambiguity checks. A contradictory Job manifest must block.
    keys = set(selected).difference(excluded_jobs)
    prerequisites = {k for k in keys if prerequisite_key(k)}
    workload_keys = {resource_key(r) for r in planned if r.get('treatment') == 'MIGRATE' and not r.get('dependency')
                     and r.get('kind') in {'Deployment','StatefulSet','DaemonSet','Job','CronJob','Pod','DeploymentConfig'}}
    workload_keys.difference_update(excluded_jobs)
    seen = Counter()
    usable = {}
    blockers = Counter()
    decisions = Counter()
    resource_blockers = {}
    for artifact, doc in artifact_documents:
        key = None
        try:
            require(isinstance(doc, dict) and isinstance(doc.get('metadata'), dict), 'DOCUMENT_IDENTITY_INVALID')
            raw = resource_key(dict(zip(FIELDS, identity(doc))))
            key = raw
            # Only an exact explicitly retired identity can be excluded. Never
            # infer a namespace for retired resources or drop unreviewed extras.
            if raw in retired:
                decisions['EXPLICITLY_RETIRED_DEFINITION'] += 1
                continue
            if key not in keys and raw[2] is None and ((raw[0], raw[1]) in NAMESPACED or raw[:2] == ('v1', 'Secret')):
                matches = [k for k in all_keys if k[:2] == raw[:2] and k[3] == raw[3] and k[2] is not None]
                if len(matches) > 1:
                    blockers['AMBIGUOUS_NAMESPACE'] += 1
                    for match in matches:
                        if match in keys:
                            resource_blockers.setdefault(match, set()).add('AMBIGUOUS_NAMESPACE')
                    continue
                if not matches:
                    blockers['DOCUMENT_OUTSIDE_EXACT_SCOPE'] += 1
                    continue
                key = matches[0]
                if key not in keys:
                    blockers['DOCUMENT_OUTSIDE_EXACT_SCOPE'] += 1
                    continue
                linked = {resource_key(w) for w in artifact.get('workloads', [])}
                if not linked or not linked.issubset(workload_keys) or {w[2] for w in linked} != {key[2]}:
                    blockers['NAMESPACE_LINKAGE_UNVERIFIED'] += 1
                    resource_blockers.setdefault(key, set()).add('NAMESPACE_LINKAGE_UNVERIFIED')
                    continue
                source = artifact.get('source') or {}
                require(all(isinstance(source.get(f),str) and source[f] for f in PROVENANCE), 'ARTIFACT_PROVENANCE_INVALID')
                matching_confirmations = [c for c in confirmations if all(c.get(f) == source[f] for f in PROVENANCE)]
                approved = {resource_key(c) for c in matching_confirmations} & linked
                dependency_mapping = (key not in workload_keys and key[0] == 'v1' and key[1] in DEPENDENCIES)
                direct = [c for c in matching_confirmations if dependency_mapping
                          and c.get('apiVersion') == key[0] and c.get('kind') == key[1] and c.get('name') == key[3]]
                dependency_confirmed = (len(direct) == 1 and resource_key(direct[0]) == key)
                # Never let a workload confirmation override a contradictory
                # explicit dependency namespace decision for the same file.
                if ((direct and not dependency_confirmed) or (not approved and not dependency_confirmed)
                        or (key in workload_keys and key not in approved)):
                    blockers['NAMESPACE_CONFIRMATION_REQUIRED'] += 1
                    resource_blockers.setdefault(key, set()).add('NAMESPACE_CONFIRMATION_REQUIRED')
                    continue
                decisions['CONFIRMED_SOURCE_NAMESPACE'] += 1
            elif key not in keys:
                blockers['DOCUMENT_OUTSIDE_EXACT_SCOPE'] += 1
                continue
            else:
                decisions['EXACT_SOURCE_IDENTITY'] += 1
            seen[key] += 1
            # Secret material and cluster-scoped namespace operations belong to
            # separate approved workflows, not the namespaced dry-run payload.
            if key in prerequisites:
                continue
            candidate = deepcopy(doc)
            candidate['metadata']['namespace'] = key[2]
            validate_admission_document(candidate)
            usable[key] = candidate
        except PreparationError as exc:
            blockers[str(exc)] += 1
            if key in keys:
                resource_blockers.setdefault(key, set()).add(str(exc))
    duplicates = {k for k in seen if seen[k] > 1}
    for key in duplicates:
        usable.pop(key, None)
    if duplicates:
        blockers['DUPLICATE_SELECTED_DEFINITION'] += len(duplicates)
    missing = keys - set(seen) - prerequisites
    if missing:
        blockers['SELECTED_DEFINITION_MISSING'] += len(missing)
    for key in duplicates:
        resource_blockers.setdefault(key, set()).add('DUPLICATE_SELECTED_DEFINITION')
    for key in missing:
        resource_blockers.setdefault(key, set()).add('SELECTED_DEFINITION_MISSING')
    for key in prerequisites:
        code = PREREQUISITES[key[:2]]
        blockers[code] += 1
        resource_blockers.setdefault(key, set()).add(code)
    findings = []
    for key in sorted(keys, key=str):
        codes = sorted(resource_blockers.get(key, set()))
        findings.append({**dict(zip(FIELDS, key)),
                         'sourceDefinitionObserved': key in seen,
                         'admissionShapeVerified': key in usable,
                         'preparationStatus': ('TARGET_PREREQUISITE_REQUIRED' if key in prerequisites else
                                               'SOURCE_DEFINITION_VERIFIED' if key in usable else 'PENDING_EVIDENCE'),
                         'blockers': codes})
    report = {'selectedResources':len(keys), 'resolvedIdentities':len(seen), 'admissionShapeVerified':len(usable),
              'missingByKind':dict(Counter(k[1] for k in sorted(missing,key=str))),
              'shapePendingByKind':dict(Counter(k[1] for k in seen if k not in usable and k not in prerequisites)),
              'targetPrerequisiteCount':len(prerequisites),
              'sourceDefinitionMissingCount':len(keys - set(seen)), 'resourceFindings':findings,
              'decisions':dict(decisions), 'blockers':dict(blockers), 'targetReady':False}
    return report, list(usable.values())
