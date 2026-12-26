"""Build a deterministic, source-only customer archive. Never include local state or variables."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "infrastructure/bootstrap/aws-customer-v1.1.5"
FILES = ("BOOTSTRAP-VERSION.txt", "CUSTOMER-INSTRUCTIONS.md", "README.md",
         "connector.tf", "main.tf", "terraform.tfvars.example", "variables.tf", "versions.tf")


def package():
    if (SOURCE / FILES[0]).read_text().strip() != "1.1.5":
        raise ValueError("Bootstrap version mismatch")
    target = ROOT / "frontend/public/downloads/navigan-aws-customer-bootstrap-v1.1.5.zip"
    with ZipFile(target, "w") as archive:
        for name in FILES:
            item = ZipInfo(name)
            item.external_attr = 0o100644 << 16
            archive.writestr(item, (SOURCE / name).read_bytes(), compress_type=ZIP_DEFLATED)
    target.with_name("navigan-aws-customer-bootstrap.zip").write_bytes(target.read_bytes())


if __name__ == "__main__":
    package()
