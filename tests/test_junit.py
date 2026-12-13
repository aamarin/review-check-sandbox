"""The JUnit report parser `wfctl fault` reads each run's outcome from.

The report is the only evidence wfctl takes from a run, since an exit code
can't tell a caught fault from a broken import (research R2). These tests pin
what the parser reads and what it refuses to read.
"""
from __future__ import annotations

import os
import subprocess
import sys

from pathlib import Path

import pytest

from wfctl.evidence._junit import MAX_REPORT_BYTES, CaseResult, UnreadableReport, parse_report, parse_report_text

# The child's exit code when it can't cap its own memory.
UNCAPPED = 77

REPORT = """<?xml version="1.0"?>
<testsuites><testsuite name="s" tests="4" failures="1" errors="1" skipped="1">
<testcase classname="tests.test_io" name="test_passes"/>
<testcase classname="tests.test_io" name="test_fails"><failure message="no"/></testcase>
<testcase classname="tests.test_io" name="test_errors"><error message="setup"/></testcase>
<testcase classname="tests.test_io" name="test_skips"><skipped/></testcase>
</testsuite></testsuites>
"""


def test_each_testcase_is_read_as_passed_failed_errored_or_skipped() -> None:
    """The classification rules need all four, since an error is not a catch
    and a skip is not a pass (research R3)."""
    assert parse_report_text(REPORT) == [
        CaseResult("tests.test_io::test_passes", "passed"),
        CaseResult("tests.test_io::test_fails", "failed"),
        CaseResult("tests.test_io::test_errors", "errored"),
        CaseResult("tests.test_io::test_skips", "skipped"),
    ]


def test_a_report_with_a_bare_testsuite_root_is_read_too() -> None:
    """pytest writes `<testsuites>`, and older runners write one `<testsuite>`
    as the root. Both are JUnit, and a runner wfctl can't read records every
    fault inconclusive."""
    text = '<testsuite><testcase classname="c" name="n"/></testsuite>'
    assert parse_report_text(text) == [CaseResult("c::n", "passed")]


def test_a_test_id_falls_back_to_file_and_then_to_name_alone() -> None:
    """C40: the ID is what the report gives, never a path wfctl rebuilt from a
    class name, so a runner without `classname` still gets stable IDs."""
    text = (
        "<testsuite>"
        '<testcase file="spec/a.test.js" name="adds"/>'
        '<testcase name="bare"/>'
        "</testsuite>"
    )
    assert [c.id for c in parse_report_text(text)] == ["spec/a.test.js::adds", "bare"]


