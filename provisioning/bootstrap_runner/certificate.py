"""Dedicated bootstrap worker's saved-plan decoder (no dispatch or apply).

The worker image must contain the exact pinned Terraform binary and the
approved module/provider initialization. Never use a generic shell command,
user-selected executable, plan JSON uploaded by the caller, or stdout logs.
"""
import json
from pathlib import Path
import subprocess
import tempfile

from navigan.modules.environment_management.bootstrap_contract import (
    BootstrapContractError, certify_plan, require,
)


def _object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "DUPLICATE_PLAN_JSON_KEY")
        result[key] = value
    return result


def _invalid_constant(_):
    raise BootstrapContractError("INVALID_PLAN_JSON_CONSTANT")


def certify_saved_artifact(binding, plan_bytes: bytes, expected, artifact_version: str, *,
                           terraform_path: Path, initialized_module: Path, now, expiry):
    """Decode the actual private binary using Terraform, not caller JSON.

    terraform_path / initialized_module are operator-pinned runner paths.
    The caller must verify release and provider-lock digests before entering
    this function. Process output may contain sensitive values: capture it
    without printing or returning it, and never include command output in
    exceptions. The certificate is the only returned evidence.
    """
    require(terraform_path.is_absolute() and terraform_path.is_file(), "PINNED_TERRAFORM_UNAVAILABLE")
    require(initialized_module.is_absolute() and initialized_module.is_dir(),
            "INITIALIZED_MODULE_UNAVAILABLE")
    require(isinstance(plan_bytes, bytes) and 0 < len(plan_bytes) <= 16 * 1024 * 1024,
            "INVALID_PLAN_SIZE")
    try:
        with tempfile.TemporaryDirectory(prefix="navigan-bootstrap-cert-") as private:
            path = Path(private) / "saved.tfplan"
            path.write_bytes(plan_bytes)
            path.chmod(0o600)
            # Deliberately exclude TF_CLI_ARGS* / credential overrides.
            # The caller initializes the trusted provider/module before this
            # local-only decode operation; no AWS credentials are needed.
            env = {"PATH": str(terraform_path.parent), "HOME": private,
                   "TF_IN_AUTOMATION": "1", "TF_INPUT": "0", "LANG": "C.UTF-8"}
            completed = subprocess.run(
                [str(terraform_path), "show", "-json", str(path)],
                cwd=initialized_module, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90, check=False,
            )
            require(completed.returncode == 0, "PLAN_DECODE_FAILED")
            require(len(completed.stdout) <= 32 * 1024 * 1024, "PLAN_JSON_TOO_LARGE")
            require(path.read_bytes() == plan_bytes, "SAVED_PLAN_CHANGED_DURING_DECODE")
            value = json.loads(completed.stdout, object_pairs_hook=_object,
                               parse_constant=_invalid_constant)
            require(isinstance(value, dict), "INVALID_PLAN_JSON")
            return certify_plan(binding, plan_bytes, value, expected, artifact_version, now=now, expiry=expiry)
    except BootstrapContractError:
        raise
    except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError):
        # No traceback chained to subprocess/JSON errors (which may expose
        # sensitive Terraform values) in the caller's logs.
        raise BootstrapContractError("PLAN_DECODE_FAILED") from None
