"""Build a deterministic, source-only customer archive. Never include local state or variables."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "infrastructure/bootstrap/aws-customer-v1.1.7"
FILES = (
    "BOOTSTRAP-VERSION.txt",
    "CUSTOMER-INSTRUCTIONS.md",
    "README.md",
    "connector.tf",
    "main.tf",
    "terraform.tfvars.example",
    "variables.tf",
    "versions.tf",
)


def package():
    if (SOURCE / FILES[0]).read_text().strip() != "1.1.7":
        raise ValueError("Bootstrap version mismatch")
    target = ROOT / "frontend/public/downloads/navigan-aws-customer-bootstrap-v1.1.7.zip"
    with ZipFile(target, "w") as archive:
        for name in FILES:
            item = ZipInfo(name)
            item.external_attr = 0o100644 << 16
            archive.writestr(item, (SOURCE / name).read_bytes(), compress_type=ZIP_DEFLATED)
    target.with_name("navigan-aws-customer-bootstrap.zip").write_bytes(target.read_bytes())
    fargate = ROOT / "infrastructure/bootstrap/aws-fargate-installer-v1.0.0"
    files = ("README.md", "main.tf", "variables.tf", "versions.tf", "terraform.tfvars.example")
    with ZipFile(target.with_name("navigan-aws-fargate-installer-v1.0.0.zip"), "w") as archive:
        for name in files:
            item = ZipInfo(name)
            item.external_attr = 0o100644 << 16
            archive.writestr(item, (fargate / name).read_bytes(), compress_type=ZIP_DEFLATED)
    guided = ROOT / "infrastructure/bootstrap/aws-account-setup-v1.0.0"
    with ZipFile(target.with_name("navigan-aws-account-setup-v1.0.0.zip"), "w") as archive:
        entries = [(name, guided / name) for name in ("README.md", "prepare-account.py")]
        entries += [(f"base/{name}", SOURCE / name) for name in FILES]
        entries += [(f"executor/{name}", fargate / name) for name in files]
        for name, source in entries:
            item = ZipInfo(name)
            item.external_attr = 0o100644 << 16
            archive.writestr(item, source.read_bytes(), compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    package()
