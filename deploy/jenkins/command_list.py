"""Rules of the operations bot's command list (AJA-6802, plan AJA-6767 sections 7 and 13).

commands.yaml lists the Jenkins jobs a chat command may start. commands.schema.json describes
its shape. This module checks the same shape again and the rules a schema cannot express.
It works on the parsed list, so it reads no YAML and needs only the standard library.
The seed job and the bot can load the published JSON list and call check_command_list.

Nothing here names a command. A new command changes only commands.yaml (H-2).

Two confirmation rules do not depend on the list (SB-31): a rollback always asks, and a
parameter with the value "prod" always asks. confirm_required applies them first.
"""

import json
import re

RULES = (
    "shape",
    "duplicate-id",
    "job-path",
    "param-type",
    "pattern-anchor",
    "param-default",
    "confirm-param",
    "rollback-confirm",
    "prod-confirm",
    "fixed-params",
    "fixed-conflict",
    "say-names",
    "say-reason",
)

RISKS = ("read", "change", "rollback")
SAY_KINDS = ("understood", "started", "done", "failed")
FAILED = "failed"
REASON = "reason"
PROD = "prod"
# The bot answers these words itself. They start no Jenkins job (plan section 11).
BOT_WORDS = ("/onay", "/vazgec", "/komutlar")

COMMAND_FIELDS = {
    "id", "job", "risk", "fixed", "examples", "params", "confirm", "warning", "say",
}
REQUIRED_FIELDS = COMMAND_FIELDS - {"warning"}

ID = re.compile(r"[a-z][a-z0-9-]*")
NAME = re.compile(r"[A-Z][A-Z0-9_]*")
ENUM_VALUE = re.compile(r"[a-z0-9][a-z0-9-]*")
JOB = re.compile(r"corecore-ops(?:/(?:[a-z0-9][a-z0-9-]*|\{[A-Z][A-Z0-9_]*\}))+")
FIXED = re.compile(r"/[a-z][a-z0-9]*(?: \{[A-Z][A-Z0-9_]*\})*")
PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
REASON_CODE = re.compile(r"[a-z][a-z0-9_]*")
MAX_LINE = 300

# A pattern parameter must refuse each of these. So no pattern can let through free text,
# a shell sign, a path step, an option or a placeholder.
PATTERN_PROBES = (
    "", "a b", "a\n", "\n", "a\tb", "$(id)", "`id`", "a;b", "a|b", "a&b", "a>b", "a<b",
    "../a", "a/../b", "a'b", 'a"b', "{a}", "a\\b", "-a", "a*", "a?", "a=b", "a,b",
)


class CommandListError(ValueError):
    """The list, a value or a reason code breaks a rule."""


def _is_line(candidate):
    return (
        isinstance(candidate, str)
        and 0 < len(candidate) <= MAX_LINE
        and "\n" not in candidate
        and "\r" not in candidate
    )


def _full(regex, candidate):
    return isinstance(candidate, str) and regex.fullmatch(candidate) is not None


def _top_level_alternative(body):
    """True when the expression has "|" outside every group, as in "^a|b$"."""
    depth = 0
    index = 0
    while index < len(body):
        char = body[index]
        if char == "\\":
            index += 2
            continue
        if char == "[":
            # Skip the character class. A "]" right after "[" or "[^" is a plain character.
            index += 1
            if body[index : index + 1] == "^":
                index += 1
            if body[index : index + 1] == "]":
                index += 1
            while index < len(body) and body[index] != "]":
                index += 2 if body[index] == "\\" else 1
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "|" and depth == 0:
            return True
        index += 1
    return False


def pattern_problem(pattern):
    """Return why the expression is not a safe, fully bound pattern, or None."""
    if not isinstance(pattern, str) or len(pattern) < 3:
        return "the pattern is not text"
    if not pattern.startswith("^"):
        return "the pattern does not start with ^"
    trailing_backslashes = len(pattern[:-1]) - len(pattern[:-1].rstrip("\\"))
    if not pattern.endswith("$") or trailing_backslashes % 2:
        return "the pattern does not end with $"
    if "(?" in pattern.replace("(?:", ""):
        return "the pattern uses a flag or a look-around group"
    if _top_level_alternative(pattern[1:-1]):
        return "an alternative is outside a group, so one side is not bound"
    try:
        compiled = re.compile(pattern)
    except re.error as error:
        return f"the pattern does not compile: {error}"
    for probe in PATTERN_PROBES:
        if compiled.fullmatch(probe):
            return f"the pattern accepts {probe!r}"
    return None


