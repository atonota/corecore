"""Brand test: no tracked file writes a brand value (decision 0024, section 5, AJA-4623).

The test knows no brand value. It takes the keys and the values from the one brand reader,
deploy/brand.py, and the retired names from retired-names.txt.

The rules of section 5:
1. The key list comes from the brand reader.
2. Every key has a check path in CHECKS. A key without one fails the test.
3. A name is searched with spaces, hyphens, underscores and joined together.
4. The first label of a domain is searched too, so a brand in a technical name is found.
5. The findings of today stand in brand-baseline.txt. The list only shrinks. A new finding fails.
6. The retired names come from retired-names.txt.
7. No test here expects the owner's value of a setting.
8. Needed exceptions stand in brand-exclusions.txt, each with its reason.
9. Historical records stay out of the scan through the same list.

The six address prefixes are checked by behavior in test_brand_prefixes.py.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
BRAND_ENV = BACKEND / "brand.env"
EXCLUSIONS = BACKEND / "brand-exclusions.txt"
# A full path to git keeps the calls free of a PATH lookup (Bandit B607).
GIT = shutil.which("git")
BASELINE = BACKEND / "brand-baseline.txt"
RETIRED = BACKEND / "retired-names.txt"

# How each brand key is checked (rule 2). "text" keys are searched in every tracked file.
# "behavior" keys are checked by test_brand_prefixes.py with a brand whose prefixes differ.
TEXT, BEHAVIOR = "text", "behavior"
CHECKS = {
    "PRODUCT_NAME": TEXT,
    "BRAND_DOMAIN": TEXT,
    "IDENTITY_DOMAIN": TEXT,
    "IDENTITY_LOGIN_PREFIX": BEHAVIOR,
    "IDENTITY_API_PREFIX": BEHAVIOR,
    "PLATFORM_PRESS_PREFIX": BEHAVIOR,
    "PLATFORM_TENANT_PREFIX": BEHAVIOR,
    "PLATFORM_SAMPLE_TENANT": BEHAVIOR,
    "PLATFORM_CI_PREFIX": BEHAVIOR,
}
DOMAIN_KEYS = ("BRAND_DOMAIN", "IDENTITY_DOMAIN")
JOINERS = (" ", "-", "_", "")
TEXT_EXCEPTION = "text:"


def brand_reader():
    name = "deploy_brand_reader"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, BACKEND / "deploy" / "brand.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def read_brand(path):
    """Read brand.env with the one brand reader, deploy/brand.py (rule 1)."""
    return brand_reader().load_brand(path)


def read_retired(path=RETIRED):
    """The retired names, one per line. Lines starting with # are notes."""
    names = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            names.append(line)
    if not names:
        raise ValueError(f"{path}: no retired name")
    return names


def spellings(name):
    """The name with its words joined by a space, a hyphen, an underscore and nothing (rule 3)."""
    words = [word for word in re.split(r"[\s_-]+", name.strip()) if word]
    return sorted({joiner.join(words) for joiner in JOINERS})


def full_values(values):
    """The text values as written, without the other spellings and first labels."""
    return [values[key] for key, check in CHECKS.items() if check == TEXT]


def search_terms(values):
    """Every text to search for, built from the values of the text keys (rules 3 and 4)."""
    terms = set()
    for key, check in CHECKS.items():
        if check != TEXT:
            continue
        terms.update(spellings(values[key]))
        if key in DOMAIN_KEYS:
            terms.update(spellings(values[key].split(".")[0]))
    return sorted(terms, key=lambda term: (-len(term), term))


def read_exclusions(path):
    """Return (entry, reason) pairs. Every line must carry a reason (rule 8)."""
    entries = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entry, sep, reason = line.partition("#")
        entry, reason = entry.strip(), reason.strip()
        if not sep or not reason:
            raise ValueError(f"{path}:{number}: neden yazılmamış: {line}")
        entries.append((entry, reason))
    return entries


def is_excluded(rel, entries):
    for entry, _ in entries:
        if entry.startswith(TEXT_EXCEPTION):
            continue
        if entry.endswith("/"):
            if rel.startswith(entry):
                return True
        elif rel == entry:
            return True
    return False


def text_exceptions(entries):
    """Texts that may stand anywhere, for example the repository address (rule 8)."""
    texts = [entry[len(TEXT_EXCEPTION):] for entry, _ in entries if entry.startswith(TEXT_EXCEPTION)]
    return [re.compile(re.escape(text), re.IGNORECASE) for text in texts]


