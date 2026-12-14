"""One record per review finding (#1159).

wfctl numbers each counted report's findings by its severity lines, and
measurement counts them by the same lines, so the parser lives here and
`_measure/_sources.py` imports it (`1159-finding-identity-from-report-position`).
"""
from __future__ import annotations

import re

# The words the review rubrics use: BLOCKER, MAJOR and MINOR for the plan and
# testing reviews, BLOCKER, WARNING and NIT for code, each written bare in
# capitals, and CRITICAL to LOW after `Severity:` for security. Any other word
# after `Severity` is text someone typed, such as a table's own header, and
# a bare word in any other case is prose, such as "Warning: ...".
_BARE = r"(BLOCKER|MAJOR|MINOR|WARNING|NIT)\b"
_NAMED = r"(?i:(BLOCKER|MAJOR|MINOR|WARNING|NIT|CRITICAL|HIGH|MEDIUM|LOW))\b"
_SEVERITY_LINE = re.compile(
    rf"^[\s*_`#>|\-\[(.\d)]*(?:(?i:Severity)[\s*_`]*[:|][\s*_`]*{_NAMED}|{_BARE})")


def finding_lines(text: str) -> list[tuple[int, str]]:
    """Each finding in a report, as its line number from 1 and its severity in
    lower case. A finding's number is its place in this list, so a line inside a
    fence is numbered too, as measure has always counted it."""
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        match = _SEVERITY_LINE.match(line)
        if match:
            found.append((number, (match.group(1) or match.group(2)).lower()))
    return found
