"""Read-only classification of exact target object observations.

Internal preparation helper, not an executor or an API. Observations and review
records must be resolved by an authenticated backend from the same target and
candidate; neither inventory omission nor a client assertion proves absence.
"""
from datetime import datetime, timedelta, timezone

from .validation_preparation import digest, require, validate_admission_document, NAMESPACED
from .validation_core import scope_path

FIELDS = ('apiVersion', 'kind', 'namespace', 'name')
SERVER_METADATA = {'uid', 'resourceVersion', 'generation', 'creationTimestamp', 'managedFields', 'selfLink'}


def _key(record):
    return tuple(record.get(k) for k in FIELDS)


def _time(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.astimezone(timezone.utc) if parsed.utcoffset() is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _projection(obj):
    # Preserve configuration fields, including labels, annotations and owner
    # references. Ignore server bookkeeping and observed status only.
    return {**{k: v for k, v in obj.items() if k not in {'metadata', 'status'}},
            'metadata': {k: v for k, v in obj['metadata'].items() if k not in SERVER_METADATA}}


def _differences(desired, actual):
    """Distinguish explicit disagreement from additional/defaulted fields.

    Do not claim semantic equivalence for unknown defaults, ordered lists,
    extra fields, or webhook mutations. No field values escape this function.
    """
    if isinstance(desired, dict) and isinstance(actual, dict):
        if not set(desired) <= set(actual):
            return 'DIFFERENT'
        nested = [_differences(v, actual[k]) for k, v in desired.items()]
        if 'DIFFERENT' in nested:
            return 'DIFFERENT'
        if set(actual) != set(desired) or 'ADDITIONAL' in nested:
            return 'ADDITIONAL'
        return 'EXACT'
    if type(desired) is not type(actual):
        return 'DIFFERENT'
    return 'EXACT' if digest(desired) == digest(actual) else 'DIFFERENT'


def assess_target_resources(candidate, binding, observations, reviews, *, now):
    """Assess ordinary rendered objects without writes or automatic reuse.

    binding is the existing ValidationBinding model, resolved server-side.
    observations are exact authenticated GET results with server-verified API
    and active namespace context; the caller must enforce that provenance.
    reviews are server-resolved approval records, not request payloads. An
    exact reviewed match remains a reuse *candidate*, never execution approval.
    """
    require(isinstance(now, datetime) and now.utcoffset() is not None, 'TARGET_EVIDENCE_TIME_INVALID')
    documents = candidate['documents']
    require(candidate.get('preparationStatus') == 'TARGET_CANDIDATE_RENDERED'
            and digest(documents) == candidate.get('manifestDigest') == binding.renderedManifestDigest
            and candidate.get('mappingDigest') == binding.mappingDigest,
            'TARGET_CANDIDATE_BINDING_MISMATCH')
    keys = [validate_admission_document(doc) for doc in documents]
    require(keys and len(keys) == len(set(keys)), 'TARGET_CANDIDATE_SCOPE_INVALID')
    scope = set(keys)
    observations, reviews = tuple(observations), tuple(reviews)
    require(len(observations) <= 2 * len(keys) and len(reviews) <= 2 * len(keys),
            'TARGET_RESOURCE_EVIDENCE_LIMIT')
    require(all(_key(r) in scope for r in observations) and all(_key(r) in scope for r in reviews),
            'TARGET_RESOURCE_EVIDENCE_OUTSIDE_SCOPE')
    context_digest = digest(binding.model_dump(mode='json'))
    findings = []
    for key, doc in sorted(zip(keys, documents)):
        api, kind, ns, name = key
        row = dict(zip(FIELDS, key))
        row.update(action='PENDING_EVIDENCE', reason='EXACT_TARGET_GET_REQUIRED')
        matches = [r for r in observations if _key(r) == key]
        approvals = [r for r in reviews if _key(r) == key]
        path = scope_path(api, ns, NAMESPACED[(api, kind)]) + '/' + name
        if len(matches) != 1 or len(approvals) > 1:
            if len(matches) > 1 or len(approvals) > 1:
                row['reason'] = 'AMBIGUOUS_TARGET_RESOURCE_EVIDENCE'
            findings.append(row)
            continue
        observed = matches[0]
        stamp = _time(observed.get('observedAt'))
        if (observed.get('bindingDigest') != context_digest or observed.get('requestPath') != path
                or observed.get('apiServed') is not True or observed.get('namespaceActive') is not True
                or stamp is None or not now - timedelta(minutes=5) <= stamp <= now):
            row['reason'] = 'STALE_OR_UNVERIFIED_TARGET_CONTEXT'
            findings.append(row)
            continue
        resource = observed.get('resource')
        if observed.get('httpStatus') == 404 and isinstance(resource, dict):
            details = resource.get('details') or {}
            group = '' if api == 'v1' else api.split('/')[0]
            if (resource.get('kind') == 'Status' and resource.get('apiVersion') == 'v1'
                    and resource.get('status') == 'Failure' and resource.get('code') == 404
                    and resource.get('reason') == 'NotFound' and isinstance(details, dict)
                    and details.get('name') == name and details.get('kind') == NAMESPACED[(api, kind)]
                    and details.get('group', '') == group):
                if approvals:
                    row.update(action='REVIEW_REQUIRED', reason='PREVIOUS_REUSE_REVIEW_NO_LONGER_MATCHES')
                else:
                    row.update(action='CREATE_CANDIDATE', reason='EXACT_OBJECT_ABSENCE_OBSERVED')
            else:
                row['reason'] = 'OBJECT_ABSENCE_NOT_ESTABLISHED'
        elif observed.get('httpStatus') == 200 and isinstance(resource, dict):
            meta = resource.get('metadata')
            if (not isinstance(meta, dict) or (resource.get('apiVersion'), resource.get('kind'),
                    meta.get('namespace'), meta.get('name')) != key
                    or not all(isinstance(meta.get(k), str) and meta[k] for k in ('uid', 'resourceVersion'))):
                row['reason'] = 'TARGET_OBJECT_IDENTITY_UNVERIFIED'
            elif meta.get('deletionTimestamp') or meta.get('ownerReferences'):
                row.update(action='REVIEW_REQUIRED', reason='TARGET_LIFECYCLE_OR_CONTROLLER_OWNERSHIP_REVIEW')
            else:
                actual = _projection(resource)
                comparison = _differences(_projection(doc), actual)
                if comparison == 'DIFFERENT':
                    row.update(action='CONFLICT', reason='TARGET_CONFIGURATION_DIFFERS')
                elif comparison == 'ADDITIONAL':
                    row.update(action='REVIEW_REQUIRED', reason='TARGET_DEFAULTS_OR_ADDITIONAL_CONFIGURATION_REVIEW')
                else:
                    approval = approvals[0] if approvals else {}
                    if (approval.get('bindingDigest') == context_digest
                            and approval.get('decision') == 'REUSE_REVIEWED'
                            and approval.get('uid') == meta['uid']
                            and approval.get('resourceVersion') == meta['resourceVersion']
                            and approval.get('observedConfigurationDigest') == digest(actual)
                            and approval.get('desiredManifestDigest') == digest(doc)):
                        row.update(action='REUSE_CANDIDATE', reason='EXACT_CONFIGURATION_AND_REVIEW_MATCH')
                    else:
                        row.update(action='REVIEW_REQUIRED', reason='TARGET_OWNERSHIP_REVIEW_REQUIRED')
        else:
            row['reason'] = 'TARGET_GET_NOT_CONCLUSIVE'
        findings.append(row)
    counts = {}
    for row in findings:
        counts[row['action']] = counts.get(row['action'], 0) + 1
    return {'findings': findings, 'counts': counts, 'bindingDigest': context_digest,
            'manifestDigest': candidate['manifestDigest'], 'targetReady': False,
            'limitations': ['Exact GET classification only; admission, authorization, namespace and Secret prerequisites, controller-managed claims, registry and runtime checks remain separate.',
                            'No resource creation, adoption, update or execution authorization is granted.']}
