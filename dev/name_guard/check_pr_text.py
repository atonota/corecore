"""Name guard for pull request titles and commit messages (white label, owner's order of 1 December 2026).

The names of the software, vendors and hosts the product runs on must not appear in a pull request
title or in the messages of the pull request's own commits. The repository is public, so this file
does not list the names. hashes.json holds only SHA-256 hashes of the lowercase terms and their
variants (joined, hyphen, underscore, dot and space forms). The clear list stays outside the repository.

The guard splits the text into words. Hyphens, underscores, dots, slashes and apostrophes split words
too. It hashes every word and every run of two or three neighbouring words joined in each variant form.
A matching hash fails the check. The message names the family label only, never the word.

Only the commits in base..head are read. Older history is not scanned and is never rewritten.

    python -I dev/name_guard/check_pr_text.py --title-env PR_TITLE --base BASE_SHA --head HEAD_SHA
    python -I dev/name_guard/check_pr_text.py hash WORD...
    python -I dev/name_guard/check_pr_text.py build --terms CLEAR_LIST.json [--out hashes.json]
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HASHES = Path(__file__).resolve().parent / "hashes.json"

# Family keys of the clear list -> labels printed in findings. The labels hold no listed name.
LABELS = {
    "F1": "F1 çatı adı",
    "F2": "F2 ERP ürünü",
    "F3": "F3 kiracı aracı",
    "F4": "F4 barındırma sağlayıcısı",
    "F5": "F5 kimlik ürünü",
    "F6": "F6 diğer altyapı adı",
    "F6-ai": "F6 yapay zekâ sağlayıcısı",
}

SEPARATORS = ("", " ", "-", "_", ".")
MAX_WORDS = 3
WORD = re.compile(r"[^\W_]+")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def words(text: str) -> list:
    return WORD.findall(text.lower())


def variants(term: str) -> list:
    """All written forms of a term: its words joined by nothing, a space, a hyphen, an underscore or a dot."""
    parts = words(term)
    return sorted({sep.join(parts) for sep in SEPARATORS}) if parts else []


def load_families(path: Path) -> list:
    hash_list = json.loads(Path(path).read_text(encoding="utf-8"))
    return [(label, frozenset(family["hashes"])) for label, family in hash_list["families"].items()]


def scan_text(text: str, families: list) -> list:
    """Return the labels of the families found in the text, in list order, each once."""
    parts = words(text)
    seen = set()
    for size in range(1, MAX_WORDS + 1):
        for start in range(len(parts) - size + 1):
            window = parts[start:start + size]
            for sep in SEPARATORS if size > 1 else ("",):
                seen.add(sha(sep.join(window)))
    return [label for label, hashes in families if hashes & seen]


def pr_commits(repo: str, base: str, head: str) -> list:
    def git(*args: str) -> str:
        command = ["git", "-C", repo, *args]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout

    shas = git("rev-list", "--reverse", f"{base}..{head}").split()
    return [(commit, git("show", "-s", "--format=%B", commit)) for commit in shas]


def build(terms_path: Path, out: Path) -> int:
    terms = json.loads(Path(terms_path).read_text(encoding="utf-8"))
    families = {}
    for key, values in terms.items():
        groups = values.items() if key == "_phrases" else [(key, values)]
        for family, items in groups:
            label = LABELS[family]
            bucket = families.setdefault(label, set())
            for term in items:
                bucket.update(sha(form) for form in variants(term))
    ordered = {label: {"hashes": sorted(families[label])} for label in LABELS.values() if label in families}
    out.write_text(json.dumps({"families": ordered}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{out}: {sum(len(v['hashes']) for v in ordered.values())} hashes in {len(ordered)} families.")
    return 0


def main(argv: list) -> int:
    if argv[:1] == ["hash"]:
        for term in argv[1:]:
            for form in variants(term):
                print(f"{sha(form)}  {form}")
        return 0
    if argv[:1] == ["build"]:
        parser = argparse.ArgumentParser(prog="check_pr_text.py build")
        parser.add_argument("--terms", required=True, type=Path)
        parser.add_argument("--out", type=Path, default=HASHES)
        args = parser.parse_args(argv[1:])
        return build(args.terms, args.out)

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hashes", type=Path, default=HASHES)
    parser.add_argument("--title-env", help="Name of the environment variable that holds the PR title.")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--base")
    parser.add_argument("--head")
    args = parser.parse_args(argv)
    if bool(args.base) != bool(args.head):
        parser.error("--base and --head go together")

    families = load_families(args.hashes)
    problems = []
    if args.title_env:
        for label in scan_text(os.environ.get(args.title_env, ""), families):
            problems.append(f"PR başlığı: {label} bulundu.")
    commits = pr_commits(args.repo, args.base, args.head) if args.base else []
    for commit, message in commits:
        for label in scan_text(message, families):
            problems.append(f"Commit {commit[:12]}: {label} bulundu.")

    if problems:
        for line in problems:
            print(line, file=sys.stderr)
        print(
            "Yasak altyapı adı bulundu. Adı başlıktan ya da commit mesajından çıkarın. "
            "Yerine kategori adı yazın. Örneğin ERP ya da kimlik yönetimi yazın.",
            file=sys.stderr,
        )
        return 1
    title = "başlık ve " if args.title_env else ""
    print(f"Ad denetimi: {title}{len(commits)} commit temiz.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
