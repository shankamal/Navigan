from unittest.mock import Mock

import pytest

from navigan.modules.migration_management import validation_plans as vp
from navigan.modules.migration_management.validation_registrations import read_registration, registration_digest
from navigan.shared.errors import ApiError


def migration(target):
    return {'customer_id': 'CUS-test', 'target_platform': 'EKS', 'target_configuration': {'clusterId': target}}


def registration(target, **changes):
    return dict({
        'target_cluster_id': target, 'customer_id': 'CUS-test', 'environment_id': 'ENV-test',
        'environment_approved_version': 1, 'adapter': 'EKS', 'revision': 1,
        'executor_identity_digest': 'a' * 64, 'allowed_namespaces': ['retailflow'],
        'status': 'ENABLED', 'evidence_current': True,
    }, **changes)


def registry_flags(monkeypatch):
    monkeypatch.setenv('MIGRATION_RUNTIME_VALIDATION_ENABLED', 'true')
    monkeypatch.setenv('MIGRATION_EKS_ADMISSION_ENABLED', 'true')
    monkeypatch.setenv('MIGRATION_TARGET_VALIDATOR_REGISTRY_ENABLED', 'true')
    monkeypatch.setenv('MIGRATION_EKS_ADMISSION_TARGET_ID', 'CLU-legacy')


@pytest.mark.parametrize('record, reason', [
    (None, 'VALIDATION_EXECUTOR_NOT_REGISTERED'),
    (registration('CLU-test', status='DISABLED'), 'VALIDATION_EXECUTOR_NOT_ENABLED'),
    (registration('CLU-test', evidence_current=False), 'VALIDATION_EXECUTOR_EVIDENCE_STALE'),
    (registration('CLU-test', allowed_namespaces=['kube-system']), 'VALIDATION_EXECUTOR_NAMESPACE_SCOPE_INVALID'),
    (registration('CLU-test', allowed_namespaces=['retailflow', 'retailflow']), 'VALIDATION_EXECUTOR_NAMESPACE_SCOPE_INVALID'),
])
def test_registry_denies_unready_targets(record, reason):
    db = Mock()
    db.execute.return_value.fetchone.return_value = record
    assert read_registration(db, migration('CLU-test')) == (None, reason)


def test_two_targets_bind_independently_without_the_legacy_target_flag(monkeypatch):
    registry_flags(monkeypatch)
    first, second = registration('CLU-first'), registration('CLU-second')
    for target in (first, second):
        context = {
            'targetClusterId': target['target_cluster_id'], 'customerId': target['customer_id'],
            'targetPlatform': target['adapter'], 'executorRegistrationDigest': registration_digest(target),
        }
        assert vp.admission_target(context, target)
        assert not vp.admission_target(context, {**target, 'revision': 2})
        assert not vp.admission_target(context, {**target, 'customer_id': 'CUS-other'})
    assert not vp.admission_target(context, first)


def test_disabled_registry_does_not_query_new_table(monkeypatch):
    registry_flags(monkeypatch)
    monkeypatch.delenv('MIGRATION_TARGET_VALIDATOR_REGISTRY_ENABLED')
    service = Mock()
    assert vp.current_executor_registration(service, migration('CLU-legacy')) == (None, None)
    service.repo.db.execute.assert_not_called()
    legacy = {'targetPlatform': 'EKS', 'targetClusterId': 'CLU-legacy'}
    assert vp.admission_target(legacy)
    assert not vp.admission_target({**legacy, 'executorRegistrationDigest': 'a' * 64})


