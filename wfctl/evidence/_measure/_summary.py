"""The summary, computed from the records alone.

Nothing here reads a log, the state folder, or git, so `measurement.json` can
be rebuilt wherever the records file is
(`docs/architecture/design/1143-summary-derives-from-records.md`).
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Collection
from datetime import datetime

from .._rounds import GROUPS
from ._activity import RULES, SIGN_OFFS, Label, attribute
from ._records import FORMAT, SCHEMA, Records, in_intervals, instant, total, unavailable, usage_gap, value

TOKENS = ("input", "cache_write", "cache_read", "output")
# A prompt this close to a restart's keystrokes is the hook typing, not a person.
_RESTART_MATCH = 3
# A compaction summary this close to a recorded compaction is the same one.
_COMPACTION_MATCH = 60
# A transcript's install line this close to an install event of the same
# version is the same install, since it is printed after the event is written.
_INSTALL_MATCH = 120
# wfctl 0.33.0 and older let the agent sign off at the round cap and logged
# it under this event. The command is gone, but a branch's log keeps the
# event, so `measure` still names the agent as who signed off on those.
_AGENT_SIGN_OFFS = {"review-agent-sign-off"}
# The kinds the activity rules read.
_EVIDENCE = ("call", "event", "review-run", "review-report", "review-pass", "commit")


def summarize(records: Records, *, records_sha: str = "", mixed: bool = False) -> dict:
    by_kind: dict[str, list[dict]] = defaultdict(list)
    for (kind, _), record in records.by_id.items():
        by_kind[kind].append(record)
    for found in by_kind.values():
        found.sort(key=_time_order)

    extractions = by_kind["extraction"]
    latest = extractions[-1] if extractions else {}
    intervals = [(r.get("start"), r.get("end")) for r in by_kind["enrollment"]] or [(None, None)]

    def inside(kind: str) -> list[dict]:
        return [r for r in by_kind[kind] if r.get("ts") and in_intervals(r["ts"], intervals)]

    calls, prompts, events = inside("call"), inside("prompt"), inside("event")
    # The label is often added mid-step, so attribution reads every event.
    all_events = by_kind["event"]
    delivery = [c for c in calls if not c.get("measurement")]
    compactions = _compactions(inside("compaction"))
    agent_time, measuring_time, call_seconds, uncertain = _agent_time(
        calls, prompts, by_kind["final-context"])
    availability, gap = usage_gap(records)

    values = {}
    for name in TOKENS:
        values[f"tokens.{name}"] = _usage(sum(c[name] for c in delivery), "tokens", availability, gap,
                                          "inferred")
    values["calls"] = _usage(len(delivery), "calls", availability, gap, "recorded")
    values["agent_time"] = _usage(agent_time, "seconds", availability, gap, "inferred")
    # Subagents run inside a coordinator's turn, often side by side, so their
    # seconds count toward effort but not toward agent time.
    effort = sum(call_seconds.get(c["id"], 0) for c in delivery)
    unsure = uncertain and availability == "measured"
    values["agent_effort"] = _usage(int(effort), "seconds", "partial" if unsure else availability,
                                    "subagent-time-uncertain" if unsure else gap, "inferred")
    values["uncertain_effort"] = _usage(uncertain, "seconds", availability, gap, "inferred")
    values["measuring_time"] = _usage(measuring_time, "seconds", availability, gap, "inferred")
    values["waiting_time"] = _usage(_waiting(prompts, events), "seconds", availability, gap, "inferred")
    values["prompts"] = _usage(len(prompts), "prompts", availability, gap, "recorded")
    values["compactions"] = _usage(len(compactions), "compactions", availability, gap, "recorded")
    # A run with no start can't be placed in an interval, so it counts as a gap
    # in the total rather than dropping out of it.
    values["review_time"] = _review_time(inside("review-run")
                                         + [r for r in by_kind["review-run"] if not r.get("ts")])
    values["restarts"] = value(sum(1 for e in events if e.get("restart")), "restarts", "wfctl")
    for name, event in (("session_start", "start"), ("session_end", "end")):
        times = [e["ts"] for e in events if e["event"] == event]
        picked = (times[0] if event == "start" else times[-1]) if times else None
        values[name] = (value(picked, "time", "wfctl") if picked
                        else unavailable("time", "wfctl", "not-recorded"))
    opened = [e for e in events if e["event"] == "pr-open"]
    values["pr_opened"] = (value(opened[-1]["number"], "pr", "tracker") if opened
                           else unavailable("pr", "tracker", "no-open-pr-found"))
    values["context_split"] = unavailable("tokens", "agent", "not-attributable")
    values["active_effort"] = unavailable("seconds", "agent", "not-recorded")
    evidence = {kind: (calls if kind == "call" else all_events if kind == "event" else by_kind[kind])
                for kind in _EVIDENCE}
    breakdowns = _breakdowns(calls, attribute(evidence), call_seconds, compactions,
                             by_kind["review-pass"])

    summary = {
        "schema": SCHEMA,
        "rules": RULES,
        "extractor": latest.get("extractor"),
        "branch": latest.get("branch"),
        "head": latest.get("head"),
        "intervals": _intervals(by_kind["enrollment"], delivery, latest.get("cutoff")),
        "records": {"file": "measurement-records.jsonl", "format": FORMAT, "sha256": records_sha},
        "identity": {**_identity(by_kind, calls, latest),
                     "installs": _installs(events, inside("install"))},
        # Whether a record may be another branch's (`_sources.may_be_anothers`).
        "uncertain": mixed,
        "values": values,
        "breakdowns": breakdowns,
        "attribution": _attribution(breakdowns["stage"], values["calls"]["availability"]),
        "reviews": _reviews(by_kind, calls),
        "findings": _findings(by_kind),
        "outcome": _outcome(events, inside("review-report"), values["pr_opened"]),
        "unavailable": [{"name": name, "reason": v.get("reason")} for name, v in values.items()
                        if v["availability"] == "unavailable"],
    }
    summary["digest"] = hashlib.sha256(
        json.dumps({**summary, "records": None}, sort_keys=True).encode()).hexdigest()
    return summary


def _usage(amount: float, unit: str, availability: str, reason: str | None, attribution: str) -> dict:
    """A figure taken from the agent's logs, carrying how much of them was read."""
    if availability == "unavailable":
        return unavailable(unit, "agent", reason or "no-log-of-branch")
    return value(amount, unit, "agent", availability=availability, attribution=attribution, reason=reason)


