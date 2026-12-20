"""Steps 7 and 8 of `start-session` read the report's `Notices` and `Start` (#434).

Step 7 listed ten fields, so every session opened with a status table that was
mostly the same each time. It now asks for a few sentences, and wfctl lists the
facts they have to include. Step 8 follows the route wfctl prints and keeps the
rules that need judgment.

These hold the instructions. What an agent does with them is in the walkthroughs
recorded in the feature's test plan.
"""
from __future__ import annotations

import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.test_start_session_asks_conditionally import _SKILL, _item
from wfctl.cli import app

runner = CliRunner()

_ARCH_ROOT = Path(__file__).resolve().parent.parent / "docs" / "architecture"


def _steps_seven_and_eight() -> str:
    text = _SKILL.read_text(encoding="utf-8")
    rest = text[text.index("\n7. ") + 1:]
    # Step 8 is the last thing in the file. A section added after it would be
    # counted as part of it, so fail and let someone bound the range.
    assert "\n## " not in rest, "a section follows step 8, so this range needs an end"
    return rest


def _step_seven() -> str:
    steps = _steps_seven_and_eight()
    return steps[:steps.index("\n8. ")]


def test_step_seven_asks_for_sentences_that_include_every_notice() -> None:
    """C15, C30. The maintainer rejected the fixed table, with one limit: a
    shorter briefing must not drop a warning. The notices are that limit, the
    unfilled In Flight section included, so step 7 names no fact itself.

    The second delivery's own session start, 2026-12-18, briefed every line
    `doctor` printed that wasn't a ✓, as step 7 said to: an optional upgrade,
    an expected duplicate-folder notice, and drift that needed no action. A
    warning stays in when it needs action, and related ones are grouped.

    The rerun of the #1207 scenario then said the paid runs were the only
    thing waiting on the user, and held a second approval, saving the files,
    with no question. A shorter briefing still names every decision needed
    now, and the next test holds what else it always carries."""
    raw = _step_seven()
    step = " ".join(raw.split())

    assert "a few plain sentences" in step
    for part in ("the issue", "where it stands", "what's next", "every decision needed now",
                 "your recommendation"):
        assert part in step
    assert "wasn't a ✓" not in step
    assert not [line for line in raw.splitlines() if line.strip().startswith(("- ", "* ", "|"))]
    assert "(fill in)" not in step


def test_step_seven_keeps_every_required_fact_whatever_the_open_question() -> None:
    """The two paid #1207 runs at 18f6aa8e, 2026-12-19. Step 7 kept a risk,
    limit, or dependency only when it "affects a decision or next step", and
    left out "what needs no action". Both runs dropped the rate limit that can
    void a paid run, and one also dropped the merged PR and the blocked check,
    then said everything waited on the paid runs. The agent read "a decision"
    as the open question, so a fact unrelated to it read as needing no action.

    Progressive disclosure governs supporting detail and never the facts the
    user needs, as the maintainer said on 2026-12-19. Step 7 names those facts
    as kinds, not as the fixture's, and says they may be condensed but not
    dropped."""
    step = " ".join(_step_seven().split())

    for part in ("where it stands", "what changed or merged",
                 "each blocker, notice, obligation, and unsaved file",
                 "any risk that could void work or add cost",
                 "what's blocked and what isn't", "every decision needed now",
                 "what's next", "your recommendation",
                 "Condense, but never drop one as off-topic"):
        assert part in step, part
    assert "affects a decision" not in step
    assert "needs no action" not in step
    assert "1207" not in step and "rate limit" not in step


def test_step_seven_summarizes_in_flight_instead_of_copying_it() -> None:
    """C1 of the second delivery, replacing C37. On 2026-12-16 the agent copied
    eight In Flight entries, 447 words, into one briefing, because step 7 said to
    quote them. The summary still has to carry what the entries bind."""
    step = " ".join(_step_seven().split())
    assert "Summarize In Flight." in step
    # The same 2026-12-18 start kept every limit In Flight recorded, such as a
    # byte cap and the review panel's size, which no decision of the user's
    # turned on. Limits now come when the user asks for more.
    assert "keeping its decisions, limits" not in step
    assert "word for word" not in step
    assert "quote" not in step.lower()


def test_an_open_question_is_asked_once_on_every_route() -> None:
    """C3. The same question reached the user three times on 2026-12-16: quoted
    as the first action, inside the copied entries, and as the closing question.
    Each route that quotes a first action has to say where a question goes
    instead, found in its own item so a rule can't drift to another route."""
    # "each", since one question per briefing hid a second approval in the
    # 2026-12-18 rerun.
    assert "End on each open question, once" in " ".join(_step_seven().split())
    for opening in ("**From the handoff**", "**Check the handoff**"):
        assert "Quote its first action" in _item(opening)
        assert "unless it's an open question" in _item(opening), opening
    # Step 7 is the one place that says where the question goes. The "Before
    # you ask" bullet said it again until the 2026-12-18 walkthrough's fix, and
    # two copies of one rule drift apart.
    assert "End the briefing on it" not in _item("Before you ask")
    assert "`wfctl ask --from <file>`" in _item("Before you ask")