def value_allowed(param, candidate):
    """True when the text fits the parameter. The whole text must match."""
    if not isinstance(param, dict) or not isinstance(candidate, str):
        return False
    if param.get("type") == "enum":
        values = param.get("values")
        return isinstance(values, list) and candidate in values
    if param.get("type") == "pattern" and isinstance(param.get("pattern"), str):
        try:
            return re.fullmatch(param["pattern"], candidate) is not None
        except re.error:
            return False
    return False


def _param_problems(label, name, param):
    """Shape of one parameter. There is no free text type."""
    where = f"{label}.params.{name}"
    if not isinstance(param, dict) or param.get("type") not in ("enum", "pattern"):
        return [f"param-type: {where}: the type must be enum or pattern"]
    if param["type"] == "enum":
        values = param.get("values")
        if set(param) - {"type", "values", "default"}:
            return [f"param-type: {where}: unknown field"]
        if (
            not isinstance(values, list)
            or not values
            or not all(_full(ENUM_VALUE, candidate) for candidate in values)
            or len(set(values)) != len(values)
        ):
            return [f"param-type: {where}: values must be unique plain names"]
        return []
    if set(param) - {"type", "pattern", "default"}:
        return [f"param-type: {where}: unknown field"]
    problem = pattern_problem(param.get("pattern"))
    return [f"pattern-anchor: {where}: {problem}"] if problem else []


def _shape_problems(label, command):
    if not isinstance(command, dict):
        return [f"shape: {label}: a command must be a mapping"]
    found = []
    for field in sorted(set(command) - COMMAND_FIELDS, key=str):
        found.append(f"shape: {label}: unknown field {field!r}")
    for field in sorted(REQUIRED_FIELDS - set(command)):
        found.append(f"shape: {label}: missing field {field!r}")
    if found:
        return found
    if not _full(ID, command["id"]):
        found.append(f"shape: {label}: id must be a short lower-case name")
    if not isinstance(command["job"], str):
        found.append(f"shape: {label}: job must be text")
    if command["risk"] not in RISKS:
        found.append(f"shape: {label}: risk must be one of {', '.join(RISKS)}")
    if not _full(FIXED, command["fixed"]):
        found.append(f"shape: {label}: fixed must look like '/word {{PARAM}} {{PARAM}}'")
    examples = command["examples"]
    if not isinstance(examples, list) or not examples or not all(map(_is_line, examples)):
        found.append(f"shape: {label}: examples must be a list of one-line sentences")
    params = command["params"]
    if not isinstance(params, dict) or not all(_full(NAME, name) for name in params):
        found.append(f"shape: {label}: params must map upper-case names to parameters")
    confirm = command["confirm"]
    if confirm not in ("never", "always") and not (
        isinstance(confirm, dict)
        and set(confirm) == {"when_param", "in"}
        and isinstance(confirm["when_param"], str)
        and isinstance(confirm["in"], list)
        and confirm["in"]
        and all(isinstance(candidate, str) for candidate in confirm["in"])
    ):
        found.append(f"shape: {label}: confirm must be never, always or a parameter condition")
    if "warning" in command and not _is_line(command["warning"]):
        found.append(f"shape: {label}: warning must be one line")
    say = command["say"]
    if (
        not isinstance(say, dict)
        or set(say) != set(SAY_KINDS)
        or not all(_is_line(text) for text in say.values())
    ):
        found.append(f"shape: {label}: say must hold one line for each of {', '.join(SAY_KINDS)}")
    return found