def _time_order(record: dict) -> tuple[bool, datetime, str]:
    """By instant, since `.900Z` sorts before `Z` as text. Untimed records first."""
    ts = record.get("ts")
    return (bool(ts), instant(ts) if ts else datetime.min, record["id"])


def _seconds(start: str, end: str) -> float:
    return (instant(end) - instant(start)).total_seconds()


def _agent_time(calls: list[dict], prompts: list[dict],
                notices: list[dict]) -> tuple[int, int, dict[str, float], int]:
    """Delivery and measuring seconds, each call's share for the breakdowns,
    and the delivery subagent seconds nobody can place.

    A turn runs from its prompt to the agent's last call before the next one.
    Each call takes the time since the step before it, so a breakdown's rows
    add up to the turns they came from, and a turn's time splits by each
    call's own `measurement` rather than going whole to one side.
    """
    turns: dict[tuple, list[dict]] = defaultdict(list)
    subagents: dict[str, list[dict]] = defaultdict(list)
    for call in calls:
        if call.get("turn") is not None:
            turns[(call["session"], call["turn"])].append(call)
        elif call.get("subagent"):
            subagents[call["subagent"]].append(call)
    started = {(p["session"], p["turn"]): p["ts"] for p in prompts}
    shares: dict[str, float] = {}
    totals = [0.0, 0.0]
    for key, found in turns.items():
        previous = started.get(key)
        if previous is None:
            continue
        for call in sorted(found, key=_time_order):
            # A copied record can predate its prompt.
            shares[call["id"]] = max(0.0, _seconds(previous, call["ts"]))
            totals[bool(call.get("measurement"))] += shares[call["id"]]
            if instant(call["ts"]) > instant(previous):
                previous = call["ts"]
    # A subagent runs inside a coordinator's turn, so its time isn't added to
    # the turns' total. A subagent continued in a later turn keeps its id, so
    # a prompt between two of its calls may start a new leg, and that gap takes
    # no share. Otherwise the idle time between legs would count as effort. The
    # prompt may also be another task's notice, so unless this subagent's own
    # completion notice is in the gap, the gap is reported as uncertain.
    turn_starts: dict[str, list[str]] = defaultdict(list)
    for p in prompts:
        turn_starts[p["session"]].append(p["ts"])
    uncertain = 0.0
    for subagent, found in subagents.items():
        found.sort(key=_time_order)
        for before, call in zip([found[0], *found], found):
            low, high = instant(before["ts"]), instant(call["ts"])
            prompted = any(low < instant(t) <= high for t in turn_starts[call["session"]])
            shares[call["id"]] = 0 if prompted else _seconds(before["ts"], call["ts"])
            stopped = any(n["subagent"] == subagent and low <= instant(n["ts"]) <= high
                          for n in notices)
            if prompted and not stopped and not call.get("measurement"):
                uncertain += _seconds(before["ts"], call["ts"])
    return int(totals[0]), int(totals[1]), shares, int(uncertain)


