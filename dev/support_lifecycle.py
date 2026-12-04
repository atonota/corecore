"""Build the monthly support lifecycle report from support_lifecycle.json (G-151).

The script only reads the data file and prints a Markdown report. It sets up no timer and no
scheduled job; a person or a pipeline step runs it once a month.

    python3 -I dev/support_lifecycle.py --as-of 2026-12-02
    python3 -I dev/support_lifecycle.py --out report.md
"""

import argparse
import calendar
import datetime
import json
import sys
import urllib.parse
from pathlib import Path

DEV = Path(__file__).resolve().parent
MODELS = ("dated", "latest-only")
EVIDENCE = "rc-e2e"
MONTHS = (
    "Ocak",
    "Şubat",
    "Mart",
    "Nisan",
    "Mayıs",
    "Haziran",
    "Temmuz",
    "Ağustos",
    "Eylül",
    "Ekim",
    "Kasım",
    "Aralık",
)
CADENCES = {
    "monthly": "Her ay",
    "every-minor-release": "Her küçük sürümde",
    "grouped": "Grup hâlinde",
    "nightly": "Her gece",
}
EMPTY = "Bu bölümde bileşen yok."


def parse_date(raw):
    """Return a date for a strict YYYY-MM-DD string, otherwise None."""
    if not isinstance(raw, str) or len(raw) != 10:
        return None
    try:
        return datetime.datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None


def add_months(day, months):
    """Move a date forward by whole months; a missing day falls back to the month's last day."""
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    month += 1
    return datetime.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def turkish_date(day):
    return f"{day.day} {MONTHS[day.month - 1]} {day.year}"


def _text(raw):
    return isinstance(raw, str) and bool(raw.strip())


def _cadence(raw):
    # A list or an object cannot be looked up in CADENCES, so the type is checked first.
    return isinstance(raw, str) and raw in CADENCES


def _web_address(raw):
    """Tell if the text is an http or https address with a host name. Nothing is fetched."""
    if not isinstance(raw, str) or any(char.isspace() or not char.isprintable() for char in raw):
        return False
    try:
        parts = urllib.parse.urlsplit(raw)
        # Reading the port is what makes urlsplit refuse a port that is not a valid number.
        _ = parts.port
        return parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


def validate(plan):
    """Return a message for every record the report cannot trust."""
    if not isinstance(plan, dict):
        return ["data: expected a JSON object"]
    problems = []
    if not _text(plan.get("requirement")):
        problems.append("requirement: expected a non-empty text")
    months = plan.get("warning_months")
    if isinstance(months, bool) or not isinstance(months, int) or months < 1:
        problems.append("warning_months: expected a positive whole number")

    components = plan.get("components")
    if not isinstance(components, list) or not components:
        problems.append("components: expected a list with at least one record")
        components = []
    seen = set()
    for position, record in enumerate(components):
        if not isinstance(record, dict):
            problems.append(f"components[{position}]: expected a JSON object")
            continue
        label = record.get("id") if _text(record.get("id")) else f"components[{position}]"
        if label in seen:
            problems.append(f"{label}: duplicate id")
        seen.add(label)
        for field in ("id", "name", "version"):
            if not _text(record.get(field)):
                problems.append(f"{label}: {field} is missing")
        # A placeholder such as TODO would leave the reader with no page to open.
        if not _web_address(record.get("source")):
            problems.append(f"{label}: source must be an http or https address with a host name")
        if parse_date(record.get("checked_on")) is None:
            problems.append(f"{label}: checked_on must be a YYYY-MM-DD date")
        model = record.get("support_model")
        if model not in MODELS:
            problems.append(f"{label}: support_model must be one of {', '.join(MODELS)}")
        elif model == "dated" and parse_date(record.get("support_ends")) is None:
            problems.append(f"{label}: support_ends must be a YYYY-MM-DD date")
        elif model == "latest-only" and "support_ends" in record:
            problems.append(f"{label}: support_ends does not belong to a latest-only record")

    schedule = plan.get("upgrade_schedule")
    if not isinstance(schedule, list) or not schedule:
        problems.append("upgrade_schedule: expected a list with at least one entry")
        schedule = []
    for position, entry in enumerate(schedule):
        label = f"upgrade_schedule[{position}]"
        if not isinstance(entry, dict):
            problems.append(f"{label}: expected a JSON object")
            continue
        for field in ("target", "method"):
            if not _text(entry.get(field)):
                problems.append(f"{label}: {field} is missing")
        if not _cadence(entry.get("cadence")):
            problems.append(f"{label}: cadence must be one of {', '.join(CADENCES)}")
        if entry.get("evidence") != EVIDENCE:
            problems.append(f"{label}: evidence must be {EVIDENCE}")

    rules = plan.get("rules")
    emergency = rules.get("emergency_security_patch") if isinstance(rules, dict) else None
    if not isinstance(emergency, dict) or emergency.get("waits_for_schedule") is not False:
        problems.append("rules: emergency_security_patch.waits_for_schedule must be false")
    elif not _text(emergency.get("requirement")):
        problems.append("rules: emergency_security_patch.requirement is missing")
    canary = rules.get("next_version_canary") if isinstance(rules, dict) else None
    if canary is not None and (
        not isinstance(canary, dict)
        or not _text(canary.get("environment"))
        or not _cadence(canary.get("cadence"))
    ):
        problems.append("rules: next_version_canary needs an environment and a known cadence")
    return problems