@pytest.mark.parametrize(
    "text",
    [
        REPORT[: len(REPORT) // 2],
        "<testsuites><testsuite name='s' tests='0'></testsuite></testsuites>",
        "",
        "not xml at all",
    ],
    ids=["truncated", "no-testcase", "empty", "not-xml"],
)
def test_a_report_wfctl_cant_use_raises_rather_than_reading_as_no_failures(text: str) -> None:
    """C23: a half-written or empty report has no failures in it, and reading
    it as a run with no failures would record a fault as survived."""
    with pytest.raises(UnreadableReport):
        parse_report_text(text)


def test_a_report_over_the_size_limit_is_unreadable(tmp_path: Path) -> None:
    """A run writes its report from code under test, so its size is bounded
    before wfctl reads it into memory."""
    path = tmp_path / "big.xml"
    with path.open("wb") as f:
        f.truncate(MAX_REPORT_BYTES + 1)
    with pytest.raises(UnreadableReport, match="larger than"):
        parse_report(path)


def test_an_entity_declaration_is_refused_rather_than_expanded() -> None:
    """The report comes from code the agent patched, so it can't be allowed to
    expand entities into a huge document or read a local file."""
    text = (
        '<?xml version="1.0"?><!DOCTYPE t [<!ENTITY x "xxxxxxxx">]>'
        '<testsuite><testcase classname="c" name="&x;"/></testsuite>'
    )
    with pytest.raises(UnreadableReport):
        parse_report_text(text)


def test_a_doctype_with_no_entity_is_refused_too() -> None:
    """A DOCTYPE can point at an external DTD without declaring an entity, so
    the refusal can't rest on `<!ENTITY` alone. A fault run on this branch
    showed it did: dropping the DOCTYPE check left every test passing."""
    text = (
        '<?xml version="1.0"?><!DOCTYPE testsuite SYSTEM "file:///etc/passwd">'
        '<testsuite><testcase classname="c" name="n"/></testsuite>'
    )
    with pytest.raises(UnreadableReport, match="DOCTYPE"):
        parse_report_text(text)


@pytest.mark.parametrize(
    "body",
    ["<system-out><![CDATA[<!DOCTYPE html><html></html>]]></system-out>",
     "<!-- <!DOCTYPE html> --><system-out>page</system-out>"],
    ids=["cdata", "comment"],
)
def test_a_doctype_in_captured_output_is_read_as_text(body: str) -> None:
    """A DOCTYPE can only come before the root element. go-junit-report and
    Surefire write captured output as CDATA, so a test that logged an HTML
    page made the baseline unreadable and every fault in the batch
    inconclusive."""
    text = f'<?xml version="1.0"?><testsuite><testcase classname="c" name="n">{body}</testcase></testsuite>'
    assert parse_report_text(text) == [CaseResult("c::n", "passed")]


def test_a_doctype_after_a_comment_in_the_prolog_is_still_refused() -> None:
    text = (
        '<?xml version="1.0"?>\n<!-- made by a runner -->\n'
        '<!DOCTYPE t [<!ENTITY x "xxxxxxxx">]><testsuite><testcase name="&x;"/></testsuite>'
    )
    with pytest.raises(UnreadableReport, match="DOCTYPE"):
        parse_report_text(text)


def test_a_long_prolog_with_no_doctype_is_checked_quickly(tmp_path: Path) -> None:
    """The prolog pattern repeated `\\s+` inside a repeated group, so a report
    starting with a run of whitespace backtracked exponentially and hung
    wfctl. A subprocess bounds the wait, since a hung regex can't be
    interrupted from inside."""
    code = (
        "from wfctl.evidence._junit import parse_report_text\n"
        "parse_report_text(' ' * 40 + '<!---->' * 40 + '<testsuite><testcase name=\"n\"/></testsuite>')\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=20)


def test_a_report_path_that_cant_be_read_is_unreadable(tmp_path: Path) -> None:
    """A runner that makes a directory at the report path raised an OSError,
    which the batch recorded as a git failure."""
    path = tmp_path / "report.xml"
    path.mkdir()
    with pytest.raises(UnreadableReport):
        parse_report(path)


def test_a_report_is_decoded_the_same_in_every_locale(tmp_path: Path) -> None:
    """Under a non-UTF-8 locale two different test names can decode to one ID,
    which lets a missing test read as passed. `EncodingWarning` is how Python
    reports a read that depends on the locale."""
    path = tmp_path / "report.xml"
    path.write_bytes('<testsuite><testcase name="é"/></testsuite>'.encode())
    code = (
        "from pathlib import Path\n"
        "from wfctl.evidence._junit import parse_report\n"
        f"assert parse_report(Path({str(path)!r}))[0].id == '\\xe9'\n"
    )
    subprocess.run(
        [sys.executable, "-X", "warn_default_encoding", "-W", "error::EncodingWarning", "-c", code],
        check=True, timeout=20,
    )


@pytest.mark.parametrize("make", ["fifo", "device"])
def test_a_report_that_isnt_a_regular_file_is_unreadable_without_reading_it(
    tmp_path: Path, make: str,
) -> None:
    """The security review of run 003 found that the size check passes a FIFO
    or a link to `/dev/zero`, since both report size 0. The test command has
    already stopped by then, so reading either one hangs wfctl or fills memory
    with nothing left to stop it.

    The child runs under a 1 GB address-space cap. Without it, the unfixed
    parser read `/dev/zero` until the machine ran out of memory, and the kernel
    killed the session running the suite. macOS refuses the cap, since a
    process there already maps more than 1 GB, so the `/dev/zero` case is
    skipped where it can't be capped. The FIFO case needs no cap, because the
    timeout already stops a read that hangs."""
    path = tmp_path / "report.xml"
    if make == "fifo":
        os.mkfifo(path)
    else:
        path.symlink_to("/dev/zero")
    code = (
        "import resource\n"
        "try:\n"
        "    resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))\n"
        "except (ValueError, OSError):\n"
        f"    if {make == 'device'}:\n"
        f"        raise SystemExit({UNCAPPED})\n"
        "from pathlib import Path\n"
        "from wfctl.evidence._junit import UnreadableReport, parse_report\n"
        "try:\n"
        f"    parse_report(Path({str(path)!r}))\n"
        "except UnreadableReport:\n"
        "    pass\n"
        "else:\n"
        "    raise SystemExit('read as a report')\n"
    )
    result = subprocess.run([sys.executable, "-c", code], timeout=20)
    if result.returncode == UNCAPPED:
        pytest.skip("this platform refuses a 1 GB address-space cap, and reading /dev/zero uncapped can exhaust memory")
    assert result.returncode == 0


def test_a_report_swapped_for_a_fifo_after_the_check_is_never_opened(tmp_path: Path) -> None:
    """The security review of run 004 found that the check and the read were
    two lookups of the path. A child that left the process group outlives the
    kill and can swap the report for a FIFO between them, and opening that
    FIFO hangs wfctl. The reader opens the file once and checks what it
    opened. The child swaps the file from inside the mode check."""
    path = tmp_path / "report.xml"
    path.write_text('<testsuite><testcase classname="c" name="t"/></testsuite>')
    code = (
        "import os, stat\n"
        "from pathlib import Path\n"
        "from wfctl.evidence import _junit\n"
        f"path = Path({str(path)!r})\n"
        "real = stat.S_ISREG\n"
        "def swap(mode):\n"
        "    path.unlink()\n"
        "    os.mkfifo(path)\n"
        "    return real(mode)\n"
        "_junit.stat.S_ISREG = swap\n"
        "assert [c.id for c in _junit.parse_report(path)] == ['c::t']\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=20)


def test_a_test_id_keeps_its_control_characters_so_two_names_never_merge() -> None:
    """CodeRabbit's second round found that escaping IDs in the parser made a
    name holding a newline and one holding a backslash and an `n` the same ID,
    so one test's pass could stand in for the other's failure. IDs are compared
    raw, and only the printed line escapes them."""
    text = (
        '<testsuite><testcase classname="c" name="a&#10;b"/>'
        '<testcase classname="c" name="a\\nb"/></testsuite>'
    )
    ids = [case.id for case in parse_report_text(text)]
    assert ids == ["c::a\nb", "c::a\\nb"]


def test_a_report_that_isnt_utf8_is_unreadable_rather_than_merging_names(tmp_path: Path) -> None:
    """Replacing undecodable bytes turned `café` and `cafè` in a Latin-1 report
    into one name, so the wrong test could stand as evidence of a catch."""
    path = tmp_path / "report.xml"
    path.write_bytes(
        '<testsuite><testcase name="café"/><testcase name="cafè"/></testsuite>'.encode("latin-1")
    )
    with pytest.raises(UnreadableReport, match="UTF-8"):
        parse_report(path)
