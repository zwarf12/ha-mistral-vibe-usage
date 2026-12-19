"""Meta-tests for credential-safe pytest assertion failures."""

from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from conftest import ADMIN_KEY, PRIMARY_KEY

_INTENDED_FAILURE_NAMES = frozenset(
    {
        "test_primary_canary_check_fails_safely",
        "test_admin_canary_check_fails_safely",
    }
)
_PARAMETRIZED_FAILURE_NAME = "test_parametrized_canary_check_fails_safely[opaque]"
# Match CI's automatic traceback; short tracebacks can omit parameter headers.
_CI_TRACEBACK_ARGS = ("--show-capture=no", "--tb=auto", "-q")


def _run_nested_pytest(
    test_file: Path, tmp_path: Path
) -> tuple[subprocess.CompletedProcess[str], str, Path]:
    """Run a nested file with CI capture/traceback settings and JUnit output."""
    junit_file = tmp_path / "nested-junit.xml"
    env = os.environ.copy()
    env["MVU_NESTED_PRIMARY_CANARY"] = PRIMARY_KEY
    env["MVU_NESTED_ADMIN_CANARY"] = ADMIN_KEY
    env.pop("PYTEST_ADDOPTS", None)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            *_CI_TRACEBACK_ARGS,
            "--junitxml",
            str(junit_file),
            str(test_file),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    report_text = completed.stdout + completed.stderr
    if junit_file.exists():
        report_text += junit_file.read_text(encoding="utf-8")
    return completed, report_text, junit_file


def _junit_failures_match(junit_file: Path, expected_names: frozenset[str]) -> bool:
    """Return whether JUnit contains exactly the expected failed test cases."""
    try:
        root = ET.parse(junit_file).getroot()
    except (OSError, ET.ParseError):
        return False
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    cases = [case for suite in suites for case in suite.findall("testcase")]
    failed_names = [
        case.get("name") for case in cases if case.find("failure") is not None
    ]
    return (
        len(suites) == 1
        and suites[0].get("tests") == str(len(expected_names))
        and suites[0].get("failures") == str(len(expected_names))
        and suites[0].get("errors") == "0"
        and suites[0].get("skipped") == "0"
        and len(cases) == len(expected_names)
        and len(failed_names) == len(expected_names)
        and set(failed_names) == expected_names
        and all(case.find("error") is None for case in cases)
        and all(case.find("skipped") is None for case in cases)
    )


def _assert_nested_result(
    completed: subprocess.CompletedProcess[str],
    junit_file: Path,
    expected_names: frozenset[str],
) -> None:
    """Reject collection errors, unexpected passes, and incomplete failures."""
    returncode_ok = completed.returncode == 1
    junit_ok = _junit_failures_match(junit_file, expected_names)
    assert returncode_ok
    assert junit_ok


def test_intentional_assertion_failure_does_not_print_canaries(
    tmp_path: Path,
) -> None:
    """Prove assertion rewriting reports only the precomputed boolean."""
    test_file = tmp_path / "test_intentional_failure.py"
    test_file.write_text(
        '''"""Intentional failures; canary values come only from the environment."""

import os


def test_primary_canary_check_fails_safely():
    canary = os.environ["MVU_NESTED_PRIMARY_CANARY"]
    result = {"api_key": canary}
    ok = canary not in repr(result)
    assert ok


def test_admin_canary_check_fails_safely():
    canary = os.environ["MVU_NESTED_ADMIN_CANARY"]
    result = {"api_key": canary}
    ok = canary not in repr(result)
    assert ok
''',
        encoding="utf-8",
    )

    completed, report_text, junit_file = _run_nested_pytest(test_file, tmp_path)
    primary_absent_ok = PRIMARY_KEY not in report_text
    admin_absent_ok = ADMIN_KEY not in report_text

    assert primary_absent_ok
    assert admin_absent_ok
    _assert_nested_result(completed, junit_file, _INTENDED_FAILURE_NAMES)


def test_parametrized_canary_failure_does_not_print_canaries(
    tmp_path: Path,
) -> None:
    """Exercise the safe opaque-scenario form of a parametrized canary failure.

    Canary material is constructed in the nested body; passing it as a pytest
    parameter instead must make this meta-test fail.
    """
    test_file = tmp_path / "test_parametrized_canary.py"
    test_file.write_text(
        '''"""The scenario is opaque; canary material is constructed inside."""

import os
import pytest


@pytest.mark.parametrize("scenario", ["primary"], ids=["opaque"])
def test_parametrized_canary_check_fails_safely(scenario):
    canary = os.environ["MVU_NESTED_PRIMARY_CANARY"]
    submitted_key = canary if scenario == "primary" else ""
    result = {"api_key": submitted_key}
    parametrized_ok = result.get("errors") == {"base": "invalid_auth"}
    assert parametrized_ok
''',
        encoding="utf-8",
    )

    completed, report_text, junit_file = _run_nested_pytest(test_file, tmp_path)
    primary_absent_ok = PRIMARY_KEY not in report_text
    admin_absent_ok = ADMIN_KEY not in report_text

    assert primary_absent_ok
    assert admin_absent_ok
    _assert_nested_result(
        completed, junit_file, frozenset({_PARAMETRIZED_FAILURE_NAME})
    )


def test_collection_error_mutation_is_rejected(tmp_path: Path) -> None:
    """A syntax/collection error must not satisfy the intentional-failure check."""
    test_file = tmp_path / "test_collection_error.py"
    test_file.write_text(
        '''"""Intentional collection-error mutation."""


def test_broken_collection(:
    pass
''',
        encoding="utf-8",
    )

    completed, _, junit_file = _run_nested_pytest(test_file, tmp_path)
    collection_error_ok = completed.returncode == 2
    assert collection_error_ok
    with pytest.raises(AssertionError):
        _assert_nested_result(completed, junit_file, _INTENDED_FAILURE_NAMES)
