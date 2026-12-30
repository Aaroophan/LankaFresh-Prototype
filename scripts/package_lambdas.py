"""Build deterministic, context-isolated Lambda ZIPs without contacting AWS."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import zipfile

PACKAGES = ("order_management", "inventory", "outbox_publisher")
COMMON = "lanka_fresh_common"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sources(source_root: Path, package: str) -> dict[str, bytes]:
    result = {}
    for name in (package, COMMON):
        folder = source_root / name
        required = {"__init__.py", "handler.py"} if name == package else {"__init__.py"}
        if not folder.is_dir() or not all((folder / file).is_file() for file in required):
            raise ValueError(f"Incomplete Lambda package: {name}")
        for file in sorted(folder.rglob("*.py")):
            if file.is_symlink() or not file.is_file():
                raise ValueError(f"Non-regular Lambda source: {file}")
            result[file.relative_to(source_root).as_posix()] = file.read_bytes()
    return dict(sorted(result.items()))


def archive(files: dict[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as output:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            output.writestr(info, data)
    return stream.getvalue()


def expected_artifacts(project_root: Path) -> tuple[dict[str, bytes], dict]:
    artifacts = {}
    manifest = {"version": 1, "packages": {}}
    for package in PACKAGES:
        files = sources(project_root / "src", package)
        data = archive(files)
        artifacts[f"{package}.zip"] = data
        manifest["packages"][package] = {
            "sha256": sha256(data),
            "sources": {name: sha256(content) for name, content in files.items()},
        }
    artifacts["manifest.json"] = (
        json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    return artifacts, manifest


def write_atomic(path: Path, data: bytes) -> None:
    if path.is_file() and path.read_bytes() == data:
        return
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def build(project_root: Path, *, check: bool = False) -> dict:
    artifacts, manifest = expected_artifacts(project_root)
    target = project_root / "build" / "lambdas"
    if check:
        stale = [
            name for name, data in artifacts.items()
            if not (target / name).is_file() or (target / name).read_bytes() != data
        ]
        if stale:
            raise ValueError("Missing or stale artifacts: " + ", ".join(stale))
    else:
        target.mkdir(parents=True, exist_ok=True)
        # Write the manifest last. Terraform checks each ZIP and source hash.
        for name, data in artifacts.items():
            write_atomic(target / name, data)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify without writing files.")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        manifest = build(root, check=args.check)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Packaging failed: {exc}\n")
    for name, details in manifest["packages"].items():
        print(f"{name}.zip: {len(details['sources'])} Python files, SHA-256 {details['sha256']}")
    print("Lambda packages verified." if args.check else "Lambda packages built. No AWS calls made.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
