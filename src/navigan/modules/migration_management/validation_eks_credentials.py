"""Create target-bound EKS auth tokens from the validator's AWS session."""

import base64
import re

from botocore.auth import SigV4QueryAuth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import BotoCoreError, ClientError
from botocore.config import Config

from .validation_core import CheckError


class EksTokenProvider:
    def __init__(self, *, session, cluster_name, region, expected_role_arn):
        if not isinstance(cluster_name, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", cluster_name,
        ):
            raise CheckError("EKS_VALIDATION_CLUSTER_NAME_INVALID")
        if not isinstance(region, str) or not re.fullmatch(r"[a-z0-9-]+", region):
            raise CheckError("EKS_VALIDATION_STS_REGION_INVALID")

        role = re.fullmatch(
            r"arn:([a-z0-9-]+):iam::([0-9]{12}):role/(?:[^/]+/)*([A-Za-z0-9_+=,.@-]{1,64})",
            expected_role_arn or "",
        )
        if role is None:
            raise CheckError("EKS_VALIDATION_ROLE_REGISTRATION_INVALID")

        self.sts = session.client(
            "sts",
            region_name=region,
            config=Config(
                ignore_configured_endpoint_urls=True,
                connect_timeout=3,
                read_timeout=5,
                retries={"total_max_attempts": 1},
            ),
        )
        endpoint = self.sts.meta.endpoint_url.rstrip("/")
        if not re.fullmatch(rf"https://sts[.]{re.escape(region)}[.][a-z0-9.-]+", endpoint):
            raise CheckError("EKS_VALIDATION_STS_REGION_INVALID")

        self.session = session
        self.cluster_name = cluster_name
        self.region = region
        self.endpoint = endpoint
        self.account = role[2]
        self.role_pattern = (
            re.escape(f"arn:{role[1]}:sts::{role[2]}:assumed-role/{role[3]}/")
            + r"[A-Za-z0-9_+=,.@-]{2,64}"
        )

    def __call__(self):
        try:
            caller = self.sts.get_caller_identity()
            if caller.get("Account") != self.account or not re.fullmatch(
                self.role_pattern, caller.get("Arn") or "",
            ):
                raise CheckError("EKS_VALIDATION_ROLE_MISMATCH")
            credentials = self.session.get_credentials()
            if credentials is None:
                raise CheckError("EKS_VALIDATION_CREDENTIALS_UNAVAILABLE")
            request = AWSRequest(
                method="GET",
                url=f"{self.endpoint}/?Action=GetCallerIdentity&Version=2011-06-15",
                headers={"x-k8s-aws-id": self.cluster_name},
            )
            SigV4QueryAuth(
                credentials.get_frozen_credentials(), "sts", self.region, expires=60,
            ).add_auth(request)
        except (BotoCoreError, ClientError):
            raise CheckError("EKS_VALIDATION_CREDENTIALS_UNAVAILABLE") from None

        encoded = base64.urlsafe_b64encode(request.url.encode("utf-8"))
        return "k8s-aws-v1." + encoded.decode("ascii").rstrip("=")
