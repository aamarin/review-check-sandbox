"""The cap message's fixed lines, in a module with no imports, so every test
module that checks them can load it.
"""
from __future__ import annotations

# The first line of the cap message that asks the user what to do, which an
# attended run sees.
ASK = (
    "  Before you mention this stop to the user, even beside another question, read each "
    "commit listed below (using `git show`). Then write your reply in this order, in plain "
    "words:"
)
WHERE = (
    "  Put commit ids and commands at the end. A file for `wfctl ask` holds only the "
    "question, so everything above goes in your reply."
)
CHOOSE = (
    "  Then ask which they want, and run it only once they say to. The first two mark no "
    "commit reviewed, so a round still has to review them. A sign-off lets them merge "
    "unreviewed:"
)
COMMITS_ITEM = (
    "What those commits change, and what could go wrong if they're accepted without a "
    "review, including any problem you saw while reading."
)


def instructions(commits_item: str = COMMITS_ITEM, *, costed: bool, first: str = ASK) -> list[str]:
    """The lines that tell the agent what its reply holds, in order."""
    items = [
        "Why the run stopped, what's unreviewed, the decision you need, and your "
        "recommendation with its reason.",
        commits_item,
        "Each open finding wfctl lists here, in plain words, even one that seems minor, and any "
        "other unresolved security, testing, or material concern.",
        *(["The cost of another round, as wfctl gives it here."] if costed else []),
        "Each choice and what follows from it.",
    ]
    return [first, *(f"    {n}. {item}" for n, item in enumerate(items, 1)), WHERE]


def without_facts(lines: list[str]) -> list[str]:
    """`lines` without the findings and cost block, which
    `test_review_cap_facts.py` covers and which names temporary folders."""
    start = next(i for i, line in enumerate(lines) if line.startswith("  Open findings since"))
    end = next(
        i for i, line in enumerate(lines) if i > start and line.startswith("  Then ask")
    )
    return lines[:start] + lines[end:]
