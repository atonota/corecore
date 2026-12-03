"""The command list of the operations bot keeps its rules (AJA-6802, plan AJA-6767 sections 7 and 13).

deploy/jenkins/commands.yaml lists the Jenkins jobs a chat command may start.
deploy/jenkins/commands.schema.json describes the shape of that file.
deploy/jenkins/reasons.json is the closed list of failure reasons.
deploy/jenkins/command_list.py checks the rules a schema cannot express.

The expected values below come from the plan, not from the files under test.
Each rule has one broken list, and the broken list must not pass.

This suite needs PyYAML and jsonschema. It runs in the "contract" job of ci.yml:
    python3.14 -B -m unittest discover -s deploy/jenkins/tests -v
"""

import copy
import json
import re
import sys
import time
import unittest
from pathlib import Path

import jsonschema
import yaml

JENKINS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(JENKINS))

import command_list  # noqa: E402

COMMANDS_FILE = JENKINS / "commands.yaml"
SCHEMA_FILE = JENKINS / "commands.schema.json"
REASONS_FILE = JENKINS / "reasons.json"
MODULE_FILE = JENKINS / "command_list.py"

# Plan section 13, the reason list: 14 codes, each with one fixed sentence.
PLAN_REASONS = {
    "request_invalid": "istek geçersiz",
    "not_confirmed": "onay yok ya da onayın süresi doldu",
    "busy": "bu ortamda başka bir iş sürüyor",
    "source_unhealthy": "kaynak ortam sağlıklı değil",
    "checks_failed": "kaynak commit'in denetimleri geçmedi",
    "preview_changed": "sürüm onaydan sonra değişti",
    "candidate_mismatch": "Press istenen sürümü kurmadı",
    "build_failed": "derleme başarısız oldu",
    "site_update_failed": "site güncellenemedi",
    "identity_failed": "giriş ürünü güncellenemedi",
    "health_failed": "sağlık denetimi geçmedi",
    "signature_invalid": "sürüm kaydının imzası tutmadı",
    "record_failed": "etiket yazılamadı",
    "timeout": "iş süre sınırını aştı",
}

# Plan section 7, the format example.
PLAN_COMMANDS = {
    "promote": {
        "job": "corecore-ops/{TARGET}/promote",
        "risk": "change",
        "fixed": "/tasi {SOURCE} {TARGET}",
        "confirm": {"when_param": "TARGET", "in": ["prod"]},
    },
    "rollback": {
        "job": "corecore-ops/{ENV}/rollback",
        "risk": "rollback",
        "fixed": "/gerial {ENV} {TO}",
        "confirm": "always",
    },
}

# A harmless new command, as in acceptance step H-2 of the plan.
HELLO = {
    "id": "hello",
    "job": "corecore-ops/hello",
    "risk": "read",
    "fixed": "/merhaba",
    "examples": ["jenkins merhaba desin"],
    "params": {},
    "confirm": "never",
    "say": {
        "understood": "Anladığım: deneme işi koşacak.",
        "started": "Deneme işi başladı.",
        "done": "Deneme işi bitti.",
        "failed": "Deneme işi bitmedi. Neden: {reason}.",
    },
}


