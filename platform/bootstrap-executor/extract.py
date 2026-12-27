"""Build install-only executable from the existing authoritative bootstrap."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
source = ROOT / "infrastructure/bootstrap/aws-connector-installer-v1.0.0/buildspec.yml"
target = Path(__file__).with_name("install-connector.sh")
body = source.read_text().split('        test "$OPERATION" = "install-connector"\n', 1)[1].split("    finally:", 1)[0]
script = """#!/usr/bin/env bash
set -euo pipefail
umask 077
export AWS_PAGER=""
PAYLOAD="${NAVIGAN_CONNECTOR_INSTALLATION:?Required installation payload}"
test "$(printf '%s' "$PAYLOAD" | jq -er '.operation // "install-connector"')" = "install-connector"
"""
target.write_text(script + "\n".join(line[8:] if line.startswith("        ") else line for line in body.splitlines()) + "\n")
