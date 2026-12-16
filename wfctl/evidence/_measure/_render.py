"""`measurement.md` and the compact lines, generated from the summary.

Both hold figures, names of branches and models, and verdicts. Neither holds
message text, a command, a path from a log, or a credential.
"""
from __future__ import annotations

UNCERTAIN = "Uncertain: it holds events or review runs that may belong to another branch."


def render(summary: dict) -> str:
    """The report for a person: why each verification ran, what it
    accomplished, and what it cost."""
    reviews, values, outcome = summary["reviews"], summary["values"], summary["outcome"]
    out = [f"# Measurement: {summary['branch']}", ""]
    # First, since the report is pushed and its reader never sees the command's output.
    out += [UNCERTAIN, ""] if summary["uncertain"] else []
    out += ["## Why each verification ran", ""]
    out += _table(("Run", "Reason", "What made it due"),
                  [(r["name"], r["reason"], r["due"]) for r in reviews], "No review ran.")
    out += ["", "## What it accomplished", ""]
    out += _table(("Run", "Findings", "Caused by earlier fixes", "Ended"),
                  [(r["name"], _findings(r["findings"]), _shown(r["from_fixes"]), r["ended"])
                   for r in reviews], "No review ran.")
    out += _rounds(reviews)
    out += ["", f"- Verify runs: {len(outcome['verify'])}, of which "
                f"{sum(1 for v in outcome['verify'] if v['exit'] == 0)} passed",
            f"- Sign-offs: {len(outcome['sign_offs'])}",
            f"- PR: {_shown(outcome['pr']['value'])}",
            ""]
    if outcome["authorizations"]:
        out += ["### More review", ""]
        out += _table(("Approved", "Delivery", "Rounds added", "Reason", "How"),
                      [(a["ts"], _shown(a["delivery"]), _shown(a["added"] or "opened"),
                        _cell(a["reason"]), _shown(a["approved"]))
                       for a in outcome["authorizations"]], "")
        out += [""]
    out += ["## What it cost", ""]
    if reviews:
        out += _table(("Run", "Output tokens", "Elapsed"),
                      [(r["name"], _shown(r["tokens"]["value"]), _duration(r["seconds"]["value"]))
                       for r in reviews], "")
        out += [""]
    out += _table(("Figure", "Value", "How far to trust it"),
                  [(name, _shown(v["value"]), v["availability"]) for name, v in values.items()
                   if v["value"] is not None], "Nothing was measured.")
    stages = summary["breakdowns"]["stage"]
    out += ["", *_table(("Stage", "Calls", "Output tokens", "Recorded", "Inferred", "Seconds"),
                        [(name, row["calls"], row["output"], *_basis(row), row["seconds"])
                         for name, row in stages.items()],
                        "No calls were counted.")]
    reasons = (stages.get("unattributed") or {}).get("reasons") or {}
    usage = values["calls"]
    out += ["", f"- Attributed: {_attributed(summary['attribution'], detail=True)}",
            "- Unattributed: " + (", ".join(f"{name} {part['output']:,}"
                                            for name, part in reasons.items()) or "none"),
            f"- Usage collection: {usage['availability']}"
            + (f" ({usage['reason']})" if usage.get("reason") else "")]
    positions = summary["breakdowns"]["position"]
    out += ["", *_table(("Position", "Calls", "Output tokens", "Seconds"),
                        [(name, row["calls"], row["output"], row["seconds"])
                         for name, row in positions.items()], "No calls were counted.")]
    out += ["", "A recorded stage comes from a record that names the call, such as a review "
                "report. An inferred one comes from a rule reading flags and timing. Position is "
                "the pipeline step, and stage is what the call was doing. Waiting time includes "
                "reading, so it's an upper bound on the person's effort.", "", "## Unavailable", ""]
    out += [f"- {gap['name']}: {gap['reason']}" for gap in summary["unavailable"]] or ["- none"]
    return "\n".join([*out, ""])


