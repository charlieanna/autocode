"""Give each pytest subtest its own JUnit case instead of merging siblings."""

from collections import Counter
from collections.abc import Iterator
from typing import Any

import pytest

_occurrences: Counter[str] = Counter()


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_logreport(report: Any) -> Iterator[None]:
    if type(report) is not getattr(pytest, "SubtestReport", None):
        yield
        return

    original = report.nodeid
    label = f"{original}[subtest {report.context.msg!r} {report.context.kwargs!r}]"
    _occurrences[label] += 1
    report.nodeid = f"{label}[{_occurrences[label]}]"
    try:
        yield
    finally:
        report.nodeid = original