def _waiting(prompts: list[dict], events: list[dict]) -> int:
    # Only a send that succeeded typed into the pane.
    restarts = [e["ts"] for e in events if e["event"] == "session-restart-send" and e.get("exit") == 0]
    return int(sum(
        p["wait_s"] for p in prompts
        if p["sender"] == "person" and p.get("wait_s") is not None
        and not any(abs(_seconds(t, p["ts"])) <= _RESTART_MATCH for t in restarts)))


def _review_time(runs: list[dict]) -> dict:
    parts = [_run_time(r) for r in runs]
    return total(parts, "seconds", "review") if parts else value(0, "seconds", "review")


def _run_time(run: dict) -> dict:
    started, completed = run.get("started"), run.get("completed")
    if not completed:
        return unavailable("seconds", "review", "never-completed")
    if not started:
        return unavailable("seconds", "review", "start-not-utc")
    seconds = _seconds(started, completed)
    if seconds < 0:
        return unavailable("seconds", "review", "completed-before-start")
    return value(int(seconds), "seconds", "review")


def _compactions(found: list[dict]) -> list[dict]:
    recorded = [r for r in found if r.get("recorded")]
    unmatched = [r for r in found if not r.get("recorded") and not any(
        q["session"] in r.get("sessions", [r["session"]]) and abs(_seconds(q["ts"], r["ts"])) <= _COMPACTION_MATCH
        for q in recorded)]
    return recorded + unmatched


def _row(rows: dict[str, Counter], key: str, record: dict, seconds: float = 0) -> None:
    rows[key]["calls"] += 1
    rows[key]["seconds"] += int(seconds)
    for name in TOKENS:
        rows[key][name] += record.get(name) or 0


def _breakdowns(calls: list[dict], labels: dict[str, Label], shares: dict[str, float],
                compactions: list[dict], passes: list[dict]) -> dict:
    by_writer = {(p["session"], p["writer"]): p["id"] for p in passes if p.get("writer")}
    tables: dict[str, dict[str, Counter]] = {
        name: defaultdict(Counter) for name in ("role", "stage", "position", "model", "iteration")}
    # Each stage row's split by basis, and the unattributed row's by reason.
    parts: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    apart: dict[str, Counter] = {"measuring": Counter(), "compaction": Counter()}
    for call in calls:
        seconds = shares.get(call["id"], 0)
        if call.get("measurement"):
            _row(apart, "measuring", call, seconds)
            continue
        label = labels[call["id"]]
        _row(tables["role"], call["role"], call, seconds)
        _row(tables["stage"], label.activity, call, seconds)
        _row(tables["position"], label.position, call, seconds)
        part = parts[label.activity][label.reason or label.basis]
        part["calls"] += 1
        part["output"] += call.get("output") or 0
        _row(tables["model"], str(call.get("model")), call, seconds)
        iteration = (f"{call['group']}/{call['run']}" if call.get("run") is not None
                     else by_writer.get((call["session"], call.get("subagent"))))
        if iteration:
            _row(tables["iteration"], iteration, call, seconds)
    for compaction in compactions:
        _row(apart, "compaction", compaction)
    found = {name: {k: dict(v) for k, v in rows.items()} for name, rows in tables.items()}
    for activity, row in found["stage"].items():
        row["reasons" if activity == "unattributed" else "basis"] = {
            k: dict(v) for k, v in sorted(parts[activity].items())}
    return {**found, **{name: dict(row) for name, row in apart.items()}}


def _attribution(stage: dict[str, dict], usage: str) -> dict:
    """The recorded, inferred, and unattributed shares, from the stage rows so
    the two can't disagree."""
    shares: dict[str, dict[str, int]] = {unit: {"recorded": 0, "inferred": 0, "unattributed": 0}
                                         for unit in ("calls", "output")}
    for activity, row in stage.items():
        for basis, part in (row.get("basis") or {}).items():
            for unit in shares:
                shares[unit][basis] += part[unit]
        if activity == "unattributed":
            for unit in shares:
                shares[unit]["unattributed"] += row[unit]
    return {**shares, "usage": usage}