def _command_problems(label, command):
    """Rules of one command whose shape is already right."""
    found = []
    params = {}
    for name, param in command["params"].items():
        problems = _param_problems(label, name, param)
        found.extend(problems)
        if not problems:
            params[name] = param
    enums = {name for name, param in params.items() if param["type"] == "enum"}

    for name, param in params.items():
        if "default" in param and not value_allowed(param, param["default"]):
            found.append(f"param-default: {label}.params.{name}: the default does not fit")

    job = command["job"]
    if not JOB.fullmatch(job):
        found.append(f"job-path: {label}: the job must stay under corecore-ops/")
    for name in PLACEHOLDER.findall(job):
        if name not in enums:
            found.append(f"job-path: {label}: {{{name}}} is not an enum parameter of this command")

    confirm = command["confirm"]
    if isinstance(confirm, dict):
        name = confirm["when_param"]
        if name not in enums:
            found.append(f"confirm-param: {label}: {name} is not an enum parameter of this command")
        elif not set(confirm["in"]) <= set(params[name]["values"]):
            found.append(f"confirm-param: {label}: a listed value is not a value of {name}")

    if command["risk"] == "rollback" and confirm != "always":
        found.append(f"rollback-confirm: {label}: a rollback must have confirm: always")

    # Every parameter of the command counts here, also one whose own shape is wrong.
    takes_prod = sorted(
        name for name, param in command["params"].items() if value_allowed(param, PROD)
    )
    asks_for_prod = confirm == "always" or (
        isinstance(confirm, dict)
        and takes_prod == [confirm["when_param"]]
        and PROD in confirm["in"]
    )
    if takes_prod and not asks_for_prod:
        found.append(
            f"prod-confirm: {label}: {', '.join(takes_prod)} can be prod, "
            "so the command must ask for confirmation for prod"
        )

    in_fixed = PLACEHOLDER.findall(command["fixed"])
    for name in in_fixed:
        if name not in command["params"]:
            found.append(f"fixed-params: {label}: {{{name}}} is not a parameter of this command")
    if len(set(in_fixed)) != len(in_fixed):
        found.append(f"fixed-params: {label}: a parameter appears twice in fixed")
    for name, param in command["params"].items():
        if isinstance(param, dict) and "default" not in param and name not in in_fixed:
            found.append(f"fixed-params: {label}: {name} has no default and is not in fixed")
    optional_seen = False
    for name in in_fixed:
        param = command["params"].get(name)
        has_default = isinstance(param, dict) and "default" in param
        if optional_seen and not has_default:
            found.append(f"fixed-params: {label}: {name} must come before the optional parameters")
        optional_seen = optional_seen or has_default

    for kind in SAY_KINDS:
        text = command["say"][kind]
        names = PLACEHOLDER.findall(text)
        if "{" in PLACEHOLDER.sub("", text) or "}" in PLACEHOLDER.sub("", text):
            found.append(f"say-names: {label}.say.{kind}: a brace is not part of a placeholder")
        for name in names:
            if name == REASON:
                if kind != FAILED:
                    found.append(f"say-reason: {label}.say.{kind}: {{reason}} belongs only to failed")
            elif name not in command["params"]:
                found.append(
                    f"say-names: {label}.say.{kind}: {{{name}}} is not a parameter of this command"
                )
    return found


def check_command_list(listing):
    """Return every broken rule of the parsed list as "rule: place: text". Empty means valid."""
    if not isinstance(listing, dict):
        return ["shape: the list must be a mapping"]
    found = []
    if set(listing) != {"version", "commands"}:
        found.append("shape: the list must hold exactly version and commands")
    if listing.get("version") != 1 or isinstance(listing.get("version"), bool):
        found.append("shape: version must be 1")
    commands = listing.get("commands")
    if not isinstance(commands, list) or not commands:
        found.append("shape: commands must be a list with at least one command")
        return found

    seen_ids = set()
    seen_words = {word: "the bot" for word in BOT_WORDS}
    for index, command in enumerate(commands):
        label = f"commands[{index}]"
        if isinstance(command, dict) and isinstance(command.get("id"), str):
            label = command["id"]
            if label in seen_ids:
                found.append(f"duplicate-id: {label}: the id appears twice")
            seen_ids.add(label)
        if isinstance(command, dict) and isinstance(command.get("fixed"), str):
            word = command["fixed"].split(" ", 1)[0].casefold()
            if word in seen_words:
                found.append(
                    f"fixed-conflict: {label}: {word} is already used by {seen_words[word]}"
                )
            seen_words.setdefault(word, label)
        shape = _shape_problems(label, command)
        found.extend(shape or _command_problems(label, command))
    return found


