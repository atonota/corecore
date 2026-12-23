"""Build Press's CLI with a fixed glob library. Never modify a running installation."""
import hashlib
import platform
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

SOURCE = "45/61/9ee9e601ddc9f9073708d4e6886d0c7021b59b3180b6cb53c0bd01b393d9/semgrep-1.79.0.tar.gz"
ARM = (
    "fd/84/3b6afc829f54b331f47d55c565096ef74a98d96d794612d2e5330062d373/"
    "semgrep-1.79.0-cp38.cp39.cp310.cp311.py37.py38.py39.py310.py311-none-musllinux_1_0_aarch64.manylinux2014_aarch64.whl"
)


def fetch(path, lock, folder):
    target = folder / Path(path).name
    with urllib.request.urlopen("https://files.pythonhosted.org/packages/" + path, timeout=90) as response:
        payload = response.read()
    if "--hash=sha256:" + hashlib.sha256(payload).hexdigest() not in lock:
        raise ValueError("Semgrep source does not match the lock")
    target.write_bytes(payload)
    return target


def build(inputs, output, folder):
    lock = (inputs / "press-requirements.lock.txt").read_text()
    hashes = lock.split("\nsemgrep==1.79.0 ", 1)[1].split("\n")
    allowed = []
    for line in hashes[1:]:
        if not line.startswith("    --hash="):
            break
        allowed.append(line.strip().rstrip(chr(92)).strip())
    with tarfile.open(fetch(SOURCE, allowed, folder)) as archive:
        archive.extractall(folder, filter="data")
    src = folder / "semgrep-1.79.0"
    # Upstream ships an x86_64 executable in the source distribution.
    if platform.machine() == "aarch64":
        with zipfile.ZipFile(fetch(ARM, allowed, folder)) as wheel:
            binary = wheel.read("semgrep-1.79.0.data/purelib/semgrep/bin/semgrep-core")
        (src / "src/semgrep/bin/semgrep-core").write_bytes(binary)
    elif platform.machine() != "x86_64":
        raise ValueError("Unsupported Semgrep architecture")
    setup = src / "setup.py"
    text = setup.read_text()
    if text.count('"wcmatch~=8.3"') != 1 or text.count('version="1.79.0"') != 1:
        raise ValueError("Semgrep source changed")
    text = text.replace('"wcmatch~=8.3"', '"wcmatch==13.0.2"')
    setup.write_text(text.replace('version="1.79.0"', 'version="1.79.0+press.1"'))
    subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-build-isolation", "--no-deps",
                    "--no-index", "--wheel-dir", str(output), str(src)], check=True)


if __name__ == "__main__":
    with TemporaryDirectory() as scratch:
        build(Path(__file__).resolve().parent, Path(sys.argv[1]).resolve(), Path(scratch))
