"""Status-session permissions and fail-closed initial-plan correction."""
from pathlib import Path
from unittest.mock import MagicMock
from zipfile import ZipFile

import pytest
from botocore.exceptions import ClientError

from navigan.modules.cluster_management import initial_correction as correction
from navigan.shared.errors import ApiError
from test_pr116_account_plan_correction import _correction_case, _mock_correction


@pytest.mark.parametrize("code", ["AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "UnauthorizedException"])
def test_correction_access_denial_is_actionable_and_never_saves(monkeypatch, code):
    service, row, body = _correction_case()
    session = _mock_correction(monkeypatch)
    session.client.return_value.describe_cluster.side_effect = ClientError(
        {"Error": {"Code": code, "Message": "private AWS detail"}}, "DescribeCluster")
    with pytest.raises(ApiError) as error:
        correction.correct_initial_request(service, row, body, "fixture", MagicMock())
    assert error.value.status == 409
    assert error.value.code == "INITIAL_CORRECTION_ACCESS_DENIED"
    assert "status-session read permissions" in error.value.message
    assert "private AWS detail" not in error.value.message
    service.repo.save.assert_not_called()
    service.repo.record.assert_not_called()


@pytest.mark.parametrize("failure", [
    ClientError({"Error": {"Code": "ThrottlingException"}}, "DescribeCluster"),
    RuntimeError("private failure"),
])
def test_correction_unverified_absence_is_distinct(monkeypatch, failure):
    service, row, body = _correction_case()
    session = _mock_correction(monkeypatch)
    session.client.return_value.describe_cluster.side_effect = failure
    with pytest.raises(ApiError) as error:
        correction.correct_initial_request(service, row, body, "fixture", MagicMock())
    assert error.value.code == "INITIAL_CORRECTION_EXISTENCE_UNVERIFIED"
    service.repo.save.assert_not_called()
    service.repo.record.assert_not_called()


def test_versioned_archive_has_exact_read_only_status_exception_delta():
    root = Path(__file__).resolve().parents[1]
    d = root / "frontend/public/downloads"
    base = root / "infrastructure/bootstrap/aws-customer-v1.1.9"
    old_line = '    not_actions = ["codebuild:BatchGetBuilds"]'
    new_lines = '''    not_actions = [
      "codebuild:BatchGetBuilds", "eks:DescribeCluster",
      "ec2:DescribeSubnets", "ec2:DescribeInstanceTypes",
      "ec2:DescribeInstanceTypeOfferings", "freetier:GetAccountPlanState",
    ]'''
    with (ZipFile(d / "navigan-aws-customer-bootstrap-v1.1.8.zip") as old,
          ZipFile(d / "navigan-aws-customer-bootstrap-v1.1.9.zip") as new,
          ZipFile(d / "navigan-aws-account-setup-v1.0.1.zip") as old_guide,
          ZipFile(d / "navigan-aws-account-setup-v1.0.2.zip") as guide):
        assert set(old.namelist()) == set(new.namelist())
        assert new.read("main.tf").decode() == old.read("main.tf").decode().replace(old_line, new_lines, 1)
        assert new.read("main.tf").decode().count(new_lines) == 1
        assert new.read("BOOTSTRAP-VERSION.txt") == b"1.1.9\n"
        for name in new.namelist():
            assert new.read(name) == (base / name).read_bytes() == guide.read("base/" + name)
            if name not in {"main.tf", "README.md", "CUSTOMER-INSTRUCTIONS.md", "BOOTSTRAP-VERSION.txt"}:
                assert old.read(name) == new.read(name)
        assert set(guide.namelist()) == set(old_guide.namelist())
        for name in guide.namelist():
            if name.startswith("executor/") or name == "prepare-account.py":
                assert guide.read(name) == old_guide.read(name)
