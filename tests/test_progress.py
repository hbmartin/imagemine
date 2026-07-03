"""Tests for ProgressReporter implementations."""

from types import SimpleNamespace

from rich.console import Console

import imagemine
from imagemine._progress import (
    NullProgressReporter,
    RichProgressReporter,
    _MinSecElapsedColumn,
)


def test_null_progress_reporter_yields_callable() -> None:
    reporter = NullProgressReporter()
    with reporter.step("moon", "cyan") as log:
        log("hello")  # should not raise


def test_null_progress_reporter_is_public() -> None:
    assert imagemine.NullProgressReporter is NullProgressReporter


def test_rich_progress_reporter_yields_callable() -> None:
    console = Console(quiet=True)
    reporter = RichProgressReporter(console)
    with reporter.step("moon", "cyan") as log:
        log("Generating...")  # should not raise


def test_min_sec_elapsed_column_does_not_show_hours() -> None:
    column = _MinSecElapsedColumn()
    task = SimpleNamespace(finished=False, elapsed=3661)

    assert str(column.render(task)) == "61:01"


def test_min_sec_elapsed_column_handles_missing_elapsed() -> None:
    column = _MinSecElapsedColumn()
    task = SimpleNamespace(finished=False, elapsed=None)

    assert str(column.render(task)) == "-:--"
