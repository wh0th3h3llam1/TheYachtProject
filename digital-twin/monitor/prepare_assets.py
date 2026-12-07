"""Provision the active monitoring models and research recordings from a local source snapshot."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    manifest = json.loads((root / "local-assets.json").read_text(encoding="utf-8"))
    for name, expected in manifest.items():
        asset = args.source / name
        if not asset.is_file() or checksum(asset) != expected:
            parser.exit(1, f"Missing or different local asset: {name}\n")
    for name, expected in manifest.items():
        asset, target = args.source / name, root / name
        if target.is_file() and checksum(target) == expected:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            temp = Path(tmp.name)
        try:
            shutil.copyfile(asset, temp)
            if checksum(temp) != expected:
                raise ValueError(f"Copy failed verification for {name}")
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)
    print(f"Ready: {len(manifest)} verified local assets.")


if __name__ == "__main__":
    main()
