"""The product name and the brand domain come from one setting file (AJA-1053).

brand.env holds the two values. No other tracked file may write them out,
except the paths in brand-exclusions.txt. The test reads the values from
brand.env, so this file never writes them itself.

Technical names stay as they are and do not match: the package name uses an
underscore and the command name uses a hyphen, so neither equals the product name.

Design: AJA-1059 plan, section 3.
"""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
BRAND_ENV = BACKEND / "brand.env"
EXCLUSIONS = BACKEND / "brand-exclusions.txt"
KEYS = ("PRODUCT_NAME", "BRAND_DOMAIN", "IDENTITY_DOMAIN")
# A full path to git keeps the calls free of a PATH lookup (Bandit B607).
GIT = shutil.which("git")


def read_brand(path):
    """Read KEY=value lines. Values are not quoted and may hold spaces."""
    values = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise ValueError(f"{path}:{number}: KEY=value bekleniyor")
        values[key.strip()] = value.strip()
    if set(values) != set(KEYS):
        raise ValueError(f"{path}: anahtarlar {sorted(values)}, beklenen {sorted(KEYS)}")
    for key in KEYS:
        if not values[key]:
            raise ValueError(f"{path}: {key} boş")
    return values


def read_exclusions(path):
    """Return (path, reason) pairs. Every line must carry a reason."""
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
        if entry.endswith("/"):
            if rel.startswith(entry):
                return True
        elif rel == entry:
            return True
    return False


def patterns(values):
    return [re.compile(re.escape(values[key]), re.IGNORECASE) for key in KEYS]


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


def find_hits(root, files, values, entries):
    """Report matching lines or JSON fields outside the exact exclusions."""
    regexes = patterns(values)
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
                if pointer not in fields and any(r.search(field_text) for r in regexes):
                    hits.append(f"{rel}::{pointer}: {field_text[:160]}")
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if any(r.search(line) for r in regexes):
                hits.append(f"{rel}:{number}: {line.strip()[:160]}")
    return hits