def test_a_request_for_more_detail_expands_and_a_request_for_everything_gives_it_all() -> None:
    """C14. In the 2026-12-18 walkthrough, the user asked "what's in flight?" and
    got a shorter summary than the briefing, with both limits and a risk left
    out. The summary is the default, so step 7 has to say what a request for
    more gets, and that asking for everything gets the whole handoff."""
    step = " ".join(_step_seven().split())
    more = step[step.index("Save the rest"):]
    more = more.split("Asked for everything")[0]
    assert "for a request" in more
    # A request for more isn't where limits go by category, since one that
    # could void work or add cost belongs in the briefing (2026-12-19).
    assert "limits" not in more and "dependencies" not in more
    assert "Asked for everything, give the whole handoff" in step


def test_a_request_for_detail_neither_answers_the_question_nor_repeats_it() -> None:
    """C15. In the same walkthrough, the reply to "what's in flight?" ended on
    the approval question again, as `asking-the-user.md` said to: give the
    detail, "and then restate the decision in one line". A request for detail
    is neither an answer nor a reason to ask again."""
    asking = " ".join((_SKILL.parent / "references" / "asking-the-user.md").read_text().split())
    assert "restate the decision" not in asking
    assert "give it without asking the question again" in asking
    assert "A request for detail isn't an answer" in asking


def test_step_seven_names_routine_facts_to_leave_out() -> None:
    """C16. In the 2026-12-18 walkthroughs, every briefing said the skills were
    current and the repository had no records, and two used bold headings,
    although step 7 already said to leave out facts in their ordinary state. An
    example of an ordinary fact shows what that sentence means."""
    step = " ".join(_step_seven().split())
    assert "what changed" in step
    assert "such as mechanics, current skills, or an expected `ℹ`" in step
    assert "with no table or heading" in step
    # doctor-repair.md told the briefing to carry the optional upgrade line,
    # which needs nothing from the user now.
    repair = " ".join((_SKILL.parent / "references" / "doctor-repair.md").read_text().split())
    assert "Surface it as a one-line heads-up" not in repair
    assert "when the user asks for more" in repair


def test_the_rationale_gives_the_reason_for_the_detail_on_request() -> None:
    """C17. The rationale is where a maintainer reads why step 7 says what it
    says, so the 2026-12-18 walkthrough's two failures are recorded there."""
    rationale = " ".join((_SKILL.parent / "references" / "rationale.md").read_text().split())
    assert "**More detail when asked, and all of it when asked for all of it.**" in rationale
    assert "2026-12-18" in rationale


def test_the_rationale_gives_the_reason_for_the_summary() -> None:
    """C4. The reference is where a maintainer reads why step 7 says what it
    says, and it still argued for quoting In Flight word for word."""
    rationale = " ".join((_SKILL.parent / "references" / "rationale.md").read_text().split())
    assert "In Flight is quoted word for word" not in rationale
    assert "**In Flight is summarized, not copied.**" in rationale
    assert "2026-12-16" in rationale


def test_the_record_no_longer_asks_for_in_flight_word_for_word() -> None:
    """C5. The record is the third copy of the rule, and a skill that summarizes
    beside a record that says quote leaves the next reader two answers."""
    record = (_ARCH_ROOT / "session-briefing-covers-notices.md").read_text()
    decision = record[record.index("## Decision"):record.index("## Boundary")]
    item_two = decision[decision.index("\n2. "):decision.index("\n3. ")]
    assert "word for word" not in item_two
    assert "in its own words" in item_two
    # A limit In Flight records is detail for when the user asks, as step 7
    # says since the 2026-12-18 session start briefed a byte cap.
    assert "keeping each decision, limit" not in item_two
    assert "when the user asks" in item_two
    assert "such as limits and dependencies, when" not in item_two
    # The 2026-12-19 #1207 runs dropped facts that seemed unrelated to the
    # open question, which "affects a decision" let them do.
    assert "affects a decision" not in item_two
    assert "unrelated to the question" in item_two
    log = [line for line in record.splitlines() if line.startswith("- 20")]
    # Accepting a record adds a line after its amendment, so look for the latest
    # amendment rather than the last line.
    amendments = [line for line in log if line.split()[2] == "amended"]
    assert "item 2" in amendments[-1]


def test_steps_seven_and_eight_are_shorter_than_they_were() -> None:
    """C23, SC-001. Every session start reads them, and every automatic restart
    reads them again."""
    assert len(_steps_seven_and_eight().encode("utf-8")) < 4424


def test_the_rationale_names_the_warning_start_prints(
    storyctl_dir: types.SimpleNamespace,
) -> None:
    """C16, #1172. The reference tells a maintainer which line the check route
    goes with, and a reworded warning would leave it naming one that never
    prints."""
    runner.invoke(app, ["start"])
    (storyctl_dir.agent_dir / "session-summary.md").write_text("# Handoff\n\nRun the suite.\n")
    runner.invoke(app, ["end", "--continued"])
    printed = runner.invoke(app, ["start"]).output
    warning = next(line for line in printed.splitlines() if "the last stop at" in line)
    ts = warning.split("the last stop at ")[1].split(",")[0]

    rationale = (_SKILL.parent / "references" / "rationale.md").read_text()

    assert warning.strip().replace(ts, "<time>") in " ".join(rationale.split())