def json_strings(node, pointer=""):
    """Yield exact JSON pointers and string values, including object keys."""
    if isinstance(node, str):
        yield pointer, node
    elif isinstance(node, dict):
        for key, child in node.items():
            child_pointer = pointer + "/" + key.replace("~", "~0").replace("/", "~1")
            yield child_pointer + " (key)", key
            yield from json_strings(child, child_pointer)
    elif isinstance(node, list):
        for index, child in enumerate(node):
            yield from json_strings(child, pointer + "/" + str(index))


def find_hits(root, files, terms, entries):
    """Report matching lines or JSON fields outside the exact exclusions."""
    regexes = [re.compile(re.escape(term), re.IGNORECASE) for term in terms]
    allowed = text_exceptions(entries)

    def matches(text):
        for pattern in allowed:
            text = pattern.sub(" ", text)
        return any(regex.search(text) for regex in regexes)

    hits = []
    for rel in files:
        if is_excluded(rel, entries):
            continue
        path = root / rel
        # A symlink points at a tracked file; the target is scanned on its own.
        if path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        fields = {entry.split("::", 1)[1] for entry, _ in entries if entry.startswith(rel + "::")}
        if fields:
            # Parse fields so a note never hides adjacent labels, even on one line.
            for pointer, field_text in json_strings(json.loads(text)):
                if pointer not in fields and matches(field_text):
                    hits.append(f"{rel}::{pointer}: {field_text[:160]}")
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if matches(line):
                hits.append(f"{rel}:{number}: {line.strip()[:160]}")
    return hits


def hit_path(hit):
    """The file of one finding, without its line number or JSON field."""
    rel = hit.split("::", 1)[0] if "::" in hit.split(": ", 1)[0] else hit.split(":", 1)[0]
    return rel


def count_hits(hits):
    return Counter(hit_path(hit) for hit in hits)


def read_baseline(text):
    """Read "count path" lines. The file holds the findings of the day the list began (rule 5)."""
    counts = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        count, _, rel = line.partition(" ")
        if not count.isdigit() or int(count) < 1 or not rel or rel in counts:
            raise ValueError(f"brand-baseline.txt:{number}: expected 'count path'")
        counts[rel] = int(count)
    return counts


def baseline_problems(found, baseline):
    """A new finding and a finding that is gone both fail: the list matches the tree exactly."""
    problems = []
    for rel in sorted(set(found) | set(baseline)):
        now, before = found.get(rel, 0), baseline.get(rel, 0)
        if now > before:
            problems.append(f"new brand finding: {rel} has {now}, the baseline allows {before}")
        elif now < before:
            problems.append(f"fixed finding: lower {rel} in brand-baseline.txt from {before} to {now}")
    return problems


def growth(current, previous):
    """Entries that grew against the target branch. The list may only shrink (rule 5)."""
    return sorted(rel for rel, count in current.items() if count > previous.get(rel, 0))


def missing_exclusions(root, files, entries):
    """Return the exclusion entries that match no tracked file."""
    missing = []
    for entry, _ in entries:
        if entry.startswith(TEXT_EXCEPTION):
            continue
        if "::" in entry:
            rel, pointer = entry.split("::", 1)
            found = rel in files and pointer in dict(json_strings(json.loads(
                (root / rel).read_text(encoding="utf-8")
            )))
        elif entry.endswith("/"):
            found = any(rel.startswith(entry) for rel in files)
        else:
            found = entry in files
        if not found:
            missing.append(entry)
    return missing


