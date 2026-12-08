"""Conservative source dependency file enrollment for the existing workspace.

All inputs are server-generated discovery evidence. This neither authorizes a
new source nor establishes deployed revision, target readiness or secret values.
"""
from collections import defaultdict
import re

FIELDS = ('apiVersion', 'kind', 'namespace', 'name')
SOURCE_FIELDS = ('repository', 'commit', 'filePath', 'format')
DEPENDENCIES = {'ConfigMap', 'Service', 'ServiceAccount', 'PersistentVolumeClaim'}


def _source_key(candidate):
    key = tuple(candidate.get(k) for k in SOURCE_FIELDS)
    if not all(isinstance(v, str) and v for v in key):
        return None
    repository, commit, path, fmt = key
    if (not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository)
            or not re.fullmatch(r'[a-f0-9]{40}', commit) or fmt != 'MANIFESTS'
            or '\\' in path or any(ord(c) < 32 for c in path)
            or any(part in {'', '.', '..'} for part in path.split('/'))):
        return None
    return key


def _identity(resource):
    key = tuple(resource.get(k) for k in FIELDS)
    if not all(isinstance(v, str) and v for v in key):
        return None
    return key


def complete_dependency_file(docs, *, allow_namespace_review=False):
    """True only for a fully parsed, bounded plain dependency file.

    The caller has already excluded templates, tags, aliases and anchors.
    This does not certify that arbitrary ConfigMap values are nonsensitive.
    """
    if not 0 < len(docs) <= 100:
        return False
    identities = []
    for doc in docs:
        if doc is None:
            continue
        if not isinstance(doc, dict) or not isinstance(doc.get('metadata'), dict):
            return False
        raw = {**doc['metadata'], 'apiVersion': doc.get('apiVersion'), 'kind': doc.get('kind')}
        key = tuple(raw.get(k) for k in FIELDS)
        if not (_identity(raw) or (allow_namespace_review and key[2] is None
                and all(isinstance(key[i], str) and key[i] for i in (0,1,3)))) or key[0] != 'v1' or key[1] not in DEPENDENCIES:
            return False
        identities.append(key)
    return bool(identities) and len(identities) == len(set(identities))


def dependency_yaml_keys_safe(content):
    """Reject ambiguous mapping keys before marking a raw file reviewable.

    The repository analysis has already bounded file size and rejected aliases,
    anchors and explicit tags. Do not trust a last-key-wins parsed document.
    """
    import yaml
    try:
        pending = list(yaml.compose_all(content, Loader=yaml.SafeLoader))
        visited = 0
        while pending:
            node = pending.pop()
            visited += 1
            if visited > 30000:
                return False
            if isinstance(node, yaml.MappingNode):
                keys = set()
                for key, value in node.value:
                    if (not isinstance(key, yaml.ScalarNode) or key.tag != 'tag:yaml.org,2002:str'
                            or key.value in keys):
                        return False
                    keys.add(key.value)
                    pending.append(value)
            elif isinstance(node, yaml.SequenceNode):
                pending.extend(node.value)
        return True
    except (yaml.YAMLError, RecursionError):
        return False


def namespace_review_candidate(artifact, mapping):
    """Only exact pinned, completely inspected namespace-less v1 dependencies."""
    raw = artifact.get('resource') or {}
    return (mapping.get('apiVersion') == 'v1' and mapping.get('kind') in DEPENDENCIES
            and isinstance(mapping.get('namespace'), str)
            and re.fullmatch(r'[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?', mapping['namespace'])
            and mapping['namespace'] not in {'kube-system','kube-public','kube-node-lease'}
            and raw.get('namespace') is None
            and all(raw.get(f) == mapping.get(f) for f in ('apiVersion','kind','name'))
            and (artifact.get('dependencyFileNamespaceReviewable') is True
                 or re.fullmatch(r'[a-f0-9]{40}', artifact.get('dependencyDocumentBlob') or ''))
            and _source_key(artifact) is not None
            and all(artifact.get(f) == mapping.get(f) for f in SOURCE_FIELDS[:3]))


