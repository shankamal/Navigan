"""Keep the optional provisioning-role permission scoped to the runner's single read."""

import json
from pathlib import Path


def test_account_plan_policy_exact_scope():
    root = Path(__file__).resolve().parents[1]
    policy = root / "infrastructure/bootstrap/eks-account-plan-read-policy.json"
    assert json.loads(policy.read_text(encoding="utf-8")) == {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "ReadAccountPlanForNodeEligibility",
                "Effect": "Allow",
                "Action": "freetier:GetAccountPlanState",
                "Resource": "*",
                "Condition": {"StringEquals": {"aws:RequestedRegion": "us-east-1"}},
            }
        ],
    }
