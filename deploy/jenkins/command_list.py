"""Rules of the operations bot's command list (AJA-6802, plan AJA-6767 sections 7 and 13).

commands.yaml lists the Jenkins jobs a chat command may start. commands.schema.json describes
its shape. This module checks the same shape again and the rules a schema cannot express.
It works on the parsed list, so it reads no YAML and needs only the standard library.
The seed job and the bot can load the published JSON list and call check_command_list.

Nothing here names a command. A new command changes only commands.yaml (H-2).

Two confirmation rules do not depend on the list (SB-31): a rollback always asks, and a
parameter with the value "prod" always asks. confirm_required applies them first.
"""

import functools
import json
import re
import string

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

# No value of a parameter is longer than this. A repeat count in a pattern has the same limit.
MAX_VALUE_LENGTH = 100

# A pattern is built only from these parts (AJA-6841). So no pattern can take free text, a
# space, a line end, a shell sign, a quote or a brace, however long the text is.
#   characters: letters, digits, "_", "/", "-" and the escapes "\." and "\-"
#   sets: "[...]" of those characters, "." and the ranges 0-9, a-z, A-Z; never "[^...]"
#   groups: "(...)" and "(?:...)" with "|"; a group may be optional with "?", never repeated
#   repeats of one character or set: "?", "*", "+", "{n}", "{n,}", "{n,m}"
# Left out on purpose: ".", "\s", "\S", "\w", "\d" and every other escape.
PLAIN = frozenset(string.ascii_letters + string.digits + "_/-")
ESCAPED = frozenset(".-")
IN_SET = frozenset(string.ascii_letters + string.digits + "_/.")
RANGES = (string.digits, string.ascii_lowercase, string.ascii_uppercase)
REPEAT_SIGNS = frozenset("?*+{")
BOUNDS = re.compile(r"\{([0-9]{1,4})(?:(,)([0-9]{1,4})?)?\}")
CHARS, SEQUENCE, CHOICE, REPEAT = "chars", "sequence", "choice", "repeat"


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


class _PatternRefused(ValueError):
    """The pattern uses a part that is not allowed."""


class _PatternReader:
    """Turn the text between "^" and "$" into a tree of the allowed parts."""

    def __init__(self, body):
        self.body = body
        self.index = 0

    def peek(self):
        return self.body[self.index : self.index + 1]

    def take(self):
        char = self.peek()
        self.index += 1
        return char

    def read(self):
        tree = self.choice()
        if self.index < len(self.body):
            raise _PatternRefused("a group is closed but never opened")
        return tree

    def choice(self):
        branches = [self.sequence()]
        while self.peek() == "|":
            self.index += 1
            branches.append(self.sequence())
        return branches[0] if len(branches) == 1 else (CHOICE, tuple(branches))

    def sequence(self):
        parts = []
        while self.peek() not in ("", "|", ")"):
            parts.append(self.repeat(*self.atom()))
        return (SEQUENCE, tuple(parts))

    def atom(self):
        """Return the node and whether it is a group."""
        char = self.take()
        if char == "(":
            if self.peek() == "?":
                if self.body[self.index : self.index + 2] != "?:":
                    raise _PatternRefused("the pattern uses a flag or a look-around group")
                self.index += 2
            tree = self.choice()
            if self.take() != ")":
                raise _PatternRefused("a group is not closed")
            return tree, True
        if char == "[":
            return (CHARS, self.char_set()), False
        if char == "\\":
            escaped = self.take()
            if escaped not in ESCAPED or not escaped:
                raise _PatternRefused(f"the escape \\{escaped} is not allowed")
            return (CHARS, frozenset(escaped)), False
        if char == ".":
            raise _PatternRefused("'.' takes any character")
        if char in REPEAT_SIGNS:
            raise _PatternRefused(f"{char!r} repeats nothing or repeats a repeat")
        if char not in PLAIN:
            raise _PatternRefused(f"the character {char!r} is not allowed")
        return (CHARS, frozenset(char)), False

    def set_char(self):
        char = self.take()
        if char == "\\":
            char = self.take()
            if char not in ESCAPED or not char:
                raise _PatternRefused(f"the escape \\{char} is not allowed in a set")
            return char, True
        if char == "":
            raise _PatternRefused("a set is not closed")
        return char, False

    def char_set(self):
        if self.peek() == "^":
            raise _PatternRefused("a set that starts with ^ takes every other character")
        chars = set()
        while self.peek() != "]":
            char, escaped = self.set_char()
            if char == "-" and not escaped and chars and self.peek() != "]":
                raise _PatternRefused("a range in a set must be inside 0-9, a-z or A-Z")
            if self.peek() == "-" and self.body[self.index + 1 : self.index + 2] not in ("]", ""):
                self.index += 1
                last, last_escaped = self.set_char()
                span = next((row for row in RANGES if char in row and last in row), None)
                if escaped or last_escaped or span is None or char > last:
                    raise _PatternRefused("a range in a set must be inside 0-9, a-z or A-Z")
                chars.update(span[span.index(char) : span.index(last) + 1])
            elif char in IN_SET or char == "-":
                chars.add(char)
            else:
                raise _PatternRefused(f"the character {char!r} is not allowed in a set")
        self.index += 1
        if not chars:
            raise _PatternRefused("a set is empty")
        return frozenset(chars)

    def repeat(self, tree, is_group):
        sign = self.peek()
        if sign not in REPEAT_SIGNS or not sign:
            return tree
        if sign == "{":
            bounds = BOUNDS.match(self.body, self.index)
            if bounds is None:
                raise _PatternRefused("a repeat count must be {n}, {n,} or {n,m}")
            self.index = bounds.end()
            low = int(bounds.group(1))
            high = low if bounds.group(2) is None else bounds.group(3)
            high = None if high is None else int(high)
        else:
            self.index += 1
            low, high = {"?": (0, 1), "*": (0, None), "+": (1, None)}[sign]
        if max(low, high or 0) > MAX_VALUE_LENGTH or (high is not None and low > high):
            raise _PatternRefused(f"a repeat count must be ordered and at most {MAX_VALUE_LENGTH}")
        if is_group and (low, high) != (0, 1):
            raise _PatternRefused("a group is repeated; a group may only be optional")
        if self.peek() in REPEAT_SIGNS and self.peek():
            raise _PatternRefused("a repeat follows a repeat")
        return (REPEAT, tree, low, high)


