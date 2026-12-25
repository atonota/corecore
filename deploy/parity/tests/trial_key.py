# SPDX-License-Identifier: MIT
"""Guard a disposable parity site's backup key during a single trial."""

import json
import os
import tempfile


def write_config(path, settings):
    with tempfile.NamedTemporaryFile(mode="w", dir=os.path.dirname(path), delete=False) as stream:
        try:
            json.dump(settings, stream, indent=1)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(stream.name, path)
        finally:
            if os.path.exists(stream.name):
                os.unlink(stream.name)


def begin_trial(path, owner, new_key):
    with open(path) as stream:
        settings = json.load(stream)
    saved = {"owner": owner, "key": settings["backup_encryption_key"]}
    fd = os.open(path + ".trial-key", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(saved, stream)
        stream.flush()
        os.fsync(stream.fileno())
    settings["backup_encryption_key"] = new_key
    write_config(path, settings)


def finish_trial(path, owner, restore_settings):
    with open(path + ".trial-key") as stream:
        saved = json.load(stream)
    if saved["owner"] != owner:
        raise RuntimeError("Another trial owns the key copy")
    with open(path) as stream:
        settings = json.load(stream)
    settings["backup_encryption_key"] = saved["key"]
    write_config(path, settings)
    restore_settings()
    os.unlink(path + ".trial-key")
