"""Authenticated plan readback integration; run in the complete repository."""
from unittest.mock import Mock
from datetime import datetime

from navigan.modules.migration_management import validation_plans as vp
from test_migration_staging_readiness import fixture, NOW


def test_completed_plan_exposes_only_redacted_staging_scope(monkeypatch):
    row, migration, inputs, run = fixture()
    row["version"] = 4
    monkeypatch.setenv("MIGRATION_RUNTIME_VALIDATION_ENABLED", "true")
    monkeypatch.setattr(vp, "authorize", lambda *args, **kwargs: migration)
    monkeypatch.setattr(vp, "get_row", lambda *args, **kwargs: row)
    monkeypatch.setattr(vp, "current_executor_registration", lambda *args: (None, None))
    monkeypatch.setattr(vp, "current_context", lambda *args: row["context"])
    monkeypatch.setattr(vp, "read_job_evidence", lambda *args: run)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(vp, "datetime", Clock)
    service = Mock()
    service.repo.db.execute.return_value.fetchone.return_value = {"task_inputs": inputs}
    result = vp.retrieve(service, migration["migration_id"], row["plan_id"])
    assert result["status"] == "COMPLETED"
    assert result["executionReady"] is False
    assert result["stagingReadiness"]["selectedResources"] == 22
    assert result["stagingReadiness"]["renderedResources"] == 17
    assert result["stagingReadiness"]["admissionCurrent"] is True
    assert result["stagingReadiness"]["executionReady"] is False
    assert "PRIVATE_CONFIG_NOT_FOR_REPORT" not in repr(result)
    sql, params = service.repo.db.execute.call_args.args
    assert "staging_completed_inputs(%s,%s,%s)" in sql
    assert params == [migration["migration_id"], row["plan_id"], row["plan_digest"]]


def test_changed_scope_blocks_staging_without_changing_admission_history(monkeypatch):
    row, migration, inputs, run = fixture()
    row["version"] = 4
    migration["version"] += 1
    monkeypatch.setenv("MIGRATION_RUNTIME_VALIDATION_ENABLED", "true")
    monkeypatch.setattr(vp, "authorize", lambda *args, **kwargs: migration)
    monkeypatch.setattr(vp, "get_row", lambda *args, **kwargs: row)
    monkeypatch.setattr(vp, "current_executor_registration", lambda *args: (None, None))
    monkeypatch.setattr(vp, "current_context", lambda *args: {**row["context"], "migrationVersion": migration["version"]})
    monkeypatch.setattr(vp, "read_job_evidence", lambda *args: run)
    service = Mock()
    service.repo.db.execute.return_value.fetchone.return_value = {"task_inputs": inputs}
    result = vp.retrieve(service, migration["migration_id"], row["plan_id"])
    assert result["status"] == "COMPLETED"
    assert result["stagingReadiness"] == {"status": "BLOCKED", "executionReady": False,
                                          "blockers": ["STAGING_SCOPE_REVIEW_REQUIRED"]}
    assert result["validationRun"]["status"] == "STALE"


def test_staging_preflight_requests_exact_plan_without_changing_admission(monkeypatch):
    row, migration, inputs, run = fixture()
    row["version"] = 4
    monkeypatch.setattr(vp, "authorize", lambda *args, **kwargs: migration)
    monkeypatch.setattr(vp, "get_row", lambda *args, **kwargs: row)
    monkeypatch.setattr(vp, "current_context", lambda *args: row["context"])
    monkeypatch.setattr(vp, "read_job_evidence", lambda *args: run)
    monkeypatch.setattr(vp, "audit", Mock())

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(vp, "datetime", Clock)
    service = Mock()
    service.principal.user_id = "engineer"
    service.repo.db.execute.return_value.fetchone.side_effect = [
        {"task_inputs": inputs}, {"job_id": "PRE-example"},
    ]
    body = {"version": 4, "planDigest": row["plan_digest"], "reason": "Verify target prerequisites"}
    result = vp.request_staging_preflight(service, migration["migration_id"], row["plan_id"], body)
    assert result == {"migrationId": migration["migration_id"], "planId": row["plan_id"],
                      "jobId": "PRE-example", "status": "ACCEPTED", "executionReady": False}
    assert row["status"] == "COMPLETED"
    assert "enqueue_staging_preflight" in service.repo.db.execute.call_args.args[0]
    assert vp.audit.call_count == 1


def test_staging_preflight_route_disabled_by_default(monkeypatch):
    import pytest
    from navigan.shared.errors import ApiError
    monkeypatch.delenv("MIGRATION_STAGING_PREFLIGHT_ENABLED", raising=False)
    service = Mock()
    with pytest.raises(ApiError) as exc:
        vp.authorize(service, "MIG-example", "staging-preflight")
    assert exc.value.code == "ROUTE_NOT_FOUND"
    service.repo.get.assert_not_called()


def test_staging_write_routes_disabled_by_default(monkeypatch):
    import pytest
    from navigan.shared.errors import ApiError
    monkeypatch.delenv("MIGRATION_STAGING_EXECUTION_ENABLED", raising=False)
    service = Mock()
    for action in ("staging-submit", "staging-approve", "staging-execute", "staging-cancel"):
        with pytest.raises(ApiError) as exc:
            vp.authorize(service, "MIG-example", action)
        assert exc.value.code == "ROUTE_NOT_FOUND"
    service.repo.get.assert_not_called()