def _rounds(reviews: list[dict]) -> list[str]:
    """What was decided about each plan and testing review's findings. A round
    nobody recorded shows as unavailable, and a branch with no recorded round
    shows no table."""
    passes = [(r["name"], r["dispositions"]) for r in reviews if r["type"] in ("plan", "testing")]
    if not any("round" in found for _, found in passes):
        return []
    rows = []
    for name, found in passes:
        counts = [_shown(found.get(key)) for key in ("raised", "repeated", "fixed", "undecided")]
        rows.append((name, *counts, _findings(found["by_disposition"]) if "round" in found
                     else found["reason"]))
    return ["", "## Review rounds", "",
            *_table(("Round", "Raised", "Repeated", "Fixed", "Undecided", "Decisions"), rows, "")]


def compact(summary: dict, folder: str) -> str:
    """The lines `wfctl measure` prints."""
    values = summary["values"]
    intervals = summary["intervals"]
    open_note = ", open" if any(i["end"] is None for i in intervals) else ""
    plural = "interval" if len(intervals) == 1 else "intervals"
    groups: dict[str, int] = {}
    for review in summary["reviews"]:
        groups[review["group"]] = groups.get(review["group"], 0) + 1
    counted = ", ".join(f"{name} {n}" for name, n in sorted(groups.items()))
    fixes = [r["from_fixes"] for r in summary["reviews"] if isinstance(r["from_fixes"], int)]
    gaps = ", ".join(g["name"] for g in summary["unavailable"])
    return "\n".join([
        f"✓ measured {summary['branch']} ({len(intervals)} {plural}{open_note})",
        f"  tokens out {_shown(values['tokens.output']['value'])} · "
        f"agent time {_duration(values['agent_time']['value'])} · "
        f"effort {_duration(values['agent_effort']['value'])} · "
        f"waiting {_duration(values['waiting_time']['value'])}",
        f"  reviews {len(summary['reviews'])}" + (f" ({counted})" if counted else "")
        + f" · from earlier fixes: {sum(fixes) if fixes else 'unavailable'}",
        "  " + ("attribution: no calls" if not sum(summary["attribution"]["calls"].values())
                else f"attributed {_attributed(summary['attribution'], detail=False)}"),
        f"  unavailable {len(summary['unavailable'])}: {gaps}",
        f"  {folder}/measurement.md",
        *([UNCERTAIN] if summary["uncertain"] else []),
    ])


def _basis(row: dict) -> tuple[object, object]:
    """A stage row's recorded and inferred output tokens. The unattributed row
    has neither, and shows a dash rather than a 0 that reads as measured."""
    if "basis" not in row:
        return ("—", "—")
    return tuple(row["basis"].get(name, {}).get("output", 0) for name in ("recorded", "inferred"))


def _attributed(attribution: dict, *, detail: bool) -> str:
    output = attribution["output"]
    total = sum(output.values())
    if not sum(attribution["calls"].values()):
        return "no calls"

    def share(amount: int) -> int:
        return round(100 * amount / total) if total else 0

    known = share(output["recorded"] + output["inferred"])
    if detail:
        return (f"{known}% of output tokens ({share(output['recorded'])}% recorded, "
                f"{share(output['inferred'])}% inferred)")
    return f"{known}% of output tokens ({share(output['recorded'])}% recorded)"


def _table(headings: tuple[str, ...], rows: list[tuple], empty: str) -> list[str]:
    if not rows:
        return [empty]
    lines = ["| " + " | ".join(headings) + " |", "|" + " --- |" * len(headings)]
    return lines + ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]


def _cell(text: object) -> str:
    """Typed text on one line, with each `|` escaped so it can't end the cell."""
    return " ".join(str(text or "").split()).replace("|", "\\|")


def _shown(amount: object) -> str:
    if amount is None:
        return "unavailable"
    return f"{amount:,}" if isinstance(amount, int) else str(amount)


def _findings(counts: dict | str) -> str:
    if isinstance(counts, str):
        return counts
    return ", ".join(f"{n} {severity}" for severity, n in counts.items() if n) or "none"


def _duration(seconds: int | None) -> str:
    if seconds is None:
        return "unavailable"
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m {secs:02d}s"