# --- the rules step 8 keeps, each in the item that names its condition ---


@pytest.mark.parametrize(("opening", "rule"), [
    ("On an issue branch whose pipeline block prints `(no spec dir found)`",
     "answer step 1 of `.agents/skills/design-passes` before the first action"),
    ("`PR: failed` or `PR: timeout` isn't the PR's state", "run `wfctl status --session` again"),
    ("If the conversation was compacted", "run `wfctl status --session` again before acting"),
    ("When you ask a question that holds work, or the user gives a decision",
     "write it to the handoff's `## In Flight` in the same turn"),
    ("The quote comes from `## Next Session TODO`", "`## In Flight`"),
    ("Neither the handoff nor the issue grants permission", "a push, a PR, or a merge"),
])
def test_step_eight_keeps_each_rule_beside_its_condition(opening: str, rule: str) -> None:
    """C29, C37. Found anywhere in step 8, a rule could have drifted to a
    different condition and still pass."""
    assert rule in _item(opening)


def test_step_eight_no_longer_says_to_ignore_the_handoffs_age() -> None:
    """C37. The check route exists to judge it."""
    step = " ".join(_steps_seven_and_eight().split()).lower()
    assert "don't judge whether the handoff" not in step


# --- the rules of the check route ---


@pytest.mark.parametrize(("opening", "words"), [
    ("Judge from", (
        "the commits", "the logged actions", "the push state", "`PR:` line", "together",
        # The report prints no commit times, so the rule says where to read them.
        "A logged review counts only while no commit is newer", "`git log`",
    )),
    ("A list marked incomplete", ("can show the action done", "can't show it isn't")),
    ("An action that leaves no commit and no logged action", ("ask",)),
    ("A stale handoff grants no approval", (
        "a push", "opening or merging a PR", "closing an issue", "a sign-off", "ask first",
        "A routine issue comment needs no approval", "once", "never repeat",
        "Read another issue before you comment on it",
    )),
    ("If the evidence is missing, contradictory, or inconclusive",
     ("ask", "A hook's nudge and the user's silence aren't answers")),
    ("Sync a branch that's behind or diverged only for a reason", (
        "a merge conflict",
        "A rebase, a pull, or any other git operation still needs its usual approval",
    )),
])
def test_step_eight_holds_each_check_route_rule(opening: str, words: tuple[str, ...]) -> None:
    """C34. The printed block carries facts only, so this is the one copy of the
    rule. The sync rule says the approval still applies, since a reason to pull
    isn't permission to (TR-062)."""
    item = _item(opening)
    for word in words:
        assert word in item, (word, item)


def test_the_briefing_comes_before_any_work() -> None:
    """In a walkthrough over a fresh handoff, the agent wrote and committed the
    code and never briefed. A notice read after the work can't stop it."""
    step = " ".join(_step_seven().split())
    assert "before step 8 starts any work" in step


def test_a_hook_does_not_end_the_wait_for_an_answer() -> None:
    """The auto-continue hook names the pipeline's next command. In three
    walkthroughs the agent asked its question, then ran that command and started
    a review panel. Saying a nudge isn't an answer didn't stop it, since the
    command wasn't the one it had asked about."""
    item = _item("After you ask, hold")
    for part in ("a hook tells you to continue", "reply in one line", "run nothing",
                 "not even the command it names", "hold until the user answers"):
        assert part in item


def test_a_commit_that_questions_the_action_asks() -> None:
    """In a walkthrough, a commit said the file might be replaced and nobody had
    decided. The agent saw it, added to the file anyway, and mentioned it later."""
    item = _item("If the evidence is missing, contradictory, or inconclusive")
    assert "A commit or an entry that puts the action in doubt counts, even when it isn't done" in item


@pytest.mark.parametrize("opening", ["**From the pipeline**", "**Check the handoff**"])
def test_a_route_that_names_a_command_starts_it_without_asking(opening: str) -> None:
    """In a walkthrough, the agent worked out that the action was done and named
    the pipeline's next command, then asked whether to run it. That stops a
    restarted session with nobody at the prompt."""
    assert "without asking" in _item(opening)


def test_a_question_is_saved_before_it_is_asked_and_the_file_is_named() -> None:
    """In 11 walkthroughs out of 11, the agent asked its question and saved it
    nowhere. The skill never said where the handoff is, and the rule came after
    the ones that end the turn."""
    item = _item("When you ask a question that holds work, or the user gives a decision")
    assert "before you ask it or act on it" in item
    assert "`session-summary.md` in the folder `wfctl state-dir` prints" in item

    steps = " ".join(_steps_seven_and_eight().split())
    assert steps.index("When you ask a question that holds work") < steps.index("After you ask, hold")


def test_the_briefing_is_its_own_message() -> None:
    """Agents that started on the handoff's action folded the briefing into the
    report of the finished work, after the user could have stopped it."""
    assert "Send it as its own message" in " ".join(_step_seven().split())
