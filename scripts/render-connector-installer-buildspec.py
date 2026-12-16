#!/usr/bin/env python3
"""Render/check the reviewed NO_SOURCE installer buildspec transport offline."""

import argparse
import base64
import gzip
import hashlib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    ROOT / "infrastructure/bootstrap/aws-connector-installer-v1.0.0/buildspec.yml",
    ROOT / "infrastructure/bootstrap/aws-customer-v1.2.0/connector-installer-buildspec.yml",
)
PREFIX = "version: 0.2\nphases:\n  build:\n    commands:\n      - |\n"
FINALLY = "    finally:\n"
LIMIT = 25600


def require(condition, message):
    if not condition:
        raise ValueError(message)


def inline_path(source):
    return source.with_name(source.stem + "-inline.yml")


def split_source(reviewed):
    require(reviewed.startswith(PREFIX) and reviewed.count(FINALLY) == 1,
            "Unexpected reviewed buildspec structure")
    body, cleanup = reviewed[len(PREFIX):].split(FINALLY, 1)
    lines = body.splitlines(keepends=True)
    require(all(line.startswith("        ") or not line.strip() for line in lines),
            "Unexpected build command indentation")
    script = "".join(line[8:] if line.startswith("        ") else line for line in lines).encode()
    return script, cleanup


def render(reviewed, packed=None):
    script, cleanup = split_source(reviewed)
    sha = hashlib.sha256(script).hexdigest()
    packed = gzip.compress(script, mtime=0) if packed is None else packed
    require(gzip.decompress(packed) == script, "Inline command differs from reviewed source")
    encoded = base64.b64encode(packed).decode("ascii")
    chunks = "\n".join(encoded[i:i+100] for i in range(0, len(encoded), 100))
    # This is the same reviewed lossless transport used for the private pilot.
    # No download or runtime code override. Preserve the finally block exactly.
    outer = (
        "set -eu\n"
        'transport_dir="$(mktemp -d)"\n'
        "trap 'rm -f \"$transport_dir/installer.sh\"; rmdir \"$transport_dir\"' EXIT\n"
        "(umask 077; base64 -d <<'NAVIGAN_REVIEWED_GZIP' | gzip -d > \"$transport_dir/installer.sh\")\n"
        + chunks + "\nNAVIGAN_REVIEWED_GZIP\n"
        + "printf '%s  %s\\n' '" + sha + "' \"$transport_dir/installer.sh\" | sha256sum --check\n"
        + 'bash "$transport_dir/installer.sh"\n'
    )
    inline = PREFIX + "".join("        " + line + "\n" for line in outer.splitlines()) + FINALLY + cleanup
    require(len(inline.encode()) <= LIMIT, "Inline installer exceeds CodeBuild limit")
    return inline


def check(reviewed, inline):
    # Check the decompressed command and exact wrapper/finally rather than the
    # compressed bytes alone, which may vary with the upstream zlib version.
    marker = "\n        NAVIGAN_REVIEWED_GZIP\n"
    start = "| gzip -d > \"$transport_dir/installer.sh\")\n"
    require(inline.count(start) == 1 and inline.count(marker) == 1, "Invalid inline transport")
    encoded = inline.split(start, 1)[1].split(marker, 1)[0]
    lines = encoded.splitlines()
    require(all(line.startswith("        ") for line in lines), "Invalid compressed data indentation")
    packed = base64.b64decode("".join(line[8:] for line in lines), validate=True)
    require(render(reviewed, packed) == inline, "Generated installer source drift")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Validate existing generated files, do not edit")
    args = parser.parse_args()
    for source in SOURCES:
        reviewed = source.read_text()
        destination = inline_path(source)
        if args.check:
            check(reviewed, destination.read_text())
        else:
            destination.write_text(render(reviewed))
        print(f"{destination.relative_to(ROOT)}: {destination.stat().st_size} bytes verified")


if __name__ == "__main__":
    main()