def classify(plan, as_of):
    """Return the components with a status, in a stable order. The data must be valid."""
    limit = add_months(as_of, plan["warning_months"])
    rows = []
    for record in plan["components"]:
        row = dict(record)
        if record["support_model"] == "latest-only":
            row["status"], row["ends"] = "tracked", None
        else:
            ends = parse_date(record["support_ends"])
            row["ends"] = ends
            # The end date itself is still a supported day.
            row["status"] = "expired" if ends < as_of else "ending" if ends <= limit else "supported"
        rows.append(row)
    return sorted(rows, key=lambda row: (row["ends"] or datetime.date.max, row["id"]))


def _cell(raw):
    return str(raw).replace("|", "\\|").replace("\n", " ").strip()


def _table(rows, with_end):
    if not rows:
        return [EMPTY]
    head = ["Bileşen", "Sürüm"] + (["Destek bitişi"] if with_end else []) + ["Son denetim", "Kaynak", "Not"]
    lines = ["| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |"]
    for row in rows:
        cells = [row["name"], row["version"]]
        if with_end:
            cells.append(turkish_date(row["ends"]))
        cells += [turkish_date(parse_date(row["checked_on"])), row["source"], row.get("note", "")]
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    return lines


def build_report(plan, as_of):
    """Return the Markdown report. The same data and date always give the same text."""
    rows = classify(plan, as_of)
    months = plan["warning_months"]

    def pick(status):
        return [row for row in rows if row["status"] == status]

    emergency = plan["rules"]["emergency_security_patch"]
    lines = [
        "# Aylık destek yaşam döngüsü raporu",
        "",
        f"Rapor {turkish_date(as_of)} tarihine göre hazırlandı. Gereksinim {plan['requirement']} kalemidir.",
        "",
        f"- Destek süresi biten bileşen sayısı: {len(pick('expired'))}",
        f"- {months} ay içinde bitecek bileşen sayısı: {len(pick('ending'))}",
        f"- Desteği süren bileşen sayısı: {len(pick('supported'))}",
        f"- Bitiş tarihi yayımlanmayan bileşen sayısı: {len(pick('tracked'))}",
        "",
        "## Destek süresi bitenler",
        "",
        "Bu bileşenler artık yama almaz. Bu bileşenleri önce yükseltin.",
        "",
        *_table(pick("expired"), True),
        "",
        f"## {months} ay içinde bitecekler",
        "",
        "Bu bileşenlerin yükseltmesini şimdi planlayın.",
        "",
        *_table(pick("ending"), True),
        "",
        "## Desteği sürenler",
        "",
        *_table(pick("supported"), True),
        "",
        "## Bitiş tarihi yayımlanmayanlar",
        "",
        "Bu bileşenlerde yalnız en yeni sürüm yama alır. Yeni sürümü her ay kaynağından denetleyin.",
        "",
        *_table(pick("tracked"), False),
        "",
        "## Yükseltme takvimi",
        "",
        "| Ne yükseltilir | Ne zaman | Nasıl | Kanıt |",
        "| --- | --- | --- | --- |",
    ]
    for entry in plan["upgrade_schedule"]:
        cells = (entry["target"], CADENCES[entry["cadence"]], entry["method"], "rc ortamında uçtan uca test")
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    lines += [
        "",
        "## Kurallar",
        "",
        f"- Acil güvenlik yaması takvimi beklemez. Yama hemen uygulanır ({emergency['requirement']}).",
        "- Her yükseltme, rc ortamındaki uçtan uca test kanıtıyla yapılır.",
    ]
    canary = plan["rules"].get("next_version_canary")
    if canary:
        lines.append(
            f"- Bir sonraki sürüm {canary['environment']} ortamında denenir. "
            f"Sıklık: {CADENCES[canary['cadence']].lower()}."
        )
    return "\n".join(lines) + "\n"


def iso_date(text):
    day = parse_date(text)
    if day is None:
        raise argparse.ArgumentTypeError("expected a YYYY-MM-DD date")
    return day


def _same_file(first, second):
    """Tell if two paths reach one file. Relative paths and links count too."""
    try:
        return first.samefile(second)
    except OSError:
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--data", type=Path, default=DEV / "support_lifecycle.json")
    parser.add_argument("--as-of", type=iso_date, help="report date, YYYY-MM-DD (default: today)")
    parser.add_argument("--out", type=Path, help="write the report here instead of standard output")
    args = parser.parse_args(argv)

    if args.out and _same_file(args.out, args.data):
        print(f"{args.out}: --out must not be the --data file", file=sys.stderr)
        return 1
    try:
        plan = json.loads(args.data.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        print(f"{args.data}: cannot read a JSON object", file=sys.stderr)
        return 1
    problems = validate(plan)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    report = build_report(plan, args.as_of or datetime.date.today())
    if args.out:
        args.out.write_text(report, encoding="utf-8")
    else:
        sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
