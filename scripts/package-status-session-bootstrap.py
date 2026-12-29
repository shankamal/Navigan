"""Package status-session-enabled customer setup without modifying past archives."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = ROOT / "infrastructure/bootstrap"
DOWNLOADS = ROOT / "frontend/public/downloads"
BASE = BOOTSTRAP / "aws-customer-v1.1.9"
FILES = ("BOOTSTRAP-VERSION.txt", "CUSTOMER-INSTRUCTIONS.md", "README.md",
         "connector.tf", "main.tf", "terraform.tfvars.example", "variables.tf", "versions.tf")


def write(archive, name, data):
    info = ZipInfo(name)
    info.external_attr = 0o100644 << 16
    archive.writestr(info, data, compress_type=ZIP_DEFLATED)


def package():
    if (BASE / FILES[0]).read_text().strip() != "1.1.9":
        raise ValueError("Bootstrap version mismatch")
    with ZipFile(DOWNLOADS / "navigan-aws-customer-bootstrap-v1.1.9.zip", "w") as archive:
        for name in FILES:
            write(archive, name, (BASE / name).read_bytes())
    with (
        ZipFile(DOWNLOADS / "navigan-aws-fargate-installer-v1.0.0.zip") as executor,
        ZipFile(DOWNLOADS / "navigan-aws-account-setup-v1.0.2.zip", "w") as guided,
    ):
        write(guided, "README.md", (BOOTSTRAP / "aws-account-setup-v1.0.2/README.md").read_bytes())
        write(guided, "prepare-account.py", (BOOTSTRAP / "aws-account-setup-v1.0.0/prepare-account.py").read_bytes())
        for name in FILES:
            write(guided, "base/" + name, (BASE / name).read_bytes())
        for name in executor.namelist():
            write(guided, "executor/" + name, executor.read(name))


if __name__ == "__main__":
    package()
