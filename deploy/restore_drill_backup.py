# SPDX-License-Identifier: MIT
"""Backup parts, backup record and keyring of the G-37 restore drill (deploy/restore_drill.py).

This part names the parts of a backup, opens encrypted parts with the key of the recorded
version (CC-P177) and reads the record beside a kept backup. Keys never leave the keyring as text.
"""

from __future__ import annotations

import json
import re
import stat
from collections.abc import Callable
from pathlib import Path

from restore_drill_checks import KEY_VERSION, PARTS, DrillError

# Frappe 16 writes this mark before the extension of an encrypted backup file
# (frappe/utils/backups.py, set_backup_file_name).
ENCRYPTED_MARK = "-enc"

# The private name also ends with the public ending, so the private part is checked first.
PART_NAME_ENDINGS = (
    ("database", "-database", ".sql.gz"),
    ("private", "-private-files", ".tar"),
    ("public", "-files", ".tar"),
)

PRIVATE_FILE_URL = re.compile(r"/private/files/[A-Za-z0-9._-]+")

# CC-P177: GnuPG reads the key from its standard input and writes the opened part to "$2".
# A wrong key makes gpg exit with an error and leaves no output file.
# gpg prints its status lines on stdout (--status-fd 1). The drill trusts a part only when gpg
# reports DECRYPTION_OKAY and GOODMDC, as deploy/backup_export.py does: a plain OpenPGP literal
# packet under an "-enc" name would also exit with 0, and it opens with any key.
OPEN_PART = (
    'set -e; umask 077; exec gpg --batch --yes --quiet --no-tty --no-options --no-symkey-cache '
    '--homedir "$3" --pinentry-mode loopback --passphrase-fd 0 --status-fd 1 '
    '--output "$2" --decrypt "$1"'
)

OPENED_EVENTS = {"DECRYPTION_OKAY", "GOODMDC"}

READ_FILE = 'exec cat -- "$1"'

BACKUP_RECORD = "backup-record.json"

BACKUP_RECORD_FORMAT = 1

REPOSITORY = Path(__file__).resolve().parents[1]

# A runner takes the argument list and, for the steps that need a key, the text for stdin.
Runner = Callable[..., str]



class Keyring:
    """The backup keys of one trial site, by version. The keys never leave this object as text."""

    def __init__(self, keys: dict[str, str], current: str) -> None:
        if not isinstance(keys, dict) or not keys:
            raise DrillError("The keyring holds no key")
        for version, key in keys.items():
            if not isinstance(version, str) or not KEY_VERSION.fullmatch(version):
                raise DrillError("A key version of the keyring is not a short plain name")
            # Frappe gives the key to gpg as an argument. A leading "-" leaves the backup plain.
            if not isinstance(key, str) or not key.strip() or key.startswith("-") or "\n" in key:
                raise DrillError(f"The key of version {version} is empty, begins with '-' or holds a line break")
        if not isinstance(current, str) or current not in keys:
            raise DrillError("The keyring names no current key version that it holds")
        self._keys = dict(keys)
        self.current = current

    def __repr__(self) -> str:
        return f"Keyring(current={self.current!r}, versions={sorted(self._keys)!r})"

    @property
    def versions(self) -> list[str]:
        return sorted(self._keys)

    def key(self, version: str) -> str:
        if version not in self._keys:
            raise DrillError(f"The keyring has no key of version {version}. Add the old key to open this backup")
        return self._keys[version]

    @classmethod
    def load(cls, path: Path) -> "Keyring":
        """Read a keyring file of a trial folder. The file must stay outside this checkout."""
        path = Path(path)
        resolved = path.resolve()
        if resolved == REPOSITORY or REPOSITORY in resolved.parents:
            raise DrillError("The keyring must stay in the trial folder, outside this checkout")
        try:
            status = path.lstat()
        except OSError:
            raise DrillError(f"The keyring {path} cannot be read") from None
        if not stat.S_ISREG(status.st_mode):
            raise DrillError(f"The keyring {path} is not a plain file")
        if status.st_mode & 0o077:
            raise DrillError(f"Only its owner may read the keyring {path} (mode 0600)")
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise DrillError(f"The keyring {path} is not a JSON file") from None
        if not isinstance(settings, dict):
            raise DrillError(f"The keyring {path} is not a JSON object")
        return cls(settings.get("keys"), settings.get("current"))



def has_encryption_mark(name: str, stem: str, extension: str) -> bool:
    return name.endswith(stem + ENCRYPTED_MARK + extension)



