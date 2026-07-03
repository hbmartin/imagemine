"""Command-line interface for imagemine."""

from __future__ import annotations

import dataclasses
import json
import pathlib
import sys
import time
from typing import TYPE_CHECKING, NamedTuple

from rich.console import Console

from ._commands import dispatch_subcommand
from ._config import (
    _parse_args,
    _resolve_api_key,
    _resolve_option,
    _resolve_required_option,
)
from ._constants import DEFAULT_DB_PATH, DEFAULT_DESCRIPTION_MODEL, DEFAULT_IMAGE_MODEL
from ._db import init_db
from ._photos import MacOSPhotosBackend
from ._pipeline import PipelineConfig, PipelineResult, run_pipeline
from ._progress import NullProgressReporter, RichProgressReporter
from ._styles import _run_choose_style
from .errors import PipelineError


class _CompletedRun(NamedTuple):
    """A successful pipeline result with CLI-observed elapsed time."""

    result: PipelineResult
    elapsed_s: float


if TYPE_CHECKING:
    import argparse
    import sqlite3
    from collections.abc import Callable

    from ._photos import PhotosBackend


def _resolve_photos_backend(
    *,
    input_album: str | None,
    destination_album: str | None,
    err: Callable[[str], None],
) -> PhotosBackend | None:
    """Create the Photos backend only when album features are requested."""
    if input_album is None and destination_album is None:
        return None
    if sys.platform != "darwin":
        err("Photos album support requires macOS.")
        sys.exit(1)
    return MacOSPhotosBackend()


def _resolve_input_sources(
    conn: sqlite3.Connection,
    args: argparse.Namespace,
    err: Callable[[str], None],
) -> tuple[str | None, str | None]:
    """Resolve (input_album, input_dir); an explicit CLI flag wins."""
    if args.input_album is not None and args.input_dir is not None:
        err("--input-album and --input-dir are mutually exclusive.")
        sys.exit(1)
    input_album = _resolve_option(
        conn,
        args.input_album,
        "INPUT_ALBUM",
        env_key="INPUT_ALBUM",
    )
    input_dir = _resolve_option(
        conn,
        args.input_dir,
        "INPUT_DIR",
        env_key="INPUT_DIR",
    )
    if args.input_album is not None:
        input_dir = None
    elif args.input_dir is not None:
        input_album = None
    elif args.image_path is not None or args.from_run is not None:
        input_album = None
        input_dir = None
    elif input_album is not None and input_dir is not None:
        err("INPUT_ALBUM and INPUT_DIR are both configured; set only one.")
        sys.exit(1)
    return input_album, input_dir


def _build_config(
    conn: sqlite3.Connection,
    args: argparse.Namespace,
    output_dir: pathlib.Path,
    t_start: float,
    err: Callable[[str], None],
) -> PipelineConfig:
    """Resolve all options into an immutable pipeline configuration."""
    input_album, input_dir = _resolve_input_sources(conn, args, err)

    style = args.style
    selected_style_names: tuple[str, ...] = ()
    if args.choose_style and style is None:
        chosen_style = _run_choose_style(conn)
        style = chosen_style.style_prompt
        selected_style_names = chosen_style.style_names

    return PipelineConfig(
        output_dir=output_dir,
        image_path=args.image_path,
        input_album=input_album,
        input_dir=input_dir,
        destination_album=_resolve_option(
            conn,
            args.destination_album,
            "DESTINATION_ALBUM",
            env_key="DESTINATION_ALBUM",
        ),
        desc_temp=_resolve_required_option(
            conn,
            args.desc_temp,
            "DEFAULT_DESC_TEMP",
            default=1.0,
            cast=float,
        ),
        img_temp=_resolve_required_option(
            conn,
            args.img_temp,
            "DEFAULT_IMG_TEMP",
            default=1.0,
            cast=float,
        ),
        claude_model=_resolve_required_option(
            conn,
            None,
            "CLAUDE_MODEL",
            env_key="CLAUDE_MODEL",
            default=DEFAULT_DESCRIPTION_MODEL,
        ),
        gemini_model=_resolve_required_option(
            conn,
            None,
            "GEMINI_MODEL",
            env_key="GEMINI_MODEL",
            default=DEFAULT_IMAGE_MODEL,
        ),
        anthropic_api_key=_resolve_api_key(
            conn,
            "ANTHROPIC_API_KEY",
            "Enter Anthropic API key",
        ),
        gemini_api_key=_resolve_api_key(
            conn,
            "GEMINI_API_KEY",
            "Enter Gemini API key",
        ),
        story=args.story,
        style=style,
        selected_style_names=selected_style_names,
        fresh=args.fresh,
        session_svg=args.session_svg,
        debug=args.debug,
        desc_prompt_suffix=_resolve_option(
            conn,
            None,
            "DESCRIPTION_PROMPT_SUFFIX",
            env_key="DESCRIPTION_PROMPT_SUFFIX",
        ),
        gen_prompt_suffix=_resolve_option(
            conn,
            None,
            "GENERATION_PROMPT_SUFFIX",
            env_key="GENERATION_PROMPT_SUFFIX",
        ),
        aspect_ratio=_resolve_option(
            conn,
            args.aspect_ratio,
            "ASPECT_RATIO",
            env_key="ASPECT_RATIO",
        ),
        dry_run=args.dry_run,
        reuse_description=args.reuse_description,
        from_run=args.from_run,
        variations=args.variations,
        t_start=t_start,
    )