def tracked_files():
    if not GIT:
        raise RuntimeError("git was not found on PATH; the brand scan needs git to list tracked files.")
    top = subprocess.run(
        [GIT, "-C", str(BACKEND), "rev-parse", "--show-toplevel"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    out = subprocess.run(
        [GIT, "-C", top, "ls-files", "-z"],
        check=True, capture_output=True, text=True,
    ).stdout
    return Path(top), [f for f in out.split("\0") if f]


class BrandScannerTests(unittest.TestCase):
    """The scanner itself, on a small fake tree with fake values."""

    VALUES = {
        "PRODUCT_NAME": "Ornek Giris",
        "BRAND_DOMAIN": "ornek.test",
        "IDENTITY_DOMAIN": "kimlik-ornegi.test",
    }

    def scan(self, files, entries=()):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, text in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding="utf-8")
            return find_hits(root, sorted(files), search_terms(self.VALUES), list(entries))

    def test_product_name_outside_setting_fails(self):
        hits = self.scan({"app/view.py": "x = 1\ntitle = 'ORNEK giris'\n"})
        self.assertEqual(hits, ["app/view.py:2: title = 'ORNEK giris'"])

    def test_domain_outside_setting_fails(self):
        hits = self.scan({"deploy/a.env": "HOST=beta.Ornek.Test\n"})
        self.assertEqual(hits, ["deploy/a.env:1: HOST=beta.Ornek.Test"])

    def test_identity_domain_outside_setting_fails(self):
        hits = self.scan({"deploy/a.env": "HOST=login.Kimlik-Ornegi.test\n"})
        self.assertEqual(hits, ["deploy/a.env:1: HOST=login.Kimlik-Ornegi.test"])

    def test_every_spelling_of_a_name_fails(self):
        # Rule 3: a technical name with a hyphen, an underscore or no space carries the brand too.
        for text in ("import ornek_giris", "run('ornek-giris')", "OrnekGiris"):
            with self.subTest(text=text):
                self.assertEqual(len(self.scan({"app/x.py": text + "\n"})), 1)

    def test_first_label_of_a_domain_fails(self):
        # Rule 4: the first label of the identity domain is found inside a technical name.
        for text in ("kimlik-ornegi_theme", "KimlikOrnegi", "kimlik_ornegi"):
            with self.subTest(text=text):
                self.assertEqual(len(self.scan({"app/x.py": text + "\n"})), 1)

    def test_unrelated_text_passes(self):
        self.assertEqual(self.scan({"app/x.py": "orne giri\nkimlik\n"}), [])

    def test_excluded_file_and_folder_pass(self):
        files = {"brand.env": "PRODUCT_NAME=Ornek Giris\n", "docs/old/a.md": "Ornek Giris\n"}
        entries = [("brand.env", "kaynak"), ("docs/old/", "tarih")]
        self.assertEqual(self.scan(files, entries), [])

    def test_text_exception_hides_only_its_text(self):
        # Rule 8: a needed text, like a repository address, stands in the list with its reason.
        entries = [("text:github.com/ornek/ornek", "Depo adresi")]
        files = {"a.md": "https://github.com/ornek/ornek\n", "b.md": "github.com/ornek/ornek ornek\n"}
        self.assertEqual(self.scan(files, entries), ["b.md:1: github.com/ornek/ornek ornek"])

    def test_folder_entry_needs_trailing_slash(self):
        files = {"docs/older.md": "Ornek Giris\n"}
        self.assertEqual(len(self.scan(files, [("docs/old/", "tarih")])), 1)

    def test_symlink_is_not_counted_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.env").write_text("X=Ornek Giris\n", encoding="utf-8")
            (root / "b.env").symlink_to("a.env")
            hits = find_hits(root, ["a.env", "b.env"], search_terms(self.VALUES), [])
        self.assertEqual(hits, ["a.env:1: X=Ornek Giris"])

    def test_stale_exclusion_is_reported(self):
        entries = [("a.md", "x"), ("gone.md", "y"), ("dir/", "z"), ("nodir/", "w"), ("text:t", "v")]
        self.assertEqual(
            missing_exclusions(Path("."), ["a.md", "dir/b.md"], entries),
            ["gone.md", "nodir/"],
        )

    def test_exclusion_without_reason_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.txt"
            path.write_text("a.md\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                read_exclusions(path)

    def test_json_field_exclusion_preserves_adjacent_live_labels(self):
        board = {"update": {"note": "Ornek Giris"}, "epics": [{"title": "Ornek Giris"}],
                 "levels": [{"rule": "ornek.test"}]}
        entries = [("board.json::/update/note", "Historical note")]
        hits = self.scan({"board.json": json.dumps(board)}, entries)
        self.assertEqual(len(hits), 2)
        self.assertIn("/epics/0/title", hits[0])
        self.assertIn("/levels/0/rule", hits[1])
        self.assertEqual(count_hits(hits), {"board.json": 2})

    def test_json_field_exclusion_keeps_history_only(self):
        entries = [("board.json::/update/note", "Historical note")]
        self.assertEqual(self.scan({"board.json": '{"update":{"note":"Ornek Giris"}}'}, entries), [])

    def test_invalid_json_with_field_exclusions_fails(self):
        with self.assertRaises(ValueError):
            self.scan({"board.json": '{"update":'}, [("board.json::/update/note", "History")])

    def test_stale_json_field_exclusion_is_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "board.json").write_text('{"update":{"note":"History"}}', encoding="utf-8")
            entries = [("board.json::/update/note", "History"), ("board.json::/audit/note", "Missing")]
            self.assertEqual(missing_exclusions(root, ["board.json"], entries), ["board.json::/audit/note"])

    def test_brand_file_rejects_extra_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "brand.env"
            path.write_text("PRODUCT_NAME=A B\nBRAND_DOMAIN=a.test\nIDENTITY_DOMAIN=b.test\nEXTRA=1\n",
                            encoding="utf-8")
            with self.assertRaises(ValueError):
                read_brand(path)


class BaselineTests(unittest.TestCase):
    """Rule 5 on made-up counts."""

    def test_new_finding_fails(self):
        self.assertEqual(len(baseline_problems({"a.py": 2}, {"a.py": 1})), 1)
        self.assertEqual(len(baseline_problems({"b.py": 1}, {})), 1)

    def test_fixed_finding_must_leave_the_list(self):
        self.assertIn("lower", baseline_problems({}, {"a.py": 1})[0])
        self.assertIn("lower", baseline_problems({"a.py": 1}, {"a.py": 3})[0])

    def test_equal_counts_pass(self):
        self.assertEqual(baseline_problems({"a.py": 2}, {"a.py": 2}), [])

    def test_growth_against_the_target_is_found(self):
        self.assertEqual(growth({"a.py": 2, "b.py": 1, "c.py": 1}, {"a.py": 2, "b.py": 3}), ["c.py"])
        self.assertEqual(growth({"a.py": 3}, {"a.py": 2}), ["a.py"])

    def test_baseline_lines_are_checked(self):
        for text in ("x a.py\n", "0 a.py\n", "1\n", "1 a.py\n2 a.py\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                read_baseline(text)
        self.assertEqual(read_baseline("# note\n2 a b.md\n"), {"a b.md": 2})


class RetiredNameTests(unittest.TestCase):
    """Rule 6: the retired names come from retired-names.txt, never from this file."""

    @classmethod
    def setUpClass(cls):
        cls.names = read_retired()
        words = [name for name in cls.names if re.fullmatch(r"\w+", name)]
        cls.word = words[0] if words else None

    def legacy_match(self, document):
        # Unicode word characters except underscores are letters and numbers.
        pattern = "|".join(
            re.escape(name) if not re.fullmatch(r"\w+", name)
            else rf"(?<![^\W_]){re.escape(name)}(?![^\W_])"
            for name in self.names
        )
        return re.search(pattern, document, re.IGNORECASE)

    def test_the_list_names_a_single_word(self):
        self.assertIsNotNone(self.word, "retired-names.txt needs the retired single word name")

    def test_hyphenated_and_underscored_names_are_detected(self):
        word = self.word.capitalize()
        for text in (f"{word}-login", f"{word}-tabanlı", f"__{word}__", f"_{word}_", f"{word}_login"):
            with self.subTest(text=text):
                self.assertIsNotNone(self.legacy_match(text))

    def test_name_inside_an_alphanumeric_word_is_allowed(self):
        word = self.word.capitalize()
        for text in (f"ön{word}", f"{word}2"):
            with self.subTest(text=text):
                self.assertIsNone(self.legacy_match(text))

    def test_documented_theme_path_is_allowed(self):
        self.assertIsNone(self.legacy_match("`identity/keycloak/themes/identity/`"))

    def test_removed_theme_path_is_detected(self):
        self.assertIsNotNone(self.legacy_match(f"`identity/keycloak/themes/{self.word}/`"))

    def test_public_docs_do_not_use_a_retired_name(self):
        for filename in ("AGENTS.md", "README.md"):
            with self.subTest(filename=filename):
                document = (BACKEND / filename).read_text(encoding="utf-8")
                match = self.legacy_match(document)
                self.assertIsNone(match, f"Retired name found in {filename}: {match and match.group()}")

    def test_retired_names_with_parts_stay_only_in_historical_records(self):
        # A name with a space or a dot is a product name or a domain. It stands nowhere outside
        # the exclusions. The single word stays in technical names until the T parts rename them.
        root, files = tracked_files()
        entries = read_exclusions(EXCLUSIONS)
        terms = [name for name in self.names if not re.fullmatch(r"\w+", name)]
        hits = find_hits(root, files, terms, entries)
        self.assertEqual(hits, [], "A retired name is written outside the historical records.\n"
                         + "\n".join(hits))

    def test_generated_output_holds_no_retired_domain(self):
        # Every address the deployment writes comes from brand.env.
        sys.path.insert(0, str(BACKEND / "deploy"))
        import release

        domains = [name for name in self.names if "." in name]
        for name, settings in release.load_environments().items():
            text = release.environment_text(settings)
            for domain in domains:
                with self.subTest(environment=name, domain=domain):
                    self.assertNotIn(domain, text)
        with tempfile.TemporaryDirectory() as folder:
            release.pack_deploy(BACKEND / "deploy", folder, "a" * 40)
            for path in sorted(Path(folder).rglob("*")):
                if path.is_file():
                    text = path.read_text(encoding="utf-8")
                    for domain in domains:
                        with self.subTest(file=path.relative_to(folder).as_posix(), domain=domain):
                            self.assertNotIn(domain, text)


class RepositoryBrandTests(unittest.TestCase):
    """The real repository: the brand values live only in the brand files."""

    @classmethod
    def setUpClass(cls):
        cls.reader = brand_reader()
        cls.values = read_brand(BRAND_ENV)
        cls.entries = read_exclusions(EXCLUSIONS)
        cls.root, cls.files = tracked_files()

    def test_every_key_has_a_check_path(self):
        # Rules 1 and 2: a key the reader knows but CHECKS does not fails here.
        unchecked = sorted(set(self.reader.KEYS) - set(CHECKS))
        self.assertEqual(unchecked, [], "Brand keys without a check path: " + ", ".join(unchecked))
        self.assertEqual(sorted(set(CHECKS) - set(self.reader.KEYS)), [])

    def test_this_file_writes_no_brand_value(self):
        # Rule 6 and 7: the test reads the values; it never writes them.
        text = Path(__file__).read_text(encoding="utf-8")
        for term in search_terms(self.values) + read_retired():
            with self.subTest(term=term):
                self.assertIsNone(re.search(re.escape(term), text, re.IGNORECASE))

    def test_brand_files_are_excluded(self):
        for path in (BRAND_ENV, RETIRED, BASELINE, EXCLUSIONS):
            rel = path.relative_to(self.root).as_posix()
            with self.subTest(file=rel):
                self.assertTrue(is_excluded(rel, self.entries), f"{rel} listede yok")

    def test_every_exclusion_still_exists(self):
        missing = missing_exclusions(self.root, self.files, self.entries)
        self.assertEqual(missing, [], "Listedeki bu yollar artık yok: " + ", ".join(missing))

    def default_brand_only(self):
        # The baseline holds the findings of the default brand only (section 5).
        if os.environ.get("BRAND_DIR"):
            self.skipTest("BRAND_DIR names another brand; the baseline holds the default brand")

    def test_findings_match_the_baseline(self):
        self.default_brand_only()
        hits = find_hits(self.root, self.files, search_terms(self.values), self.entries)
        found = count_hits(hits)
        problems = baseline_problems(found, read_baseline(BASELINE.read_text(encoding="utf-8")))
        if problems:
            new = [hit for hit in hits if any(hit_path(hit) in p and "new" in p for p in problems)]
            self.fail(
                "Marka değeri taban listesiyle uyuşmuyor. Değeri marka ayarından okuyun. "
                "Düzelen bulguyu brand-baseline.txt listesinden düşürün.\n"
                + "\n".join(problems + new)
            )

    def test_baseline_only_shrinks_against_the_target_branch(self):
        self.default_brand_only()
        rel = BASELINE.relative_to(self.root).as_posix()
        target = os.environ.get("BRAND_BASELINE_REF", "origin/main")
        base = subprocess.run(["git", "-C", str(self.root), "merge-base", "HEAD", target],
                              capture_output=True, text=True)
        if base.returncode != 0:
            self.skipTest(f"{target} is not in this clone; the growth check needs it")
        previous = subprocess.run(["git", "-C", str(self.root), "show", f"{base.stdout.strip()}:{rel}"],
                                  capture_output=True, text=True)
        if previous.returncode != 0:
            self.skipTest(f"{rel} is new on this branch; there is no earlier list to compare")
        grown = growth(read_baseline(BASELINE.read_text(encoding="utf-8")), read_baseline(previous.stdout))
        self.assertEqual(grown, [], "brand-baseline.txt grew against the target branch: " + ", ".join(grown))

    def test_wrong_login_host_is_written_nowhere(self):
        # The login host lives under IDENTITY_DOMAIN. The form under the application domain would
        # appear if BRAND_DOMAIN changed before the identity domain was split off (AJA-4305).
        sys.path.insert(0, str(BACKEND / "deploy"))
        import release

        values = self.values
        login = values["IDENTITY_LOGIN_PREFIX"]
        wrong = f"{values['IDENTITY_API_PREFIX']}.{login}.{values['BRAND_DOMAIN']}"
        for name in self.files:
            path = self.root / name
            if path.is_symlink() or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            with self.subTest(file=name):
                self.assertNotIn(wrong, text)
        for name, settings in release.load_environments().items():
            with self.subTest(environment=name):
                self.assertNotIn(wrong, release.environment_text(settings))
                self.assertNotIn(f"{values['IDENTITY_API_PREFIX']}.{login}.", release.environment_text(settings))


if __name__ == "__main__":
    unittest.main()