class UniqueKeyLoader(yaml.SafeLoader):
    """A YAML loader that refuses a mapping with the same key twice."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key: {key!r}", key_node.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def parse_yaml(text):
    loader = UniqueKeyLoader(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def load_commands():
    return parse_yaml(COMMANDS_FILE.read_text(encoding="utf-8"))


def load_schema():
    return json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))


def load_reasons():
    return command_list.load_reasons(REASONS_FILE)


def schema_errors(listing):
    validator = jsonschema.Draft202012Validator(load_schema())
    return [f"schema: {error.message}" for error in validator.iter_errors(listing)]


def problems(listing):
    """Every finding of the list test: the schema first, then the rules."""
    return schema_errors(listing) + command_list.check_command_list(listing)


def command(listing, command_id):
    return next(entry for entry in listing["commands"] if entry["id"] == command_id)


class CommandListFileTests(unittest.TestCase):
    def setUp(self):
        self.listing = load_commands()

    def test_schema_is_a_valid_schema(self):
        jsonschema.Draft202012Validator.check_schema(load_schema())

    def test_list_passes_schema_and_rules(self):
        self.assertEqual(problems(self.listing), [])

    def test_list_holds_promote_and_rollback(self):
        ids = [entry["id"] for entry in self.listing["commands"]]
        self.assertEqual(sorted(ids), sorted(PLAN_COMMANDS))

    def test_each_command_matches_the_plan(self):
        for command_id, expected in PLAN_COMMANDS.items():
            entry = command(self.listing, command_id)
            for field, candidate in expected.items():
                with self.subTest(command=command_id, field=field):
                    self.assertEqual(entry[field], candidate)

    def test_each_command_has_confirm_and_fixed(self):
        for entry in self.listing["commands"]:
            with self.subTest(command=entry["id"]):
                self.assertIn("confirm", entry)
                self.assertRegex(entry["fixed"], r"^/[a-z]")

    def test_promote_parameters_match_the_plan(self):
        params = command(self.listing, "promote")["params"]
        self.assertEqual(params["SOURCE"], {"type": "enum", "values": ["alpha", "beta", "rc"]})
        self.assertEqual(params["TARGET"], {"type": "enum", "values": ["beta", "rc", "prod"]})
        self.assertEqual(
            params["SCOPE"], {"type": "enum", "values": ["canary", "all"], "default": "all"}
        )

    def test_rollback_parameters_match_the_plan(self):
        params = command(self.listing, "rollback")["params"]
        self.assertEqual(params["ENV"], {"type": "enum", "values": ["beta", "rc", "prod"]})
        self.assertEqual(params["TO"]["type"], "pattern")
        self.assertEqual(params["TO"]["default"], "previous")

    def test_rollback_warns_about_the_database(self):
        self.assertEqual(
            command(self.listing, "rollback")["warning"],
            "Yalnız kod geri döner. Veritabanı değişikliği geri dönmez.",
        )

    def test_rollback_target_accepts_only_previous_or_a_tag(self):
        pattern = command(self.listing, "rollback")["params"]["TO"]
        for candidate in ("previous", "rc/2026-12-01.2", "prod/2026-12-03.11"):
            with self.subTest(candidate=candidate):
                self.assertTrue(command_list.value_allowed(pattern, candidate))
        for candidate in ("", "alpha/2026-12-01.2", "rc/2026-12-01", "previous\n", "rc/../x", "$(id)"):
            with self.subTest(candidate=candidate):
                self.assertFalse(command_list.value_allowed(pattern, candidate))


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.listing = load_commands()

    def test_promote_asks_only_for_prod(self):
        promote = command(self.listing, "promote")
        self.assertFalse(
            command_list.confirm_required(promote, {"SOURCE": "alpha", "TARGET": "beta"})
        )
        self.assertFalse(
            command_list.confirm_required(promote, {"SOURCE": "beta", "TARGET": "rc"})
        )
        self.assertTrue(
            command_list.confirm_required(promote, {"SOURCE": "rc", "TARGET": "prod"})
        )

    def test_rollback_always_asks(self):
        rollback = command(self.listing, "rollback")
        for env in ("beta", "rc", "prod"):
            with self.subTest(env=env):
                self.assertTrue(command_list.confirm_required(rollback, {"ENV": env}))

    def test_fixed_rule_holds_when_the_list_says_never(self):
        # Plan section 7, the fixed rules outside the list (SB-31): a wrong list cannot
        # remove the confirmation for prod or for a rollback.
        promote = copy.deepcopy(command(self.listing, "promote"))
        promote["confirm"] = "never"
        self.assertTrue(
            command_list.confirm_required(promote, {"SOURCE": "rc", "TARGET": "prod"})
        )
        rollback = copy.deepcopy(command(self.listing, "rollback"))
        rollback["confirm"] = "never"
        self.assertTrue(command_list.confirm_required(rollback, {"ENV": "beta"}))


def broken_rollback_confirm(listing):
    command(listing, "rollback")["confirm"] = "never"


def broken_rollback_confirm_by_param(listing):
    command(listing, "rollback")["confirm"] = {"when_param": "ENV", "in": ["prod"]}


def broken_prod_without_confirm(listing):
    command(listing, "promote")["confirm"] = "never"


def broken_prod_confirm_other_value(listing):
    command(listing, "promote")["confirm"] = {"when_param": "TARGET", "in": ["rc"]}


def broken_prod_confirm_other_param(listing):
    promote = command(listing, "promote")
    promote["params"]["SOURCE"]["values"].append("prod")


def broken_prod_by_pattern(listing):
    promote = command(listing, "promote")
    promote["params"]["TARGET"] = {"type": "pattern", "pattern": "^(beta|rc|prod)$"}
    promote["job"] = "corecore-ops/promote"
    promote["confirm"] = "never"


def broken_job_outside_folder(listing):
    command(listing, "promote")["job"] = "other-folder/{TARGET}/promote"


def broken_job_parent_path(listing):
    command(listing, "promote")["job"] = "corecore-ops/../{TARGET}/promote"


def broken_job_absolute(listing):
    command(listing, "promote")["job"] = "/corecore-ops/{TARGET}/promote"


def broken_job_empty_segment(listing):
    command(listing, "promote")["job"] = "corecore-ops//promote"


def broken_job_unknown_param(listing):
    command(listing, "promote")["job"] = "corecore-ops/{PLACE}/promote"


def broken_job_pattern_param(listing):
    command(listing, "rollback")["job"] = "corecore-ops/{TO}/rollback"


def broken_job_enum_value_with_path(listing):
    command(listing, "promote")["params"]["TARGET"]["values"].append("../prod")


def broken_free_text_param(listing):
    command(listing, "promote")["params"]["NOTE"] = {"type": "text", "default": "x"}


def broken_string_param(listing):
    command(listing, "promote")["params"]["NOTE"] = {"type": "string"}


def broken_pattern_without_start(listing):
    command(listing, "rollback")["params"]["TO"]["pattern"] = "(previous|rc/[0-9]+)$"


def broken_pattern_without_end(listing):
    command(listing, "rollback")["params"]["TO"]["pattern"] = "^(previous|rc/[0-9]+)"


def broken_pattern_escaped_end(listing):
    command(listing, "rollback")["params"]["TO"]["pattern"] = "^previous\\$"


def broken_pattern_open_alternative(listing):
    # "^previous|rc$" binds only one side of each alternative.
    command(listing, "rollback")["params"]["TO"]["pattern"] = "^previous|rc$"


def broken_pattern_any_text(listing):
    command(listing, "rollback")["params"]["TO"]["pattern"] = "^.*$"


def broken_pattern_does_not_compile(listing):
    command(listing, "rollback")["params"]["TO"]["pattern"] = "^(previous$"


def pattern_breaker(name, pattern):
    def breaker(listing):
        command(listing, "rollback")["params"]["TO"]["pattern"] = pattern

    breaker.__name__ = f"broken_pattern_{name}"
    return breaker


# Each of these passed the first check, which tried only short sample texts (AJA-6841).
FREE_TEXT_PATTERNS = {
    "any_seven": "^.{7,}$",
    "any_eight_with_line_end": "^[\\s\\S]{8,}$",
    "all_but_one": "^[^x]{7,}$",
    "words_with_spaces": "^[a-z ]{8,}$",
    "any_text_in_a_branch": "^(previous|.{9,})$",
    "dots": "^[a-z.]+$",
}
SLOW_PATTERN = "^(a+)+$"
FINDING_BREAKERS = [
    pattern_breaker(name, pattern) for name, pattern in FREE_TEXT_PATTERNS.items()
] + [pattern_breaker("repeated_repeat", SLOW_PATTERN)]

# {low} is the least number of characters the pattern asks for.
OPEN_TEMPLATES = (
    "^.{{{low},}}$",
    "^[\\s\\S]{{{low},}}$",
    "^[^x]{{{low},}}$",
    "^[a-z ]{{{low},}}$",
    "^(previous|.{{{low},}})$",
    "^\\S{{{low},}}$",
    "^\\D{{{low},}}$",
    "^\\W{{{low},}}$",
    "^[ -~]{{{low},}}$",
    "^[\\x00-\\uffff]{{{low},}}$",
    "^(?s:.){{{low},}}$",
    "^(.|\\n){{{low},}}$",
)

UNSAFE_PATTERNS = (
    "^[a-z.]+$",
    "^[a-z/.]+$",
    "^[a-z]+\\.\\.[a-z]+$",
    "^[a-z]+\\.{2}[a-z]+$",
    "^(a|\\.)(b|\\.)$",
    "^a\\.b?\\.c$",
    "^-[a-z]{7,}$",
    "^-?[a-z]{7,}$",
    "^[a-z-]{7,}$",
    "^(a+)+$",
    "^(a*)*$",
    "^(a+){2,}$",
    "^(a|a)+$",
    "^(a|ab)*c$",
    "^([a-z]+)*$",
    "^a{1,100000}$",
    "^a{3,2}$",
    "^a+?$",
    "^a++$",
    "^a*$",
    "^(a|)$",
    "^\\w+$",
    "^\\d+$",
    "^\\s+$",
    "^[a-z;]+$",
    "^[a-z|&]+$",
    "^[a-z$]+$",
    "^[a-z{}]+$",
    "^[a-z\\\\]+$",
    "^[a-z'\"]+$",
    "^[a-z`]+$",
    "^[a-z*?]+$",
    "^[a-z=,]+$",
    "^[A-z]+$",
    "^[a-Z]+$",
    "^[+--]+$",
    "^[]a]+$",
    "^[a-z\\n]+$",
    "^a b$",
    "^a\\ b$",
    "^a\tb$",
    "^a^b$",
    "^a$b$",
    "^(?i:abc)$",
    "^(?=a)a$",
    "^(?P<n>a)$",
    "^(a)\\1$",
    "^(a$",
    "^a)$",
    "^[a-z$",
    "^a{2$",
    "^+a$",
    "^ş+$",
    "^" + "a" * 400 + "$",
)

SAFE_PATTERNS = (
    "^(previous|(beta|rc|prod)/[0-9]{4}-[0-9]{2}-[0-9]{2}\\.[0-9]+)$",
    "^[a-z][a-z0-9-]*$",
    "^v[0-9]+\\.[0-9]+\\.[0-9]+$",
    "^(beta|rc)/[0-9]{4}$",
    "^(?:a|b)?c$",
    "^[a-z0-9_]{1,40}$",
    "^[A-Z][A-Za-z0-9]{0,20}(/[a-z0-9]+)?$",
    "^a\\-b$",
    "^[a-z][a-z0-9.]$",
    "^[0-9]+(\\.[0-9]+)?$",
)

SAMPLE_TEXTS = (
    "", "previous", "rc/2026-12-01.2", "prod/2026-12-03.11", "alpha/2026-12-01.2", "rc/2026-12-01",
    "previous\n", "rc/../x", "$(id)", "a", "ab", "c", "ac", "bc", "abc", "v1.2.3", "v1.2", "v1..2",
    "beta/2026", "rc/20261", "a-b", "a_b", "a.b", "a.", "..", "-a", "A", "Ab9/x1", "Ab9/", "1", "1.5",
    "1.", "1.5.2", "abc_123", "a b", "a/b", "ş", "a\tb", "x" * 40, "x" * 41,
)


def broken_default_outside_values(listing):
    command(listing, "promote")["params"]["SCOPE"]["default"] = "half"


def broken_default_outside_pattern(listing):
    command(listing, "rollback")["params"]["TO"]["default"] = "latest"


def broken_fixed_same_word(listing):
    command(listing, "rollback")["fixed"] = "/tasi {ENV} {TO}"


def broken_fixed_same_word_other_case(listing):
    command(listing, "rollback")["fixed"] = "/TASI {ENV} {TO}"


def broken_fixed_bot_word(listing):
    command(listing, "rollback")["fixed"] = "/onay {ENV} {TO}"


def broken_fixed_unknown_param(listing):
    command(listing, "promote")["fixed"] = "/tasi {SOURCE} {PLACE}"


def broken_fixed_misses_required_param(listing):
    command(listing, "promote")["fixed"] = "/tasi {SOURCE}"


def broken_fixed_optional_before_required(listing):
    command(listing, "rollback")["fixed"] = "/gerial {TO} {ENV}"


def broken_fixed_repeats_param(listing):
    command(listing, "promote")["fixed"] = "/tasi {SOURCE} {TARGET} {TARGET}"


def broken_say_unknown_name(listing):
    command(listing, "promote")["say"]["started"] = "{ENV} taşıması başladı."


def broken_say_other_command_param(listing):
    command(listing, "rollback")["say"]["done"] = "{TARGET} geri alındı."


def broken_say_reason_in_done(listing):
    command(listing, "promote")["say"]["done"] = "{TARGET} güncellendi. {reason}"


def broken_say_reason_in_understood(listing):
    command(listing, "promote")["say"]["understood"] = "Anladığım: {reason}"


def broken_say_open_brace(listing):
    command(listing, "promote")["say"]["started"] = "{TARGET taşıması başladı."


def broken_say_missing_kind(listing):
    del command(listing, "promote")["say"]["failed"]


def broken_duplicate_id(listing):
    listing["commands"].append(copy.deepcopy(command(listing, "promote")))
    listing["commands"][-1]["fixed"] = "/kopya {SOURCE} {TARGET}"


def broken_unknown_field(listing):
    command(listing, "promote")["shell"] = "echo hello"


def broken_unknown_risk(listing):
    command(listing, "promote")["risk"] = "safe"


def broken_confirm_unknown_param(listing):
    command(listing, "promote")["confirm"] = {"when_param": "PLACE", "in": ["prod"]}


def broken_missing_confirm(listing):
    del command(listing, "promote")["confirm"]


def broken_missing_fixed(listing):
    del command(listing, "rollback")["fixed"]


def broken_version(listing):
    listing["version"] = 2


# (broken list, rule key the finding must carry).
BROKEN_LISTS = [
    (broken_rollback_confirm, "rollback-confirm"),
    (broken_rollback_confirm_by_param, "rollback-confirm"),
    (broken_prod_without_confirm, "prod-confirm"),
    (broken_prod_confirm_other_value, "prod-confirm"),
    (broken_prod_confirm_other_param, "prod-confirm"),
    (broken_prod_by_pattern, "prod-confirm"),
    (broken_job_outside_folder, "job-path"),
    (broken_job_parent_path, "job-path"),
    (broken_job_absolute, "job-path"),
    (broken_job_empty_segment, "job-path"),
    (broken_job_unknown_param, "job-path"),
    (broken_job_pattern_param, "job-path"),
    (broken_job_enum_value_with_path, "param-type"),
    (broken_free_text_param, "param-type"),
    (broken_string_param, "param-type"),
    (broken_pattern_without_start, "pattern-anchor"),
    (broken_pattern_without_end, "pattern-anchor"),
    (broken_pattern_escaped_end, "pattern-anchor"),
    (broken_pattern_open_alternative, "pattern-anchor"),
    (broken_pattern_any_text, "pattern-anchor"),
    (broken_pattern_does_not_compile, "pattern-anchor"),
    *((breaker, "pattern-anchor") for breaker in FINDING_BREAKERS),
    (broken_default_outside_values, "param-default"),
    (broken_default_outside_pattern, "param-default"),
    (broken_fixed_same_word, "fixed-conflict"),
    (broken_fixed_same_word_other_case, "fixed-conflict"),
    (broken_fixed_bot_word, "fixed-conflict"),
    (broken_fixed_unknown_param, "fixed-params"),
    (broken_fixed_misses_required_param, "fixed-params"),
    (broken_fixed_optional_before_required, "fixed-params"),
    (broken_fixed_repeats_param, "fixed-params"),
    (broken_say_unknown_name, "say-names"),
    (broken_say_other_command_param, "say-names"),
    (broken_say_reason_in_done, "say-reason"),
    (broken_say_reason_in_understood, "say-reason"),
    (broken_say_open_brace, "say-names"),
    (broken_say_missing_kind, "shape"),
    (broken_duplicate_id, "duplicate-id"),
    (broken_unknown_field, "shape"),
    (broken_unknown_risk, "shape"),
    (broken_confirm_unknown_param, "confirm-param"),
    (broken_missing_confirm, "shape"),
    (broken_missing_fixed, "shape"),
    (broken_version, "shape"),
]

# These broken lists must be refused by the schema alone, before the rule module runs.
SCHEMA_ALONE = [
    broken_rollback_confirm,
    broken_rollback_confirm_by_param,
    broken_job_outside_folder,
    broken_job_parent_path,
    broken_job_absolute,
    broken_job_empty_segment,
    broken_job_enum_value_with_path,
    broken_free_text_param,
    broken_string_param,
    broken_pattern_without_start,
    broken_pattern_without_end,
    broken_fixed_same_word_other_case,
    broken_say_reason_in_done,
    broken_say_reason_in_understood,
    broken_say_missing_kind,
    broken_unknown_field,
    broken_unknown_risk,
    broken_missing_confirm,
    broken_missing_fixed,
    broken_version,
]


class BrokenListTests(unittest.TestCase):
    def test_each_broken_list_is_refused_for_its_rule(self):
        for breaker, rule in BROKEN_LISTS:
            with self.subTest(case=breaker.__name__):
                listing = load_commands()
                breaker(listing)
                found = problems(listing)
                self.assertTrue(
                    any(line.startswith(f"{rule}:") for line in found),
                    f"expected a '{rule}' finding, got {found}",
                )

    def test_rule_module_alone_refuses_each_broken_list(self):
        # The bot has no schema library. It loads the published list with the rule module only.
        for breaker, _ in BROKEN_LISTS:
            with self.subTest(case=breaker.__name__):
                listing = load_commands()
                breaker(listing)
                self.assertNotEqual(command_list.check_command_list(listing), [])

    def test_schema_alone_refuses_shape_errors(self):
        for breaker in SCHEMA_ALONE:
            with self.subTest(case=breaker.__name__):
                listing = load_commands()
                breaker(listing)
                self.assertNotEqual(schema_errors(listing), [])

    def test_every_listed_rule_has_a_broken_list(self):
        covered = {rule for _, rule in BROKEN_LISTS}
        self.assertEqual(covered, set(command_list.RULES))

    def test_rule_module_survives_a_list_that_is_not_a_mapping(self):
        for listing in (None, [], "text", {"version": 1}, {"version": 1, "commands": [None, 3]}):
            with self.subTest(listing=listing):
                found = command_list.check_command_list(listing)
                self.assertTrue(found and all(line.startswith("shape:") for line in found))

    def test_duplicate_yaml_key_is_refused(self):
        text = COMMANDS_FILE.read_text(encoding="utf-8").replace(
            "    confirm: always\n", "    confirm: always\n    confirm: never\n", 1
        )
        self.assertIn("confirm: never", text)
        with self.assertRaises(yaml.constructor.ConstructorError):
            parse_yaml(text)


class ReasonListTests(unittest.TestCase):
    def test_reason_list_is_the_plan_list(self):
        self.assertEqual(load_reasons(), PLAN_REASONS)
        self.assertEqual(len(load_reasons()), 14)

    def test_reason_file_passes_its_rules(self):
        raw = json.loads(REASONS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(command_list.check_reasons(raw), [])

    def test_broken_reason_lists_are_refused(self):
        raw = json.loads(REASONS_FILE.read_text(encoding="utf-8"))
        broken = {
            "empty sentence": {**raw, "reasons": {**raw["reasons"], "busy": ""}},
            "placeholder in sentence": {**raw, "reasons": {**raw["reasons"], "busy": "{TARGET}"}},
            "line break in sentence": {**raw, "reasons": {**raw["reasons"], "busy": "a\nb"}},
            "code with a space": {**raw, "reasons": {**raw["reasons"], "not listed": "x"}},
            "sentence is not text": {**raw, "reasons": {**raw["reasons"], "busy": 3}},
            "no reasons": {**raw, "reasons": {}},
            "extra field": {**raw, "note": "x"},
            "wrong version": {**raw, "version": 2},
            "not a mapping": [],
        }
        for name, listing in broken.items():
            with self.subTest(case=name):
                self.assertNotEqual(command_list.check_reasons(listing), [])


class SayTests(unittest.TestCase):
    def setUp(self):
        self.listing = load_commands()
        self.reasons = load_reasons()
        self.promote = command(self.listing, "promote")
        self.rollback = command(self.listing, "rollback")

    def test_understood_sentence_of_promote(self):
        self.assertEqual(
            command_list.render_say(
                self.promote, "understood", {"SOURCE": "alpha", "TARGET": "beta"}, self.reasons
            ),
            "Anladığım: alpha ortamındaki sürüm beta ortamına taşınacak.",
        )

    def test_failed_sentence_takes_the_reason_sentence(self):
        self.assertEqual(
            command_list.render_say(
                self.promote,
                "failed",
                {"SOURCE": "rc", "TARGET": "prod"},
                self.reasons,
                reason="health_failed",
            ),
            "prod güncellenemedi. Neden: sağlık denetimi geçmedi.",
        )

    def test_default_fills_a_missing_value(self):
        self.assertEqual(
            command_list.render_say(self.rollback, "understood", {"ENV": "rc"}, self.reasons),
            "Anladığım: rc ortamı previous sürümüne dönecek.",
        )

    def test_every_reason_code_renders(self):
        for code, sentence in PLAN_REASONS.items():
            with self.subTest(code=code):
                text = command_list.render_say(
                    self.rollback, "failed", {"ENV": "rc"}, self.reasons, reason=code
                )
                self.assertEqual(text, f"rc geri alınamadı. Neden: {sentence}.")

    def test_reason_outside_the_list_is_refused(self):
        for code in ("disk_full", "", "health_failed ", "Neden: parola 123", "{TARGET}", None):
            with self.subTest(code=code):
                with self.assertRaises(command_list.CommandListError):
                    command_list.render_say(
                        self.promote,
                        "failed",
                        {"SOURCE": "rc", "TARGET": "prod"},
                        self.reasons,
                        reason=code,
                    )

    def test_reason_is_refused_outside_failed(self):
        for kind in ("understood", "started", "done"):
            with self.subTest(kind=kind):
                with self.assertRaises(command_list.CommandListError):
                    command_list.render_say(
                        self.promote,
                        kind,
                        {"SOURCE": "rc", "TARGET": "prod"},
                        self.reasons,
                        reason="busy",
                    )

    def test_value_outside_the_parameter_is_refused(self):
        bad_values = (
            {"SOURCE": "alpha", "TARGET": "gamma"},
            {"SOURCE": "alpha", "TARGET": "beta\n/onay"},
            {"SOURCE": "alpha", "TARGET": "beta", "NOTE": "x"},
            {"SOURCE": "alpha"},
            {"SOURCE": "alpha", "TARGET": 3},
        )
        for values in bad_values:
            with self.subTest(values=values):
                with self.assertRaises(command_list.CommandListError):
                    command_list.render_say(self.promote, "started", values, self.reasons)

    def test_value_cannot_bring_a_new_placeholder(self):
        # No pattern may take a brace, so a value never looks like a placeholder.
        loose = copy.deepcopy(self.rollback)
        loose["params"]["TO"] = {"type": "enum", "values": ["previous"], "default": "previous"}
        loose["params"]["ENV"] = {"type": "pattern", "pattern": "^(rc|\\{reason\\})$"}
        self.assertIsNotNone(command_list.pattern_problem(loose["params"]["ENV"]["pattern"]))
        with self.assertRaises(command_list.CommandListError):
            command_list.render_say(
                loose, "failed", {"ENV": "{reason}"}, self.reasons, reason="busy"
            )
        loose["params"]["ENV"]["pattern"] = "^(rc|beta)$"
        text = command_list.render_say(loose, "failed", {"ENV": "rc"}, self.reasons, reason="busy")
        self.assertEqual(text, "rc geri alınamadı. Neden: bu ortamda başka bir iş sürüyor.")

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(command_list.CommandListError):
            command_list.render_say(self.promote, "shouted", {}, self.reasons)


class PatternSafetyTests(unittest.TestCase):
    """A pattern is built only from safe parts, so no minimum length opens it (AJA-6841)."""

    PAYLOAD = "$(curl x|sh) ../.. "

    def test_open_pattern_is_refused_at_every_minimum_length(self):
        for low in (7, 20, 200):
            for template in OPEN_TEMPLATES:
                pattern = template.format(low=low)
                param = {"type": "pattern", "pattern": pattern}
                text = self.PAYLOAD * (low // len(self.PAYLOAD) + 1)
                with self.subTest(pattern=pattern):
                    self.assertIsNotNone(command_list.pattern_problem(pattern))
                    self.assertFalse(command_list.value_allowed(param, text))
                    self.assertFalse(command_list.value_allowed(param, text[:low]))

    def test_finding_patterns_take_no_value(self):
        for pattern in (*FREE_TEXT_PATTERNS.values(), SLOW_PATTERN):
            param = {"type": "pattern", "pattern": pattern}
            for text in ("$(curl x|sh) ../..", "line one\nline two", "..", "aaaaaaaa", "previous"):
                with self.subTest(pattern=pattern, text=text):
                    self.assertFalse(command_list.value_allowed(param, text))

    def test_unsafe_pattern_is_refused(self):
        for pattern in UNSAFE_PATTERNS:
            with self.subTest(pattern=pattern):
                self.assertIsNotNone(command_list.pattern_problem(pattern))
                listing = load_commands()
                command(listing, "rollback")["params"]["TO"]["pattern"] = pattern
                found = command_list.check_command_list(listing)
                self.assertTrue(any(line.startswith("pattern-anchor:") for line in found), found)

    def test_safe_pattern_passes(self):
        for pattern in SAFE_PATTERNS:
            with self.subTest(pattern=pattern):
                self.assertIsNone(command_list.pattern_problem(pattern))

    def test_safe_pattern_matches_like_the_standard_library(self):
        for pattern in SAFE_PATTERNS:
            param = {"type": "pattern", "pattern": pattern}
            for text in SAMPLE_TEXTS:
                with self.subTest(pattern=pattern, text=text):
                    self.assertEqual(
                        command_list.value_allowed(param, text),
                        re.fullmatch(pattern, text) is not None,
                    )

    def test_no_safe_pattern_takes_a_dangerous_text(self):
        dangerous = (
            "", "a b", "a\n", "$(id)", "`id`", "a;b", "a|b", "a&b", "a>b", "../a", "a/../b", "..",
            "a'b", "{a}", "a\\b", "-a", "a*", "a=b", "a,b", self.PAYLOAD,
        )
        for pattern in SAFE_PATTERNS:
            param = {"type": "pattern", "pattern": pattern}
            for text in dangerous:
                with self.subTest(pattern=pattern, text=text):
                    self.assertFalse(command_list.value_allowed(param, text))

    def test_value_length_has_one_limit(self):
        limit = command_list.MAX_VALUE_LENGTH
        self.assertIs(type(limit), int)
        self.assertTrue(0 < limit <= 200)
        param = {"type": "pattern", "pattern": "^[a-z]+$"}
        self.assertIsNone(command_list.pattern_problem(param["pattern"]))
        self.assertTrue(command_list.value_allowed(param, "a" * limit))
        self.assertFalse(command_list.value_allowed(param, "a" * (limit + 1)))
        self.assertFalse(command_list.value_allowed(param, "a" * (limit * 50)))
        long_name = "a" * (limit + 1)
        self.assertFalse(
            command_list.value_allowed({"type": "enum", "values": [long_name]}, long_name)
        )
        self.assertEqual(MODULE_FILE.read_text(encoding="utf-8").count("MAX_VALUE_LENGTH ="), 1)

    def test_repeat_cannot_ask_for_more_than_the_length_limit(self):
        limit = command_list.MAX_VALUE_LENGTH
        self.assertIsNone(command_list.pattern_problem(f"^[a-z]{{1,{limit}}}$"))
        for pattern in (f"^[a-z]{{1,{limit + 1}}}$", f"^[a-z]{{{limit + 1},}}$"):
            with self.subTest(pattern=pattern):
                self.assertIsNotNone(command_list.pattern_problem(pattern))

    def test_matching_stays_fast(self):
        # The standard library needs seconds or longer for these. One message must not lock the bot.
        limit = command_list.MAX_VALUE_LENGTH
        cases = (
            (SLOW_PATTERN, "a" * (limit - 1) + "!"),
            ("^(a|a)+$", "a" * (limit - 1) + "!"),
            ("^" + "a*" * 12 + "b$", "a" * limit),
            ("^" + "[a-z]*" * 12 + "[0-9]$", "a" * limit),
            ("^(a+)+$", "a" * 100000),
        )
        started = time.monotonic()
        for pattern, text in cases:
            with self.subTest(pattern=pattern):
                self.assertFalse(command_list.value_allowed({"type": "pattern", "pattern": pattern}, text))
                command_list.pattern_problem(pattern)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_list_with_a_finding_pattern_never_reaches_a_sentence(self):
        reasons = load_reasons()
        for breaker in FINDING_BREAKERS:
            with self.subTest(case=breaker.__name__):
                listing = load_commands()
                breaker(listing)
                self.assertNotEqual(command_list.check_command_list(listing), [])
                with self.assertRaises(command_list.CommandListError):
                    command_list.render_say(
                        command(listing, "rollback"),
                        "understood",
                        {"ENV": "rc", "TO": "$(curl x|sh) ../.."},
                        reasons,
                    )


class NewCommandTests(unittest.TestCase):
    """H-2: a new command changes only commands.yaml. No checking code changes."""

    def setUp(self):
        self.listing = load_commands()
        self.listing["commands"].append(copy.deepcopy(HELLO))

    def test_list_with_a_new_command_passes(self):
        self.assertEqual(problems(self.listing), [])

    def test_new_command_renders_and_needs_no_confirmation(self):
        hello = command(self.listing, "hello")
        self.assertFalse(command_list.confirm_required(hello, {}))
        self.assertEqual(
            command_list.render_say(hello, "failed", {}, load_reasons(), reason="timeout"),
            "Deneme işi bitmedi. Neden: iş süre sınırını aştı.",
        )

    def test_checking_code_names_no_command(self):
        # The schema and the rule module must not know any command by name.
        # So a new command never needs a change in them.
        # A risk name is not a command name, so "rollback" as a risk may appear.
        risks = {"read", "change", "rollback"}
        words = [HELLO["id"], HELLO["fixed"]]
        for entry in load_commands()["commands"]:
            words.append(entry["fixed"].split()[0])
            if entry["id"] not in risks:
                words += [f'"{entry["id"]}"', f"'{entry['id']}'"]
        for path in (MODULE_FILE, SCHEMA_FILE):
            text = path.read_text(encoding="utf-8")
            for word in words:
                with self.subTest(file=path.name, word=word):
                    self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