def validate_dependency_confirmations(configuration, previous_configuration, analysis, *, configuration_digest):
    """Validate only newly added dependency mappings against the saved source analysis.

    Existing stale confirmations can be retained when editing access settings, but
    cannot authorize enrollment without a matching current inventory and Git pin.
    Duplicate/conflicting choices must be removed before saving.
    """
    from navigan.shared.errors import ApiError
    confirmations = configuration.get('confirmations', [])
    previous = previous_configuration.get('confirmations', [])
    for mapping in confirmations:
        if mapping.get('kind') not in DEPENDENCIES:
            continue
        fields = ('apiVersion','kind','name','repository','commit','filePath')
        same_document = [c for c in confirmations if all(c.get(f) == mapping.get(f) for f in fields)]
        same_resource = [c for c in confirmations if all(c.get(f) == mapping.get(f) for f in FIELDS)]
        if len(same_document) != 1 or len(same_resource) != 1:
            raise ApiError(400,'DEPENDENCY_NAMESPACE_CONFIRMATION_INVALID',
                           'A dependency identity and pinned document must have one confirmation.')
        if mapping in previous:
            continue
        candidates = [a for r in analysis.get('repositories', []) if r.get('status') == 'ANALYZED'
                      for a in r.get('artifacts', []) if a.get('repository') == r.get('repository')
                      and a.get('commit') == r.get('commit') and namespace_review_candidate(a,mapping)]
        if (analysis.get('configurationDigest') != configuration_digest or not analysis.get('analyzedAt')
                or len(candidates) != 1):
            raise ApiError(400,'DEPENDENCY_NAMESPACE_CONFIRMATION_INVALID',
                           'Confirm an exact namespace-less dependency from current complete source analysis.')


def dependency_definitions(report, namespaces):
    """Enroll exact or explicitly reviewed dependency-only files, never infer namespaces."""
    if report.get('analysisCurrent') is not True:
        return []
    files = defaultdict(list)
    unverified_files = set()
    for repo in report.get('repositories', []):
        if repo.get('status') != 'ANALYZED':
            continue
        for artifact in repo.get('artifacts', []):
            key = _source_key(artifact)
            if key and key[:2] == (repo.get('repository'), repo.get('commit')):
                files[key].append(artifact)
                if not (artifact.get('dependencyFileComplete') is True or
                        artifact.get('dependencyFileNamespaceReviewable') is True):
                    unverified_files.add(key)
    confirmations = (report.get('configuration') or {}).get('confirmations', [])
    references = defaultdict(list)
    matches = defaultdict(set)
    uncertain = set()
    # Collect references across the entire source report before filtering the
    # workspace; a namespace-less document mapped to two namespaces is ambiguous.
    for row in report.get('workloads', []):
        workload = _identity(row.get('workload') or {})
        if not workload:
            continue
        for dep in row.get('dependencies', []):
            kind, name, namespace = (dep.get(k) for k in ('kind','name','namespace'))
            if (dep.get('status') != 'CAPTURED' or kind not in DEPENDENCIES
                    or namespace != workload[2] or not isinstance(name, str) or not name):
                continue
            resource = ('v1', kind, namespace, name)
            if workload not in references[resource]:
                references[resource].append(workload)
            for candidate in dep.get('sourceCandidates', []):
                source = _source_key(candidate)
                if not source or source in unverified_files:
                    uncertain.add(resource)
                    continue
                artifacts = files.get(source, [])
                if candidate.get('match') == 'RESOURCE_IDENTITY':
                    matching = [a for a in artifacts if _identity(a.get('resource') or {}) == resource]
                elif candidate.get('match') == 'NAMESPACE_UNSPECIFIED':
                    selected = [c for c in confirmations if all(c.get(f) == v for f,v in zip(FIELDS,resource))
                                and all(c.get(f) == v for f,v in zip(SOURCE_FIELDS[:3],source[:3]))]
                    matching = [a for a in artifacts if len(selected) == 1 and namespace_review_candidate(a,selected[0])]
                    # A single document may never be assigned to multiple namespaces.
                    competing = [c for c in confirmations if all(c.get(f) == v for f,v in zip(SOURCE_FIELDS[:3],source[:3]))
                                 and all(c.get(f) == resource[i] for f,i in (('apiVersion',0),('kind',1),('name',3)))
                                 and c.get('namespace') != namespace]
                    if competing:
                        matching = []
                else:
                    matching = []
                if len(matching) != 1:
                    uncertain.add(resource)
                    continue
                matches[resource].add(source)
    unique = {resource: next(iter(sources)) for resource, sources in matches.items()
              if len(sources) == 1 and resource not in uncertain}
    result = []
    for source in sorted(set(unique.values())):
        identities = []
        namespace_omitted = False
        for artifact in files[source]:
            raw = artifact.get('resource') or {}
            identity = _identity(raw)
            if identity is None:
                namespace_omitted = True
                reviewed = [r for r in unique if unique[r] == source and any(
                    all(c.get(f) == v for f,v in zip(FIELDS,r)) and namespace_review_candidate(artifact,c)
                    for c in confirmations)]
                if len(reviewed) != 1:
                    break
                identity = reviewed[0]
            identities.append(identity)
        if (len(identities) != len(files[source]) or len(identities) != len(set(identities))
                or any(unique.get(identity) != source or identity[2] not in namespaces for identity in identities)
                or (namespace_omitted and len({identity[2] for identity in identities}) != 1)):
            continue
        links = sorted({w for identity in identities for w in references[identity]})
        result.append((dict(zip(SOURCE_FIELDS, source)), [dict(zip(FIELDS, w)) for w in links]))
    return result