def _intervals(enrollments: list[dict], calls: list[dict], cutoff: str | None) -> list[dict]:
    """Each interval with the calls credited to it.

    Intervals can overlap, such as a recovered range over a label interval. A
    call is credited once, to the first label interval holding it, and to the
    first recovered one only when no label interval does, so a reader never
    takes a prospective call for a recovered one.
    """
    ordered = sorted(enrollments, key=lambda r: r.get("source") != "label")
    credited: Counter[int] = Counter()
    for c in calls:
        holder = next((i for i, r in enumerate(ordered)
                       if in_intervals(c["ts"], [(r.get("start"), r.get("end"))])), None)
        if holder is not None:
            credited[holder] += 1
    shown = [{"start": r.get("start"), "end": r.get("end"), "cutoff": cutoff,
              "source": r.get("source"), "calls": credited[i]} for i, r in enumerate(ordered)]
    return sorted(shown, key=lambda i: (i["start"] or "", i["source"] or ""))


def _installs(events: list[dict], transcripts: list[dict]) -> list[dict]:
    """Each install, from its event, or from the transcript where it was made
    before events were written, which gives no hash."""
    logged = [e for e in events if e["event"] == "install"]
    found = [{"ts": e["ts"], "layer": e.get("layer", "unknown"),
              "version": e.get("wfctl_version", "unknown"),
              "hash": e.get("content_hash", "unknown"), "source": "event"} for e in logged]
    for line in transcripts:
        if any(e.get("wfctl_version") == line["version"]
               and abs(_seconds(e["ts"], line["ts"])) <= _INSTALL_MATCH for e in logged):
            continue
        # Every install writes the base layer.
        found.append({"ts": line["ts"], "layer": "base", "version": line["version"],
                      "hash": "unknown", "source": "transcript"})
    return sorted(found, key=lambda i: (i["ts"], i["layer"]))


def _identity(by_kind: dict[str, list[dict]], calls: list[dict], latest: dict) -> dict:
    observed = Counter(c["model"] for c in calls if c.get("model"))
    requested = Counter(c["requested"] for c in calls if c.get("requested"))
    changes: list[dict] = []
    last: dict[str, str] = {}
    for call in calls:
        if call["role"] != "coordinator" or not call.get("model"):
            continue
        if last.get(call["session"], call["model"]) != call["model"]:
            changes.append({"ts": call["ts"], "from": last[call["session"]], "to": call["model"]})
        last[call["session"]] = call["model"]

    hashes: dict[str, list[str]] = defaultdict(list)
    for extraction in by_kind["extraction"]:
        for layer, installed in (extraction.get("layers") or {}).items():
            bundle = installed.get("content_hash")
            if bundle and bundle not in hashes[layer]:
                hashes[layer].append(bundle)
    layer = "base" if "base" in hashes else next(iter(sorted(hashes)), None)
    if layer is None:
        skills = unavailable("hash", "wfctl", "no-install-manifest")
    else:
        changed = any(len(found) > 1 for found in hashes.values())
        skills = value(None, "hash", "wfctl", availability="partial" if changed else "measured")
        skills["value"] = hashes[layer][-1]
    trunk = latest.get("trunk_config")
    config = (value(None, "blob", "git") | {"value": trunk} if trunk
              else unavailable("blob", "git", "no-trunk-config"))

    return {
        "agents": sorted({h["version"] for h in by_kind["host"]}),
        "models": {"observed": dict(observed), "requested": dict(requested), "changes": changes,
                   "reviewer_mismatches": _mismatches(by_kind["review-run"], calls)},
        "extractor": latest.get("extractor"),
        "skills": skills,
        "trunk_config": config,
    }


def _mismatches(runs: list[dict], calls: list[dict]) -> list[dict]:
    """Slots that ran on a model other than the one asked for, where both are known."""
    observed: dict[tuple, set[str]] = defaultdict(set)
    for call in calls:
        if call.get("slot") and call.get("model"):
            observed[(call.get("group"), call.get("run"), call["slot"])].add(call["model"])
    found = []
    for run in runs:
        for reviewer in run.get("reviewers") or []:
            asked = reviewer.get("model")
            for model in sorted(observed.get((run.get("group"), run.get("run"), reviewer.get("id")), ())):
                if asked and not model.startswith(asked):
                    found.append({"group": run["group"], "run": run["run"], "slot": reviewer["id"],
                                  "requested": asked, "observed": model})
    return found


def _root(findings: dict[str, dict], finding: str) -> str:
    """The first finding of the defect `finding` raises, following `same_as`."""
    seen = {finding}
    while True:
        target = findings[finding].get("same_as")
        if target not in findings or target in seen:
            return finding
        seen.add(target)
        finding = target