def classify(names: list[str]) -> dict[str, str]:
    """Map each backup part to its file name. The name may carry the encryption mark.

    A marked name is kept. A plain name of the same part cannot take its place,
    whatever the order of the names is.
    """
    found: dict[str, str] = {}
    for name in names:
        for part, stem, extension in PART_NAME_ENDINGS:
            if has_encryption_mark(name, stem, extension):
                found[part] = name
                break
            if name.endswith(stem + extension):
                if not has_encryption_mark(found.get(part, ""), stem, extension):
                    found[part] = name
                break
    return found



def encrypted_parts(files: dict[str, str]) -> list[str]:
    """Return the backup parts whose file name carries the encryption mark."""
    return [
        part
        for part, stem, extension in PART_NAME_ENDINGS
        if has_encryption_mark(files.get(part, ""), stem, extension)
    ]



def plain_name(name: str) -> str:
    """The file name of a part without the encryption mark."""
    for _, stem, extension in PART_NAME_ENDINGS:
        if has_encryption_mark(name, stem, extension):
            return name[: -len(ENCRYPTED_MARK + extension)] + extension
    return name



def open_parts(run: Runner, files: dict[str, str], folder: str, work: str, keyring: Keyring,
               version: str) -> dict[str, str]:
    """Open every encrypted part with the key of this version. Return the paths of the plain parts.

    The key goes to gpg on its standard input. A part that does not open stops the drill.
    """
    key = keyring.key(version)
    run(["sh", "-c", 'set -e; umask 077; mkdir -p -- "$1/gnupg"', "sh", work])
    opened = {}
    for part in PARTS:
        target = f"{work}/{plain_name(files[part])}"
        try:
            status = run(["sh", "-c", OPEN_PART, "sh", f"{folder}/{files[part]}", target, f"{work}/gnupg"],
                         stdin=key + "\n")
        except DrillError:
            # The runner's message holds the stderr of gpg. It is replaced, so no detail leaks.
            raise DrillError(
                f"The {part} part does not open with key version {version}. "
                "The key is wrong or the part is damaged"
            ) from None
        events = {line.split()[1] for line in status.splitlines()
                  if line.startswith("[GNUPG:] ") and len(line.split()) > 1}
        if not OPENED_EVENTS.issubset(events):
            raise DrillError(
                f"The {part} part is not a backup encrypted with a key. "
                "GnuPG did not confirm the decryption and its integrity"
            )
        opened[part] = target
    return opened



def backup_record(token: str, site: str, created_at: str, files: dict[str, str], key_version: str | None,
                  marker: str, file_url: str, counts: dict, file_access: dict) -> dict:
    """The record beside a kept backup. It names the key version, never the key."""
    return {
        "format": BACKUP_RECORD_FORMAT,
        "kind": "restore-drill-backup",
        "token": token,
        "source_site": site,
        "created_at": created_at,
        "parts": {part: files[part] for part in PARTS},
        "encrypted": key_version is not None,
        "key_version": key_version,
        "marker": marker,
        "file_url": file_url,
        "counts": counts,
        "source_file_access": file_access,
    }



def read_backup_record(run: Runner, folder: str, token: str) -> dict:
    try:
        record = json.loads(run(["sh", "-c", READ_FILE, "sh", f"{folder}/{BACKUP_RECORD}"]))
    except (DrillError, ValueError):
        raise DrillError(f"The backup {folder} has no readable {BACKUP_RECORD}") from None
    if not isinstance(record, dict) or record.get("format") != BACKUP_RECORD_FORMAT or record.get("token") != token:
        raise DrillError(f"The record of the backup {folder} does not belong to this backup")
    version = record.get("key_version")
    if record.get("encrypted") is not (version is not None):
        raise DrillError("The backup record does not say which key opens it")
    if version is not None and not (isinstance(version, str) and KEY_VERSION.fullmatch(version)):
        raise DrillError("The key version in the backup record is not a short plain name")
    parts = record.get("parts")
    if (
        not isinstance(parts, dict)
        or set(parts) != set(PARTS)
        or not all(isinstance(name, str) for name in parts.values())
        or classify(list(parts.values())) != parts
    ):
        raise DrillError("The backup record does not name the three parts")
    if not isinstance(record.get("counts"), dict) or not isinstance(record.get("marker"), str):
        raise DrillError("The backup record holds no source counts or marker")
    if not isinstance(record.get("file_url"), str) or not PRIVATE_FILE_URL.fullmatch(record["file_url"]):
        raise DrillError("The backup record holds no shared file address")
    return record