def document_identity(doc):
    metadata = doc.get('metadata') if isinstance(doc, dict) else None
    if not isinstance(metadata, dict):
        return None
    key = (doc.get('apiVersion'), doc.get('kind'), metadata.get('namespace'), metadata.get('name'))
    if not all(isinstance(key[i], str) and key[i] for i in (0, 1, 3)):
        return None
    if key[2] is not None and not (isinstance(key[2], str) and key[2]):
        return None
    return key


def selectable_dependency_documents(docs):
    """Find unambiguous supported document identities in a fully inspected file."""
    if not 0 < len(docs) <= 100:
        return set()
    keys = [document_identity(doc) for doc in docs if doc is not None]
    if None in keys or len(set(keys)) != len(keys):
        return set()
    return {key for key in keys if key[0] == 'v1' and key[1] in DEPENDENCIES}


def selected_document_key(source):
    selector = source.get('selectedDocument')
    if not isinstance(selector, dict) or set(selector) != set(FIELDS):
        return None
    key = document_identity({'apiVersion': selector['apiVersion'], 'kind': selector['kind'],
                             'metadata': selector})
    blob = source.get('gitBlob')
    if (key is None or key[0] != 'v1' or key[1] not in DEPENDENCIES
            or not isinstance(blob, str) or not re.fullmatch(r'[a-f0-9]{40}', blob)):
        return None
    return key


def selected_dependency_definitions(report, namespaces, planned_resources):
    """Enroll individually pinned dependencies referenced by selected workloads."""
    if report.get('analysisCurrent') is not True:
        return []
    selected = {tuple(row.get(k) for k in FIELDS) for row in planned_resources
                if row.get('treatment') in {'MIGRATE', 'RECREATE'}}
    files = defaultdict(list)
    for repo in report.get('repositories', []):
        if repo.get('status') != 'ANALYZED':
            continue
        for artifact in repo.get('artifacts', []):
            pin = _source_key(artifact)
            if pin and pin[:2] == (repo.get('repository'), repo.get('commit')):
                files[pin].append(artifact)

    confirmations = (report.get('configuration') or {}).get('confirmations', [])
    result = {}
    for row in report.get('workloads', []):
        workload = _identity(row.get('workload') or {})
        if not workload or workload not in selected or workload[2] not in namespaces:
            continue
        for dep in row.get('dependencies', []):
            key = ('v1', dep.get('kind'), dep.get('namespace'), dep.get('name'))
            candidates = dep.get('sourceCandidates', [])
            if (dep.get('status') != 'CAPTURED' or key not in selected or key[2] != workload[2]
                    or key[1] not in DEPENDENCIES or len(candidates) != 1):
                continue
            pin = _source_key(candidates[0])
            if pin is None:
                continue
            matching = [a for a in files.get(pin, [])
                        if all((a.get('resource') or {}).get(FIELDS[i]) == key[i] for i in (0, 1, 3))
                        and (a.get('resource') or {}).get('namespace') in {None, key[2]}]
            if len(matching) != 1 or not matching[0].get('dependencyDocumentBlob'):
                continue
            artifact = matching[0]
            raw_namespace = artifact['resource'].get('namespace')
            if raw_namespace is None:
                decisions = [c for c in confirmations if all(c.get(f) == v for f,v in zip(SOURCE_FIELDS[:3], pin[:3]))
                             and all(c.get(FIELDS[i]) == key[i] for i in (0, 1, 3))]
                if (len(decisions) != 1 or decisions[0].get('namespace') != key[2]
                        or not namespace_review_candidate(artifact, decisions[0])):
                    continue
            raw_key = (key[0], key[1], raw_namespace, key[3])
            source = {**dict(zip(SOURCE_FIELDS, pin)), 'gitBlob': artifact['dependencyDocumentBlob'],
                      'selectedDocument': dict(zip(FIELDS, raw_key))}
            if selected_document_key(source) is None:
                continue
            identity = (*pin, source['gitBlob'], raw_key)
            result.setdefault(identity, (source, set()))[1].add(workload)
    return [(source, [dict(zip(FIELDS, w)) for w in sorted(workloads)])
            for source, workloads in result.values()]