def _defects(findings: Collection[dict]) -> dict[str, str]:
    """The defect each finding raises, by the finding's full ID.

    A plan or testing review keeps a finding's ID from round to round, so its
    rounds are joined by that ID. A link names the round before it, and the
    chain would break at a round whose file can't be read.
    """
    def key(name: str) -> str:
        group, _, rest = name.partition("/")
        return f"{group}/{rest.rpartition('/')[2]}" if group in GROUPS else name

    links: dict[str, dict] = {}
    for finding in findings:
        own = key(finding["id"])
        links.setdefault(own, {})
        target = key(finding.get("same_as") or finding["id"])
        if target != own:
            links[own] = {"same_as": target}
            links.setdefault(target, {})
    return {f["id"]: _root(links, key(f["id"])) for f in findings}


def _counts(own: list[dict]) -> dict:
    """Raised, distinct, repeated, and duplicate findings. A link naming the
    same run is a duplicate, and one naming an earlier run is a repeat."""
    linked = [f for f in own if f.get("same_as")]
    here = [f for f in linked if f["same_as"].split("/")[1] == f["id"].split("/")[1]]
    return {
        "raised": len(own),
        "distinct": len(own) - len(linked),
        "repeated": len(linked) - len(here),
        "duplicates": len(here),
        "by_disposition": dict(Counter(f["disposition"] for f in own if f.get("disposition"))),
    }


def _round_counts(own: list[dict]) -> dict:
    """One round's counts, or every round's together.

    Only an open finding is raised, since a report carries each fixed one
    forward for good. Fixed and undecided come from the latest round that has
    the defect, under whatever ID, so one decided later doesn't stay undecided
    in the total. Two findings linked within that round each count, since each
    needs its own decision.
    """
    defects = _defects(own)
    last: dict[str, int] = {}
    for finding in own:
        defect = defects[finding["id"]]
        last[defect] = max(finding["run"], last.get(defect, 0))
    latest = [f for f in own if f["run"] == last[defects[f["id"]]]]
    return {
        **_counts([f for f in own if f["status"] == "open"]),
        "by_disposition": dict(Counter(f["disposition"] for f in own if f.get("disposition"))),
        "fixed": sum(1 for f in latest if f["status"] == "fixed"),
        "undecided": sum(1 for f in latest
                         if f["status"] == "open" and not f.get("disposition")),
    }


def _round_dispositions(tables: list[dict], findings: list[dict], this: dict,
                        following: dict | None) -> dict:
    """What was decided in the round recorded after this pass and before the
    next. One that can be read wins over one that can't, since a damaged file
    is placed only by when it was last written."""
    inside = [t for t in tables if instant(t["ts"]) >= instant(this["ts"])
              and (following is None or instant(t["ts"]) < instant(following["ts"]))]
    if not inside:
        return {"availability": "unavailable", "reason": "not-recorded"}
    table = max(inside, key=lambda t: (t["availability"] == "measured", instant(t["ts"]), t["run"]))
    if table["availability"] != "measured":
        return {"availability": "unavailable", "reason": table.get("reason")}
    own = [f for f in findings if f["run"] == table["run"]]
    return {"availability": "measured", "round": table["run"], **_round_counts(own),
            "by_evidence": dict(Counter(f["evidence_kind"] for f in own if f.get("evidence_kind")))}


def _dispositions(table: dict | None, own: list[dict], reviewers: list[dict]) -> dict:
    """What was decided about one run's findings, or why that isn't known."""
    if table is None:
        return {"availability": "unavailable", "reason": "not-recorded"}
    if table["availability"] == "unavailable":
        return {"availability": "unavailable", "reason": table.get("reason")}
    asked = {r["id"]: r for r in reviewers}
    slots = {}
    for slot in sorted({*table.get("slots", []), *(f["slot"] for f in own if f.get("slot"))}):
        reviewer = asked.get(slot, {})
        slots[slot] = {**_counts([f for f in own if f.get("slot") == slot]),
                       "requested": reviewer.get("model") or "unavailable",
                       "observed": reviewer.get("observed") or []}
    result = {
        "availability": table["availability"], **_counts(own),
        "by_evidence": dict(Counter(f["evidence_kind"] for f in own if f.get("evidence_kind"))),
        "slots": slots,
    }
    if table.get("reason"):
        result["reason"] = table["reason"]
    return result


def _on_committed_code(verify: dict) -> bool:
    """Whether a verify event says its run started with no uncommitted changes.

    An event written before wfctl recorded the flag (#1199) can't say which code
    it ran on, so it doesn't count. The same goes for a value that isn't a
    boolean, since only an edited log holds one.
    """
    return verify.get("dirty") is False