def check_reasons(listing):
    """Return every broken rule of the parsed reason list. Empty means valid."""
    if not isinstance(listing, dict) or set(listing) != {"version", "reasons"}:
        return ["shape: the reason list must hold exactly version and reasons"]
    found = []
    if listing["version"] != 1 or isinstance(listing["version"], bool):
        found.append("shape: version must be 1")
    reasons = listing["reasons"]
    if not isinstance(reasons, dict) or not reasons:
        return [*found, "shape: reasons must map at least one code to a sentence"]
    for code, sentence in reasons.items():
        if not _full(REASON_CODE, code):
            found.append(f"shape: reason code {code!r} must be a lower-case name")
        if not _is_line(sentence) or "{" in sentence or "}" in sentence:
            found.append(f"shape: the sentence of {code!r} must be one line without braces")
    return found


def load_reasons(path):
    """Read reasons.json and return the mapping from code to sentence."""
    with open(path, encoding="utf-8") as handle:
        listing = json.load(handle)
    found = check_reasons(listing)
    if found:
        raise CommandListError("; ".join(found))
    return dict(listing["reasons"])


def resolve_values(command, values):
    """Return a value for every parameter: the given one or the default. Refuse anything else."""
    params = command.get("params")
    if not isinstance(params, dict) or not isinstance(values, dict):
        raise CommandListError("the command has no parameter mapping")
    unknown = sorted(set(values) - set(params), key=str)
    if unknown:
        raise CommandListError(f"unknown parameter: {unknown[0]!r}")
    resolved = {}
    for name, param in params.items():
        if name in values:
            candidate = values[name]
        elif isinstance(param, dict) and "default" in param:
            candidate = param["default"]
        else:
            raise CommandListError(f"{name} has no value")
        if not value_allowed(param, candidate):
            raise CommandListError(f"the value of {name} is not allowed")
        resolved[name] = candidate
    return resolved


def confirm_required(command, values):
    """True when the command must be confirmed with these values.

    The two fixed rules come first, so a wrong list cannot remove them. An unknown
    confirm setting also asks.
    """
    effective = dict(values)
    for name, param in (command.get("params") or {}).items():
        if isinstance(param, dict) and "default" in param:
            effective.setdefault(name, param["default"])
    if command.get("risk") == "rollback" or PROD in effective.values():
        return True
    confirm = command.get("confirm")
    if confirm == "never":
        return False
    if isinstance(confirm, dict) and isinstance(confirm.get("in"), list):
        return effective.get(confirm.get("when_param")) in confirm["in"]
    return True


def render_say(command, kind, values, reasons, reason=None):
    """Fill one sentence of the bot. reason is a code of the reason list, never free text."""
    say = command.get("say")
    if kind not in SAY_KINDS or not isinstance(say, dict) or not isinstance(say.get(kind), str):
        raise CommandListError(f"unknown sentence kind: {kind!r}")
    template = say[kind]
    resolved = resolve_values(command, values)
    uses_reason = REASON in PLACEHOLDER.findall(template)
    if kind != FAILED and (reason is not None or uses_reason):
        raise CommandListError("a reason belongs only to the failed sentence")
    if reason is not None or uses_reason:
        if not isinstance(reason, str) or reason not in reasons:
            raise CommandListError("the reason code is not in the reason list")
        resolved[REASON] = reasons[reason]

    def fill(match):
        name = match.group(1)
        if name not in resolved:
            raise CommandListError(f"{{{name}}} is not a parameter of this command")
        return resolved[name]

    # One pass: a value that looks like a placeholder is not filled again.
    return PLACEHOLDER.sub(fill, template)
