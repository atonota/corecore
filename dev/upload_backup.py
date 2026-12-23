# SPDX-License-Identifier: MIT
"""Back up and restore one local site's uploaded files."""

import argparse
import hashlib
import json
import os
import shutil
import stat
from pathlib import Path

UPLOAD_TREES = (Path("public/files"), Path("private/files"))
COMPLETE = ".upload-backup-complete"


def copy_tree(source, destination, manifest, relative):
    destination.mkdir(mode=0o700, parents=True)
    for path in source.iterdir():
        target = destination / path.name
        if path.is_symlink():
            raise ValueError(f"Symbolic link is not supported: {path}")
        if path.is_dir():
            copy_tree(path, target, manifest, relative / path.name)
        elif path.is_file():
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError(f"Not a regular file: {path}")
                checksum = hashlib.sha256()
                with target.open("xb") as output:
                    while chunk := stream.read(1024 * 1024):
                        checksum.update(chunk)
                        output.write(chunk)
            with target.open("rb") as copied:
                if hashlib.file_digest(copied, "sha256").digest() != checksum.digest():
                    raise ValueError(f"Copy verification failed: {target}")
            manifest[(relative / path.name).as_posix()] = checksum.hexdigest()
        else:
            raise ValueError(f"Unsupported file type: {path}")


def copy_uploads(operation, source, destination):
    if source.is_symlink() or operation not in {"backup", "restore"}:
        raise ValueError("Use a site directory or an upload backup without symlinks.")
    source = source.resolve(strict=True)
    destination_parent = destination.parent.resolve(strict=True)
    destination = destination_parent / destination.name
    if source == destination or source in destination.parents:
        raise ValueError("Destination must be outside the source directory.")

    expected = None
    if operation == "restore":
        marker = source / COMPLETE
        if marker.is_symlink() or not marker.is_file():
            raise ValueError("Source is not a completed upload backup.")
        listing = marker.read_text(encoding="utf-8")
        if not listing:
            raise ValueError("Legacy backup has no file checksums. Keep it for manual recovery.")
        expected = json.loads(listing)
        if not isinstance(expected, dict):
            raise ValueError("Invalid backup manifest.")

    for relative in UPLOAD_TREES:
        for part in (source / relative.parent, source / relative):
            if part.is_symlink():
                raise ValueError(f"Symbolic link is not supported: {part}")
        if not (source / relative).is_dir():
            raise ValueError(f"Missing upload directory: {source / relative}")

    manifest = {}
    destination.mkdir(mode=0o700)
    try:
        for relative in UPLOAD_TREES:
            copy_tree(source / relative, destination / relative, manifest, relative)
        if operation == "backup":
            with (destination / COMPLETE).open("x", encoding="utf-8") as marker:
                json.dump(manifest, marker, sort_keys=True)
        elif expected != manifest:
            raise ValueError("Upload backup contents differ from the recorded checksums.")
    except BaseException:
        shutil.rmtree(destination)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("backup", "restore"))
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path, help="New directory under an existing parent")
    args = parser.parse_args(argv)

    try:
        copy_uploads(args.operation, args.source, args.destination)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