def _run_payload(
    conn: sqlite3.Connection,
    completed_run: _CompletedRun,
) -> dict[str, object]:
    """Build the JSON payload for one pipeline result."""
    result = completed_run.result
    run_data = conn.execute(
        "SELECT desc_gen_ms, img_gen_ms, generated_description, style"
        " FROM runs WHERE id = ?",
        (result.run_id,),
    ).fetchone()
    desc_ms, img_ms, description, run_style = run_data or (None, None, None, None)
    return {
        "output_path": result.output_path,
        "output_paths": list(result.output_paths),
        "run_id": result.run_id,
        "description": description,
        "style": run_style,
        "desc_gen_ms": desc_ms,
        "img_gen_ms": img_ms,
        "total_s": round(completed_run.elapsed_s, 2),
    }


def _emit_output(
    conn: sqlite3.Connection,
    args: argparse.Namespace,
    completed_runs: list[_CompletedRun],
) -> None:
    """Print machine-readable output for --json / --silent modes."""
    if args.json_output:
        payloads = [_run_payload(conn, run) for run in completed_runs]
        print(json.dumps(payloads[0] if len(payloads) == 1 else payloads))
    elif args.silent:
        for run in completed_runs:
            result = run.result
            for output_path in result.output_paths:
                print(output_path)


def main() -> None:
    """Run the imagemine pipeline: resize, describe, generate."""
    args = _parse_args()
    t_start = time.monotonic()
    quiet = args.silent or args.json_output
    console = Console(quiet=quiet, record=args.session_svg)

    def err(msg: str) -> None:
        console.print(f"[bold red]Error:[/] {msg}")
        if sys.exc_info()[0] is not None:
            console.print_exception(show_locals=False)

    output_dir = pathlib.Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    db_path = (
        pathlib.Path(args.config_path).expanduser()
        if args.config_path
        else DEFAULT_DB_PATH
    )
    conn = init_db(db_path)

    if dispatch_subcommand(args, conn, console, err):
        return

    if args.count < 1:
        err("--count must be at least 1.")
        sys.exit(1)
    if args.variations < 1:
        err("--variations must be at least 1.")
        sys.exit(1)

    config = _build_config(conn, args, output_dir, t_start, err)
    progress = NullProgressReporter() if quiet else RichProgressReporter(console)
    photos = _resolve_photos_backend(
        input_album=config.input_album,
        destination_album=config.destination_album,
        err=err,
    )

    completed_runs: list[_CompletedRun] = []
    for _ in range(args.count):
        run_start = time.monotonic()
        run_config = dataclasses.replace(config, t_start=run_start)
        try:
            result = run_pipeline(
                conn,
                console,
                run_config,
                progress=progress,
                photos=photos,
            )
        except PipelineError as e:
            err(str(e))
        else:
            completed_runs.append(
                _CompletedRun(result, time.monotonic() - run_start),
            )

    if not completed_runs:
        sys.exit(1)

    _emit_output(conn, args, completed_runs)