def _verified(finding: dict, findings: dict[str, dict], by_kind: dict[str, list[dict]]) -> bool:
    """Whether every correcting commit was checked afterwards: by a later run of
    the group that covered it and didn't raise the defect again, or by a full
    verify that passed on committed code after the commit."""
    made = {c["sha"]: c["ts"] for c in by_kind["commit"]}
    # Only a table whose reports still match can show the defect wasn't raised
    # again. A partial one may number findings in a report that has changed.
    tables = {(t["group"], t["run"]) for t in by_kind["finding-table"]
              if t["availability"] == "measured"}
    root = _root(findings, finding["id"])

    def held(run: dict) -> bool:
        key = (run["group"], run["run"])
        return (run["group"] == finding["group"] and run["run"] > finding["run"]
                and bool(run.get("completed")) and key in tables
                and not any((f["group"], f["run"]) == key and _root(findings, i) == root
                            for i, f in findings.items()))

    later = [run for run in by_kind["review-run"] if held(run)]

    parent = {c["sha"]: c.get("parent") for c in by_kind["commit"]}
    for c in by_kind["commit"]:
        below = c["sha"]
        for merge in c.get("merges") or []:
            if isinstance(merge, str):
                parent[merge], below = below, merge

    def holds(head: object, sha: str) -> bool:
        """Whether `sha` is `head` or one of its first-parent ancestors on the branch."""
        seen = set()
        while isinstance(head, str) and head not in seen:
            if head == sha:
                return True
            seen.add(head)
            head = parent.get(head)
        return False

    def checked(sha: str) -> bool:
        if any(sha in run.get("commits", []) for run in later):
            return True
        # A light verify runs only the tests named like the changed files. An
        # inconclusive one ran while the tree changed, and a record with no
        # `inconclusive` can't say it didn't.
        return sha in made and any(
            e["event"] == "verify" and e.get("verify_kind") == "full" and e.get("exit") == 0
            and e.get("inconclusive") is False and _on_committed_code(e) and e["ts"] >= made[sha]
            and holds(e.get("sha"), sha)
            for e in by_kind["event"])

    return all(checked(sha) for sha in finding["commits"])


def _effort(findings: dict[str, dict], by_kind: dict[str, list[dict]]) -> list[dict]:
    """Each fixed finding's commits and whether the fix was checked. Nothing
    attributes tokens to one finding yet (#1180)."""
    found = []
    for name, finding in sorted(findings.items()):
        commits = finding.get("commits")
        withheld = "commits" in finding.get("withheld", [])
        count = len(commits) if commits else finding.get("commit_count")
        if not count:
            continue
        entry = {"id": name, "commit_count": count,
                 "tokens": {"availability": "unavailable", "reason": "not-attributable"}}
        if withheld:
            entry |= {"commits": "withheld", "verification": "withheld"}
        else:
            entry["verification"] = (
                # An edited record can give a count and name no commit to check.
                "verified" if commits and _verified(finding, findings, by_kind)
                else "unverified")
        found.append(entry)
    return found


def _security(findings: dict[str, dict]) -> dict:
    """Security findings, counted from fields that disclose nothing."""
    own = [f for f in findings.values() if f.get("security")]
    defects = _defects(findings.values())
    # A round's report carries each fixed finding forward, which raises nothing.
    raised = [f for f in own if f.get("status") != "fixed"]
    by_evidence: dict[str, Counter[str]] = defaultdict(Counter)
    for finding in own:
        if finding.get("disposition") and finding.get("evidence_kind"):
            by_evidence[finding["disposition"]][finding["evidence_kind"]] += 1
    return {
        "raised": {
            "per_run": dict(Counter(f"{f['group']}/{f['run']}" for f in raised)),
            # A plan or testing review round has no slots.
            "per_slot": dict(Counter(f"{f['group']}/{f['run']}/{f.get('slot')}" for f in raised
                                     if f["group"] not in GROUPS)),
        },
        # Once per defect, however often it was raised.
        "confirmed": len({defects[f["id"]] for f in own
                          if f.get("vulnerability") == "confirmed"}),
        "unknown_classification": sum(1 for f in raised if not f.get("vulnerability")),
        "by_disposition": dict(Counter(f["disposition"] for f in own if f.get("disposition"))),
        "by_evidence": {k: dict(v) for k, v in by_evidence.items()},
    }


def _findings(by_kind: dict[str, list[dict]]) -> dict:
    # A round whose file can't be read now keeps the findings an earlier
    # collection stored, and counting those would read as measured.
    unread = {(t["group"], t["run"]) for t in by_kind["finding-table"]
              if t["group"] in GROUPS and t["availability"] != "measured"}
    findings = {f["id"]: f for f in by_kind["finding"] if (f["group"], f["run"]) not in unread}
    groups = {
        group: (_round_counts if group in GROUPS else _counts)(
            [f for f in findings.values() if f["group"] == group])
        for group in sorted({f["group"] for f in findings.values()})
    }
    return {"groups": groups, "security": _security(findings),
            "effort": _effort(findings, by_kind)}


