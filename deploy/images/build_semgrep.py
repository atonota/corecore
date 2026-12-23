# SPDX-License-Identifier: MIT
"""Build Press's CLI with a fixed glob library. Never modify a running installation."""
import hashlib
import platform
import tarfile
import zipfile
from pathlib import Path

def verify(target, lock):
    with target.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    if "--hash=sha256:" + digest not in lock:
        raise ValueError("Semgrep source does not match the lock")
    return target


def prepare(inputs, folder):
    lock = (inputs / "press-requirements.lock.txt").read_text()
    hashes = lock.split("\nsemgrep==1.79.0 ", 1)[1].split("\n")
    allowed = []
    for line in hashes[1:]:
        if not line.startswith("    --hash="):
            break
        allowed.append(line.strip().rstrip(chr(92)).strip())
    with tarfile.open(verify(inputs / "source.tar.gz", allowed)) as archive:
        archive.extractall(folder, filter="data")
    src = folder / "semgrep-1.79.0"
    # Upstream ships an x86_64 executable in the source distribution.
    if platform.machine() == "aarch64":
        with zipfile.ZipFile(verify(inputs / "arm.whl", allowed)) as wheel:
            binary = wheel.read("semgrep-1.79.0.data/purelib/semgrep/bin/semgrep-core")
        (src / "src/semgrep/bin/semgrep-core").write_bytes(binary)
    elif platform.machine() != "x86_64":
        raise ValueError("Unsupported Semgrep architecture")
    setup = src / "setup.py"
    text = setup.read_text()
    if text.count('"wcmatch~=8.3"') != 1 or text.count('version="1.79.0"') != 1:
        raise ValueError("Semgrep source changed")
    text = text.replace('"wcmatch~=8.3"', '"wcmatch==13.0.2"')
    text = text.replace('from wheel.bdist_wheel import', 'from setuptools.command.bdist_wheel import')
    setup.write_text(text.replace('version="1.79.0"', 'version="1.79.0+press.1"'))

if __name__ == "__main__":
    prepare(Path(__file__).resolve().parent, Path.cwd())
