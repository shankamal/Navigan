from copy import deepcopy
import json

import pytest

from navigan.modules.migration_management import validation_choices as choices
from navigan.modules.migration_management.artifact_workspace import canonical
from navigan.modules.migration_management.validation_scope import resource_key
from navigan.shared.errors import ApiError
from test_migration_validation_source_preparation_api import BUCKET, EXP, KMS, OWNER, WS, scenario


def test_saved_export_choices_reuse_current_source_and_reject_other_tenant(monkeypatch):
    service, migration, context, workspace, client, key, objects, export = scenario(monkeypatch)
    newer_id = 'EXP-' + '3' * 32
    newer_key = key.replace(EXP, newer_id)
    newer = dict(deepcopy(export), customerId='other-customer', exportId=newer_id,
                 createdAt='2026-12-09T14:45:00Z')
    objects[newer_key] = ('newer', canonical(newer))
    source = export['artifacts'][0]['source']['reference']
    repository = 'docker.io/library/nginx'
    monkeypatch.setenv('MIGRATION_TARGET_PREPARATION_ENABLED', 'true')
    monkeypatch.setattr(choices, 'authorize', lambda *args: migration)
    monkeypatch.setattr(choices, 'current_context', lambda *args: {**context, 'migrationVersion': context['migrationVersion'] + 1})
    monkeypatch.setattr(choices, 'read', lambda *args: workspace)
    monkeypatch.setattr(choices, 'storage_configuration', lambda: (BUCKET, KMS, OWNER))
    monkeypatch.setattr(choices, 's3_client', lambda **kwargs: client)
    monkeypatch.setattr(choices, 'target_registration', lambda *args: (None, {}))
    monkeypatch.setattr(choices, 'deployment_policy', lambda *args: (None, [repository]))
    service.repo.db.execute.return_value.fetchall.return_value = [
        {'export_id': newer_id}, {'export_id': EXP},
    ]
    service.repo.get_source_inventory.return_value = {
        'inventory': {
            'inventoryDigest': context['sourceInventoryDigest'],
            # Source discovery intentionally omits node names.
            'resources': [{'apiVersion': 'v1', 'kind': 'Node'}],
        },
    }

    result = choices.get_choices(service, migration['migration_id'], WS)
    assert result['selectedExportId'] == EXP
    assert [item['exportId'] for item in result['exports']] == [EXP]
    assert result['images'] == [{'sourceImage': source, 'suggestedRepository': repository}]
    assert key not in json.dumps(result)
    assert 'versionId' not in json.dumps(result)
    assert service.repo.db.execute.call_args.args[1] == [
        f"POST /api/v1/migrations/{migration['migration_id']}/artifact-workspaces/{WS}/exports",
        WS, migration['migration_id'], WS,
    ]
    with pytest.raises(ApiError) as exc:
        choices.get_choices(service, migration['migration_id'], WS, newer_id)
    assert exc.value.code == 'VALIDATION_EXPORT_UNAVAILABLE'


def test_claim_candidates_require_in_scope_workload_template_and_observed_claim():
    sts = dict(apiVersion='apps/v1', kind='StatefulSet', namespace='apps', name='postgres',
               volumeClaimTemplateNames=['data'])
    claim = dict(apiVersion='v1', kind='PersistentVolumeClaim', namespace='apps', name='data-postgres-0',
                 requestedStorage='8Gi', accessModes=['ReadWriteOnce'])
    unknown = dict(claim, name='cache-postgres-0')
    restored = dict(claim, name='data-postgres-1', dataSourceKind='VolumeSnapshot')
    resources = [sts, claim, unknown, restored]
    selected = {resource_key(row) for row in resources}
    assert choices.claim_candidates(resources, selected) == [
        dict(namespace='apps', statefulSet='postgres', template='data', sourceClaim='data-postgres-0',
             requestedStorage='8Gi', ordinal=0),
    ]
    assert choices.claim_candidates(resources, selected - {resource_key(sts)}) == []
    assert choices.claim_candidates([*resources, claim], selected) == []