def _reviews(by_kind: dict[str, list[dict]], calls: list[dict]) -> list[dict]:
    """Every review iteration, including ones that never finished. Nothing here
    says who asked for one or whether it was worth running."""
    return [*_run_entries(by_kind, calls), *_pass_entries(by_kind, calls)]


def _entry(group: str, run: int, *, due: str, reason: str, method: object, reviewers: list[dict],
           tokens: dict, seconds: dict, findings: dict | str, reports: list[dict],
           from_fixes: int | str, commits_after: int | str | None, ended: str,
           dispositions: dict) -> dict:
    """One iteration's fields. A run and a pass derive them differently, and
    this keeps the two from drifting apart on which fields there are."""
    return {"name": f"{group} {run}", "type": group, "group": group, "run": run, "due": due,
            "reason": reason, "method": method, "reviewers": reviewers, "tokens": tokens,
            "seconds": seconds, "findings": findings, "reports": reports, "from_fixes": from_fixes,
            "commits_after": commits_after, "ended": ended, "dispositions": dispositions}


def _run_method(run: dict, events: list[dict]) -> object:
    """The run's own method, with the bundle from the latest install before it
    started where the run saved none, since a reinstall changes it."""
    method = run.get("method")
    if (method or {}).get("bundle") or not run.get("started"):
        return method or "unavailable"
    before = [e for e in events if e["event"] == "install" and e.get("content_hash")
              and e["ts"] <= run["started"]]
    if not before:
        return method or "unavailable"
    return {**(method or {}), "bundle": before[-1]["content_hash"]}


def _run_entries(by_kind: dict[str, list[dict]], calls: list[dict]) -> list[dict]:
    """The code, security, and other group runs, from their run folders."""
    sign_offs = [e for e in by_kind["event"] if e["event"] in SIGN_OFFS - {"sign-off"}]
    commits = by_kind["commit"]
    reports: dict[tuple, list[dict]] = defaultdict(list)
    for report in by_kind["review-report"]:
        reports[(report["group"], report["run"])].append(report)
    groups: dict[str, list[dict]] = defaultdict(list)
    for run in by_kind["review-run"]:
        groups[run["group"]].append(run)

    found: list[dict] = []
    for group, runs in sorted(groups.items()):
        runs.sort(key=lambda r: r["run"])
        # A first group's own approval covers that group and no other.
        covering = [s for s in sign_offs
                    if s["event"] != "review-first-sign-off" or s.get("group") == group]
        for previous, run, following in zip([None, *runs], runs, [*runs[1:], None]):
            until = following["ts"] if following else None
            own = [c for c in calls if c.get("group") == group and c.get("run") == run["run"]]
            listed = reports[(group, run["run"])]
            reviewers = [{**r, "observed": sorted({c["model"] for c in own if c.get("slot") == r["id"]
                                                   and c.get("model")})}
                         for r in run.get("reviewers") or []]
            table = next((t for t in by_kind["finding-table"]
                          if (t["group"], t["run"]) == (group, run["run"])), None)
            found.append(_entry(
                group, run["run"],
                due=_due(previous, run, covering),
                reason=run.get("reason") or "unavailable",
                method=_run_method(run, by_kind["event"]),
                reviewers=reviewers,
                dispositions=_dispositions(
                    table, [f for f in by_kind["finding"]
                            if (f["group"], f["run"]) == (group, run["run"])], reviewers),
                tokens=_linked(own),
                seconds=_review_time([run]),
                findings=dict(sum((Counter(r["severities"]) for r in listed), Counter())),
                reports=[{"id": r["slot"], "relayed": r["relayed"], "verdict": r.get("verdict"),
                          "findings": r["severities"]} for r in listed],
                from_fixes=_stated(following),
                # The next run's start bounds the count, so with none it can't be made.
                # A reviewed branch has commits, so none on record means they
                # couldn't be read.
                commits_after="unavailable" if not commits or not run.get("completed")
                or (following and until is None) else
                sum(1 for c in commits if c["ts"] > run["completed"]
                    and (until is None or c["ts"] <= until)),
                ended=_ended(run, following, covering),
            ))
    return found


