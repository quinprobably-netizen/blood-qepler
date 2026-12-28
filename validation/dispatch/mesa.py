"""Reconstruct the 17 reference files from an existing Mesa 22.3.6 source tarball.

The Debian source metadata and the selected files are pinned independently.
No fetch, installation or execution of upstream code. Pass the new directory
as MESA to experiments/dispatch/reference/run.sh.
"""
import argparse
import hashlib
import os
from pathlib import Path
import tarfile

ARCHIVE = "737cb8e5d380ce1a0ad01fb8b74db7f27303435c353e753d2302e8cf3927bad2"
LISTING = "5f891b901e29f72f17fcf178b0292c16a4a56ec76544b2179c3d7c18dc42f689"


def restore(archive, pin, wanted, dest):
    for name in wanted:
        parts = Path(name).parts
        if parts[:2] != ("mesa-22.3.6", "src") or ".." in parts or str(Path(name)) != name:
            raise ValueError(f"invalid source name {name}")
    selected = {}
    with archive.open("rb") as raw:
        if hashlib.file_digest(raw, "sha256").hexdigest() != pin:
            raise ValueError("source archive does not match its SHA-256")
        raw.seek(0)
        with tarfile.open(fileobj=raw, mode="r|gz") as tar:
            for item in tar:
                if item.name not in wanted:
                    continue
                if not item.isfile() or item.name in selected or item.size > 2**20:
                    raise ValueError(f"invalid or duplicate member {item.name}")
                data = tar.extractfile(item).read()
                if hashlib.sha256(data).hexdigest() != wanted[item.name]:
                    raise ValueError(f"wrong contents of {item.name}")
                selected[item.name] = data
    if not wanted or selected.keys() != wanted.keys():
        raise ValueError("incomplete source archive")
    dest.mkdir(mode=0o700)
    for name, data in selected.items():
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as out:
            out.write(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    listing = Path(__file__).resolve().parents[2] / "experiments/dispatch/reference/upstream.sha256"
    contents = listing.read_bytes()
    if hashlib.sha256(contents).hexdigest() != LISTING:
        parser.error("source selection has changed")
    wanted = {name: digest for digest, name in
              (line.split("  ") for line in contents.decode("ascii").splitlines())}
    dest = args.destination.absolute()
    if dest != dest.resolve() or not dest.is_relative_to((Path.home()/".cache/tmp").resolve()):
        parser.error("use a fresh physical directory below ~/.cache/tmp")
    os.umask(0o077)
    restore(args.archive, ARCHIVE, wanted, dest)
    print("verified", len(wanted), "Mesa source files")


if __name__ == "__main__":
    main()