def _outline(tree):
    """Return (can be empty, first characters, last characters, can hold "..") of every match."""
    kind = tree[0]
    if kind == CHARS:
        return False, tree[1], tree[1], False
    if kind == REPEAT:
        empty, first, last, dots = _outline(tree[1])
        twice = tree[3] is None or tree[3] > 1
        return empty or tree[2] == 0, first, last, dots or (twice and "." in first and "." in last)
    parts = [_outline(part) for part in tree[1]]
    if kind == CHOICE:
        return (
            any(part[0] for part in parts),
            frozenset().union(*(part[1] for part in parts)),
            frozenset().union(*(part[2] for part in parts)),
            any(part[3] for part in parts),
        )
    empty, first, last, dots = True, frozenset(), frozenset(), False
    for part_empty, part_first, part_last, part_dots in parts:
        dots = dots or part_dots or ("." in last and "." in part_first)
        first = first | part_first if empty else first
        last = part_last | last if part_empty else part_last
        empty = empty and part_empty
    return empty, first, last, dots


@functools.lru_cache(maxsize=256)
def _read_pattern(pattern):
    """Return (tree, None) for a safe pattern and (None, why) for any other."""
    if len(pattern) < 3 or len(pattern) > MAX_LINE:
        return None, "the pattern is too short or too long"
    if not pattern.startswith("^"):
        return None, "the pattern does not start with ^"
    trailing_backslashes = len(pattern[:-1]) - len(pattern[:-1].rstrip("\\"))
    if not pattern.endswith("$") or trailing_backslashes % 2:
        return None, "the pattern does not end with $"
    try:
        tree = _PatternReader(pattern[1:-1]).read()
    except _PatternRefused as refused:
        return None, str(refused)
    if tree[0] == CHOICE:
        return None, "an alternative is outside a group, so one side is not bound"
    empty, first, _, dots = _outline(tree)
    if empty:
        return None, "the pattern accepts ''"
    if "-" in first:
        return None, "a value can start with '-', so it can look like an option"
    if dots:
        return None, "a value can hold '..', a path step"
    return tree, None


def pattern_problem(pattern):
    """Return why the expression is not a safe, fully bound pattern, or None."""
    if not isinstance(pattern, str):
        return "the pattern is not text"
    return _read_pattern(pattern)[1]


def _ends(tree, text, starts):
    """Return every place where a match of the tree can end, when it starts at one of starts.

    The work grows with the text length times the pattern size. Nothing is tried twice,
    so no pattern and no text can make matching slow.
    """
    kind = tree[0]
    if kind == CHARS:
        return {place + 1 for place in starts if place < len(text) and text[place] in tree[1]}
    if kind == SEQUENCE:
        for part in tree[1]:
            starts = _ends(part, text, starts)
        return starts
    if kind == CHOICE:
        return set().union(*(_ends(part, text, starts) for part in tree[1]))
    _, inner, low, high = tree
    reached = set(starts) if low == 0 else set()
    current, count = set(starts), 0
    while current and (high is None or count < high):
        current = _ends(inner, text, current)
        count += 1
        if count >= low:
            if current <= reached:
                break
            reached |= current
    return reached


def value_allowed(param, candidate):
    """True when the text fits the parameter. The whole text must match.

    A pattern that pattern_problem refuses takes no text at all.
    """
    if not isinstance(param, dict) or not isinstance(candidate, str):
        return False
    if len(candidate) > MAX_VALUE_LENGTH:
        return False
    if param.get("type") == "enum":
        values = param.get("values")
        return isinstance(values, list) and candidate in values
    if param.get("type") == "pattern" and isinstance(param.get("pattern"), str):
        tree = _read_pattern(param["pattern"])[0]
        return tree is not None and len(candidate) in _ends(tree, candidate, {0})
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