def missing_exclusions(root, files, entries):
    """Return the exclusion entries that match no tracked file."""
    missing = []
    for entry, _ in entries:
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
        "IDENTITY_DOMAIN": "ornek-kimlik.test",
    }

    def scan(self, files, entries=()):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, text in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding="utf-8")
            return find_hits(root, sorted(files), self.VALUES, list(entries))

    def test_product_name_outside_setting_fails(self):
        hits = self.scan({"app/view.py": "x = 1\ntitle = 'ornek giris'\n"})
        self.assertEqual(hits, ["app/view.py:2: title = 'ornek giris'"])

    def test_domain_outside_setting_fails(self):
        hits = self.scan({"deploy/a.env": "HOST=beta.Ornek.Test\n"})
        self.assertEqual(hits, ["deploy/a.env:1: HOST=beta.Ornek.Test"])

    def test_identity_domain_outside_setting_fails(self):
        # The identity hosts come from IDENTITY_DOMAIN in brand.env (AJA-4396).
        hits = self.scan({"deploy/a.env": "HOST=login.Ornek-Kimlik.test\n"})
        self.assertEqual(hits, ["deploy/a.env:1: HOST=login.Ornek-Kimlik.test"])

    def test_technical_names_pass(self):
        hits = self.scan({"app/x.py": "import ornek_giris\nrun('ornek-giris')\nornektest\n"})
        self.assertEqual(hits, [])

    def test_excluded_file_and_folder_pass(self):
        files = {"brand.env": "PRODUCT_NAME=Ornek Giris\n", "docs/old/a.md": "Ornek Giris\n"}
        entries = [("brand.env", "kaynak"), ("docs/old/", "tarih")]
        self.assertEqual(self.scan(files, entries), [])

    def test_folder_entry_needs_trailing_slash(self):
        files = {"docs/older.md": "Ornek Giris\n"}
        self.assertEqual(len(self.scan(files, [("docs/old/", "tarih")])), 1)

    def test_symlink_is_not_counted_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.env").write_text("X=Ornek Giris\n", encoding="utf-8")
            (root / "b.env").symlink_to("a.env")
            hits = find_hits(root, ["a.env", "b.env"], self.VALUES, [])
        self.assertEqual(hits, ["a.env:1: X=Ornek Giris"])

    def test_stale_exclusion_is_reported(self):
        entries = [("a.md", "x"), ("gone.md", "y"), ("dir/", "z"), ("nodir/", "w")]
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
            path.write_text("PRODUCT_NAME=A B\nBRAND_DOMAIN=a.test\nEXTRA=1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                read_brand(path)


class DocumentationBrandTests(unittest.TestCase):
    @staticmethod
    def legacy_brand_match(document):
        # Unicode word characters except underscores are letters and numbers.
        legacy_brand = re.compile(
            r"atonota[.]net|(?<![^\W_])atonota(?![^\W_])", re.IGNORECASE
        )
        return legacy_brand.search(document)

    def test_hyphenated_legacy_brand_is_detected(self):
        for text in ("Atonota-login", "Atonota-tabanlı"):
            with self.subTest(text=text):
                self.assertIsNotNone(self.legacy_brand_match(text))

    def test_underscored_legacy_brand_is_detected(self):
        for text in ("__Atonota__", "_Atonota_", "Atonota_login"):
            with self.subTest(text=text):
                self.assertIsNotNone(self.legacy_brand_match(text))

    def test_legacy_brand_inside_alphanumeric_word_is_allowed(self):
        for text in ("önAtonota", "Atonota2"):
            with self.subTest(text=text):
                self.assertIsNone(self.legacy_brand_match(text))

    def test_documented_theme_path_is_allowed(self):
        self.assertIsNone(self.legacy_brand_match("`identity/keycloak/themes/identity/`"))

    def test_removed_theme_path_is_detected(self):
        self.assertIsNotNone(self.legacy_brand_match("`identity/keycloak/themes/atonota/`"))

    def test_public_docs_do_not_use_legacy_brand(self):
        for filename in ("AGENTS.md", "README.md"):
            with self.subTest(filename=filename):
                document = (BACKEND / filename).read_text(encoding="utf-8")
                match = self.legacy_brand_match(document)
                self.assertIsNone(match, f"Legacy brand found in {filename}: {match and match.group()}")


class RepositoryBrandTests(unittest.TestCase):
    """The real repository: the two values live only in the setting file."""

    @classmethod
    def setUpClass(cls):
        cls.values = read_brand(BRAND_ENV)
        cls.entries = read_exclusions(EXCLUSIONS)
        cls.root, cls.files = tracked_files()

    def test_setting_file_is_excluded(self):
        rel = BRAND_ENV.relative_to(self.root).as_posix()
        self.assertTrue(is_excluded(rel, self.entries), f"{rel} listede yok")

    def test_every_exclusion_still_exists(self):
        missing = missing_exclusions(self.root, self.files, self.entries)
        self.assertEqual(missing, [], "Listedeki bu yollar artık yok: " + ", ".join(missing))

    def test_no_hardcoded_brand(self):
        hits = find_hits(self.root, self.files, self.values, self.entries)
        if hits:
            self.fail(
                f"Ürün adı ya da alan adı ayar dışında {len(hits)} satırda yazılı. "
                "Değeri brand.env dosyasından okuyun ya da yolu "
                "brand-exclusions.txt listesine nedeniyle ekleyin.\n"
                + "\n".join(hits)
            )


# The values are built from parts. A literal would itself match the scan.
EXPECTED_PRODUCT_NAME = " ".join(("idp", "pass"))
EXPECTED_BRAND_DOMAIN = ".".join(("corecore", "dev"))
OLD_BRAND_DOMAIN = ".".join(("atonota", "net"))
WRONG_LOGIN_HOST = ".".join(("api", "login", "corecore", "dev"))
EXPECTED_IDENTITY_DOMAIN = ".".join(("idpass", "dev"))
OLD_PRODUCT_NAME = " ".join(("AtonotA", "Login"))


class ProductNameDecisionTests(unittest.TestCase):
    """The owner's brand decision (AJA-4292) sets a new product name."""

    @classmethod
    def setUpClass(cls):
        cls.values = read_brand(BRAND_ENV)
        cls.entries = read_exclusions(EXCLUSIONS)
        cls.root, cls.files = tracked_files()

    def test_product_name_is_idp_pass(self):
        self.assertEqual(self.values["PRODUCT_NAME"], EXPECTED_PRODUCT_NAME)

    def test_brand_domain_is_corecore(self):
        # The owner's domain decision for the application (AJA-4446, AJA-6699).
        self.assertEqual(self.values["BRAND_DOMAIN"], EXPECTED_BRAND_DOMAIN)

    def test_generated_brand_output_holds_no_old_domain(self):
        # Every address the deployment writes comes from brand.env. Historical records are not
        # generated output; brand-exclusions.txt lists them.
        import sys

        sys.path.insert(0, str(BACKEND / "deploy"))
        import release

        for name, settings in release.load_environments().items():
            with self.subTest(environment=name):
                self.assertNotIn(OLD_BRAND_DOMAIN, release.environment_text(settings))
        with tempfile.TemporaryDirectory() as folder:
            release.pack_deploy(BACKEND / "deploy", folder, "a" * 40)
            for path in sorted(Path(folder).rglob("*")):
                if path.is_file():
                    with self.subTest(file=path.relative_to(folder).as_posix()):
                        self.assertNotIn(OLD_BRAND_DOMAIN, path.read_text(encoding="utf-8"))

    def test_old_domain_stays_only_in_historical_records(self):
        old = {key: OLD_BRAND_DOMAIN for key in KEYS}
        hits = find_hits(self.root, self.files, old, self.entries)
        self.assertEqual(hits, [], "Eski alan adı tarihsel kayıt dışında yazılı.")

    def test_wrong_login_host_is_written_nowhere(self):
        # The login host lives under IDENTITY_DOMAIN. The form under the application domain would
        # appear if BRAND_DOMAIN changed before the identity domain was split off (AJA-4305).
        import sys

        sys.path.insert(0, str(BACKEND / "deploy"))
        import release

        for name in self.files:
            path = self.root / name
            if path.is_symlink() or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            with self.subTest(file=name):
                self.assertNotIn(WRONG_LOGIN_HOST, text)
        for name, settings in release.load_environments().items():
            with self.subTest(environment=name):
                self.assertNotIn(WRONG_LOGIN_HOST, release.environment_text(settings))
                self.assertNotIn("api.login.", release.environment_text(settings))

    def test_identity_domain_is_idpass(self):
        # The owner's domain decision for the identity product (AJA-4305, AJA-4396).
        self.assertEqual(self.values["IDENTITY_DOMAIN"], EXPECTED_IDENTITY_DOMAIN)

    def test_old_product_name_is_gone(self):
        old = {key: OLD_PRODUCT_NAME for key in KEYS}
        hits = find_hits(self.root, self.files, old, self.entries)
        if hits:
            self.fail(
                f"Eski ürün adı {len(hits)} satırda yazılı. "
                "Adı brand.env dosyasından okuyun.\n" + "\n".join(hits)
            )


if __name__ == "__main__":
    unittest.main()