def _pass_entries(by_kind: dict[str, list[dict]], calls: list[dict]) -> list[dict]:
    """The plan and testing passes, which have no run folder. What was decided
    about their findings comes from the round files."""
    passes: dict[str, list[dict]] = defaultdict(list)
    for review_pass in by_kind["review-pass"]:
        passes[review_pass["type"]].append(review_pass)
    found: list[dict] = []
    for kind, ordered in sorted(passes.items()):
        group = f"{kind}-review.md"
        tables = [t for t in by_kind["finding-table"] if t["group"] == group]
        findings = [f for f in by_kind["finding"] if f["group"] == group]
        for number, (previous, this, following) in enumerate(
                zip([None, *ordered], ordered, [*ordered[1:], None]), start=1):
            own = [c for c in calls if this.get("writer")
                   and (c["session"], c.get("subagent")) == (this["session"], this["writer"])]
            found.append(_entry(
                kind, number,
                due=_pass_due(previous, this),
                reason=this.get("reason") or "unavailable", method=this.get("method"),
                reviewers=[{"id": this["writer"], "observed": sorted({c["model"] for c in own if c.get("model")})}]
                if this.get("writer") else [],
                tokens=_linked(own),
                seconds=unavailable("seconds", "review", "not-recorded"),
                # Only a plan scan section states its counts, so a testing pass,
                # or a plan pass with no section, has none to show.
                findings=this.get("severities") or "unavailable", reports=[],
                from_fixes=_stated(following),
                commits_after=None,
                dispositions=_round_dispositions(tables, findings, this, following),
                ended=(this.get("verdict") or "finished") if this["recorded"] else "unrecorded",
            ))
    return found


def _due(previous: dict | None, run: dict, sign_offs: list[dict]) -> str:
    if previous is None:
        return "first"
    # A run whose start wasn't UTC keeps no time, so no sign-off can be placed
    # between it and the one before.
    if previous["ts"] is None or run["ts"] is None:
        return "unavailable"
    if any(previous["ts"] <= s["ts"] <= run["ts"] for s in sign_offs):
        return "after a sign-off"
    return "new commits" if previous.get("completed") else "last run unfinished"


def _pass_due(previous: dict | None, this: dict) -> str:
    if previous is None:
        return "first"
    if not previous["recorded"]:
        return "last run unfinished"
    if not (this.get("inputs") and previous.get("inputs")):
        return "unavailable"
    return "changed input" if this["inputs"] != previous["inputs"] else "unchanged input"


def _ended(run: dict, following: dict | None, sign_offs: list[dict]) -> str:
    if run.get("completed"):
        return "completed"
    # With no start time, or a next run with none, no sign-off can be placed in
    # this run's span.
    placeable = run["ts"] is not None and (following is None or following["ts"] is not None)
    for sign_off in sign_offs if placeable else []:
        if sign_off["ts"] >= run["ts"] and (following is None or sign_off["ts"] <= following["ts"]):
            who = "the agent" if sign_off["event"] in _AGENT_SIGN_OFFS else "a person"
            return f"signed off by {who}"
    return "replaced by a later run" if following else "open at the cutoff"


def _stated(following: dict | None) -> int | str:
    """A run's from-fixes count is stated on the run after it."""
    count = following.get("from_fixes") if following else None
    return count if isinstance(count, int) else "unavailable"


def _linked(calls: list[dict]) -> dict:
    """An iteration's tokens, from the calls linked to it."""
    if not calls:
        return unavailable("tokens", "agent", "no-linked-calls")
    return value(sum(c["output"] for c in calls), "tokens", "agent", attribution="inferred")


def _authorizations(events: list[dict]) -> list[dict]:
    """Each authorization once, in order. wfctl logs one before it saves it, so a
    save that failed leaves an event whose number the next run repeats."""
    given = sorted((e for e in events if e["event"] == "review-authorize"),
                   key=lambda e: (e["ts"], e.get("authorization") or 0))
    last = {(e.get("issue"), e.get("authorization")): e for e in given if e.get("authorization")}
    return [e for e in given if not e.get("authorization")
            or last[e.get("issue"), e["authorization"]] is e]


def _outcome(events: list[dict], reports: list[dict], pr: dict) -> dict:
    return {
        "verify": [{"ts": e["ts"], "verify_kind": e.get("verify_kind"), "exit": e.get("exit"),
                    "sha": e.get("sha"), "seconds": e.get("seconds")}
                   for e in events if e["event"] == "verify"],
        "verdicts": [{"group": r["group"], "run": r["run"], "slot": r["slot"],
                      "verdict": r.get("verdict")} for r in reports],
        "sign_offs": [{"ts": e["ts"], "event": e["event"],
                       "by": "agent" if e["event"] in _AGENT_SIGN_OFFS else "person"}
                      for e in events if e["event"] in SIGN_OFFS],
        "authorizations": [{"ts": e["ts"], **{field: e.get(field) for field in
                                              ("delivery", "added", "reason", "approved")}}
                           for e in _authorizations(events)],
        "pr": {"value": pr["value"], "availability": pr["availability"]},
    }