@pytest.mark.parametrize('state, code', [
    ('absent', 'VALIDATION_EXECUTOR_NOT_REGISTERED'),
    ('rotated', 'VALIDATION_EXECUTOR_REGISTRATION_CHANGED'),
    ('ready', 'VALIDATION_EXECUTOR_UNAVAILABLE'),
])
def test_registry_dispatch_cannot_queue_before_worker_isolation(monkeypatch, state, code):
    registry_flags(monkeypatch)
    target = registration('CLU-test')
    row = {
        'version': 3, 'status': 'APPROVED', 'plan_digest': 'a' * 64,
        'context': {'targetPlatform': 'EKS', 'targetClusterId': 'CLU-test', 'customerId': 'CUS-test',
                    'targetMappingSelection': {}, 'executorRegistrationDigest': registration_digest(target)},
    }
    service = Mock()
    service.repo.db.execute.return_value.fetchone.return_value = (
        None if state == 'absent' else {**target, 'revision': 2} if state == 'rotated' else target
    )
    monkeypatch.setattr(vp, 'authorize', lambda *args, **kwargs: migration('CLU-test'))
    monkeypatch.setattr(vp, 'get_row', lambda *args, **kwargs: row)
    with pytest.raises(ApiError) as exc:
        vp.change(service, 'MIG-test', 'VAL-test', 'execute', {'version': 3, 'planDigest': 'a' * 64})
    assert exc.value.code == code
    assert service.repo.db.execute.call_count == 1
    assert 'FROM migration_management.target_validator_registrations' in service.repo.db.execute.call_args.args[0]
    assert 'admissionAction' not in vp.public({
        **row, 'plan_id': 'VAL-test', 'migration_id': 'MIG-test', 'context_digest': 'b' * 64,
        'approved_plan_digest': 'a' * 64, 'created_by': 'maker', 'submitted_by': 'maker',
        'approved_by': 'reviewer',
    }, service.access, target)


@pytest.mark.parametrize('action, queue_ready', [('submit', None), ('execute', True), ('execute', False)])
def test_ready_registration_uses_scoped_dispatch_lock(monkeypatch, action, queue_ready):
    from test_migration_validation_foundation import MIG, VAL, prepared

    registry_flags(monkeypatch)
    target = registration('CLU-test', binding_digest='c' * 64)
    row = prepared()
    original = vp.ValidationPlan.model_validate_json(vp.json_text(row['prepared_plan']))
    binding = original.binding.model_dump()
    context = {**binding, 'targetMappingSelection': {}}
    digest = registration_digest(target)
    plan = original.model_copy(update={'executorRegistrationDigest': digest})
    row.update(
        migration_id=MIG, version=1, context={**context, 'executorRegistrationDigest': digest},
        context_digest=vp.digest({**context, 'executorRegistrationDigest': digest}),
        prepared_plan=plan.model_dump(mode='json'), plan_digest=plan.plan_digest(),
    )
    service = Mock()
    service.principal.user_id = 'maker'
    service.access.user_id = 'maker'
    service.access.has.return_value = True
    expected_status = 'SUBMITTED'
    responses = [target]
    if action == 'execute':
        row.update(status='APPROVED', submitted_by='maker', approved_by='reviewer',
                   approved_plan_digest=row['plan_digest'])
        responses.append({'ready': queue_ready})
        expected_status = 'QUEUED'
    responses.append({**row, 'status': expected_status, 'version': 2, 'submitted_by': 'maker'})
    service.repo.db.execute.return_value.fetchone.side_effect = responses
    monkeypatch.setattr(vp, 'authorize', lambda *args, **kwargs: migration('CLU-test'))
    monkeypatch.setattr(vp, 'get_row', lambda *args, **kwargs: row)
    monkeypatch.setattr(vp, 'current_context', lambda *args: context)
    monkeypatch.setattr(vp, 'attach_source_preparation', lambda *args: {**context})
    monkeypatch.setattr(vp, 'audit', Mock())

    body = {'version': 1, 'planDigest': row['plan_digest']}
    if queue_ready is False:
        with pytest.raises(ApiError) as exc:
            vp.change(service, MIG, VAL, action, body)
        assert exc.value.code == 'VALIDATION_EXECUTOR_UNAVAILABLE'
        assert service.repo.db.execute.call_count == 2
        return

    result = vp.change(service, MIG, VAL, action, body)

    assert result['status'] == expected_status and 'admissionAction' not in result
    calls = service.repo.db.execute.call_args_list
    if action == 'execute':
        assert 'lock_registered_validation_dispatch' in calls[1].args[0]
        assert calls[1].args[1] == [VAL, digest]
        assert calls[2].args[1][0] == 'QUEUED'
        assert calls[3].args[1][1:] == [VAL, plan.plan_digest(), plan.validUntil]
    else:
        assert calls[1].args[1][0] == 'SUBMITTED'
