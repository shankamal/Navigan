from unittest.mock import Mock
import pytest
from navigan.modules.migration_management import validation_plans as vp
from navigan.shared.errors import ApiError

@pytest.mark.parametrize('prep,runtime', [('true','false'),('true','true')])
@pytest.mark.parametrize('action', ['create','list','get','cancel','submit','approve','execute'])
def test_preparation_mode(monkeypatch, prep, runtime, action):
    monkeypatch.setenv('MIGRATION_TARGET_PREPARATION_ENABLED',prep)
    monkeypatch.setenv('MIGRATION_RUNTIME_VALIDATION_ENABLED',runtime)
    service=Mock()
    service.repo.get.return_value={'customer_id':'CUS-test','created_by':'maker'}
    if action in {'submit','approve','execute'}:
        with pytest.raises(ApiError) as exc:
            vp.authorize(service,'MIG-test',action)
        assert exc.value.status==404
        service.repo.get.assert_not_called()
    else:
        vp.authorize(service,'MIG-test',action,lock=True)
        service.access.require.assert_called_once_with(vp.PRIVILEGES[action])
        service.access.require_customer.assert_called_once_with('CUS-test','maker')
        service.repo.get.assert_called_once_with('MIG-test',lock=True)

@pytest.mark.parametrize('action', list(vp.PRIVILEGES))
def test_default_disabled(monkeypatch,action):
    monkeypatch.delenv('MIGRATION_TARGET_PREPARATION_ENABLED',raising=False)
    monkeypatch.delenv('MIGRATION_RUNTIME_VALIDATION_ENABLED',raising=False)
    service=Mock()
    with pytest.raises(ApiError) as exc:
        vp.authorize(service,'MIG-test',action)
    assert exc.value.status==404
    service.repo.get.assert_not_called()
