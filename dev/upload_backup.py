# SPDX-License-Identifier: MIT
"""Back up and restore one local site's uploaded files."""

import argparse
import shutil
from pathlib import Path

UPLOAD_TREES = (Path("public/files"), Path("private/files"))
COMPLETE = ".upload-backup-complete"


def copy_tree(source, destination):
    destination.mkdir(mode=0o700, parents=True)
    for path in source.iterdir():
        target = destination / path.name
        if path.is_symlink():
            raise ValueError(f"Symbolic link is not supported: {path}")
        if path.is_dir():
            copy_tree(path, target)
        elif path.is_file():
            shutil.copyfile(path, target)
        else:
            raise ValueError(f"Unsupported file type: {path}")


def copy_uploads(operation, source, destination):
    source = source.resolve(strict=True)
    destination_parent = destination.parent.resolve(strict=True)
    destination = destination_parent / destination.name
    if source == destination or source in destination.parents:
        raise ValueError("Destination must be outside the source directory.")

    if operation == "restore" and not (source / COMPLETE).is_file():
        raise ValueError("Source is not a completed upload backup.")

    for relative in UPLOAD_TREES:
        for part in (source / relative.parent, source / relative):
            if part.is_symlink():
                raise ValueError(f"Symbolic link is not supported: {part}")
        if not (source / relative).is_dir():
            raise ValueError(f"Missing upload directory: {source / relative}")

    destination.mkdir(mode=0o700)
    try:
        for relative in UPLOAD_TREES:
            copy_tree(source / relative, destination / relative)
        if operation == "backup":
            (destination / COMPLETE).touch(exist_ok=False)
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
