"""Image processing pipeline for imagemine."""

from __future__ import annotations

import pathlib
import re
import secrets
import shutil
import sqlite3
import time
from contextlib import suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text

from ._constants import DEFAULT_DESCRIPTION_MODEL, DEFAULT_IMAGE_MODEL, IMAGE_SUFFIXES
from ._db import (
    apply_character_mappings,
    get_run_source,
    get_used_album_photo_ids,
    get_used_input_paths,
    insert_run,
    lookup_description,
    mark_run_error,
    mark_run_success,
    update_run,
)
from ._describe import _get_description
from ._display import _print_summary
from ._generate import _run_generation
from ._image import resize_image
from ._styles import increment_style_count, least_used_style, random_style
from .errors import InputError, ResizeError

_IMAGE_MARKER_RE = re.compile(r"^\s*IMAGE:\s*", flags=re.IGNORECASE | re.MULTILINE)

if TYPE_CHECKING:
    from collections.abc import Callable

    from PIL import Image
    from rich.console import Console

    from ._photos import PhotosBackend
    from ._progress import ProgressReporter


@dataclass(frozen=True, kw_only=True)
class PipelineConfig:
    """All parameters for a single pipeline run."""

    output_dir: pathlib.Path
    image_path: str | None = None
    input_album: str | None = None
    input_dir: str | None = None
    destination_album: str | None = None
    desc_temp: float = 1.0
    img_temp: float = 1.0
    claude_model: str = DEFAULT_DESCRIPTION_MODEL
    gemini_model: str = DEFAULT_IMAGE_MODEL
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    story: str | None = None
    style: str | None = None
    selected_style_names: tuple[str, ...] = ()
    fresh: bool = False
    session_svg: bool = False
    debug: bool = False
    desc_prompt_suffix: str | None = None
    gen_prompt_suffix: str | None = None
    aspect_ratio: str | None = None
    dry_run: bool = False
    reuse_description: bool = False
    from_run: int | None = None
    variations: int = 1
    t_start: float = field(default_factory=time.monotonic)


class PipelineResult(NamedTuple):
    """Result of a pipeline run."""

    output_paths: tuple[str, ...]
    run_id: int

    @property
    def output_path(self) -> str | None:
        """The primary generated image path (None for dry runs)."""
        return self.output_paths[0] if self.output_paths else None


class ResolvedInput(NamedTuple):
    """The resolved input image and its provenance."""

    path: str
    photo_id: str | None
    export_dir: pathlib.Path | None
    people_names: list[str]
    reused_description: str | None
    reused_description_model: str | None


def _validate_input(image_path: str) -> str:
    """Validate image_path exists and is a file; return its resolved str path."""
    p = pathlib.Path(image_path)
    if not p.exists():
        msg = f"Input file not found: {image_path}"
        raise InputError(msg)
    if not p.is_file():
        msg = f"Not a file: {image_path}"
        raise InputError(msg)
    return str(p.resolve())


def _resolve_from_run(
    conn: sqlite3.Connection,
    run_id: int,
    image_path: str | None,
    log: Callable[[str], None],
) -> ResolvedInput:
    """Reuse the description (and input path) of a previous run."""
    source = get_run_source(conn, run_id)
    if source is None:
        msg = f"Run {run_id} not found in the database"
        raise InputError(msg)
    stored_path, description, description_model = source
    if not description:
        msg = f"Run {run_id} has no stored description"
        raise InputError(msg)
    path = image_path or stored_path
    if not path:
        msg = f"Run {run_id} has no stored input path; pass an image path explicitly"
        raise InputError(msg)
    log(f"Reusing description from run {run_id}")
    return ResolvedInput(
        _validate_input(path),
        None,
        None,
        [],
        description,
        description_model,
    )


def _pick_from_directory(conn: sqlite3.Connection, input_dir: str) -> str:
    """Pick a random image from a directory, preferring never-used files."""
    directory = pathlib.Path(input_dir).expanduser()
    if not directory.is_dir():
        msg = f"Not a directory: {input_dir}"
        raise InputError(msg)
    candidates = sorted(
        p
        for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
    )
    if not candidates:
        msg = f"No images found in directory: {input_dir}"
        raise InputError(msg)
    used = get_used_input_paths(conn)
    unused = [p for p in candidates if str(p.resolve()) not in used]
    return str(secrets.choice(unused or candidates).resolve())


def _resolve_album_input(
    conn: sqlite3.Connection,
    input_album: str,
    photos: PhotosBackend | None,
    log: Callable[[str], None],
) -> ResolvedInput:
    """Pick a random photo from a macOS Photos album, preferring unused ones."""
    if photos is None:
        msg = "No photos backend available for album support"
        raise InputError(msg)
    log(f"Picking random photo from album: {input_album}")
    exclude_ids = get_used_album_photo_ids(conn)
    try:
        path, photo_id, export_dir, people_names = photos.random_photo_from_album(
            input_album,
            exclude_ids=exclude_ids,
        )
    except Exception as e:
        msg = f"Failed to fetch photo from album {input_album!r}: {e}"
        raise InputError(msg) from e
    log(f"Selected: {path} (id: {photo_id})")
    if people_names:
        log(f"Characters: {', '.join(people_names)}")
    return ResolvedInput(path, photo_id, export_dir, people_names, None, None)


def _resolve_input(
    conn: sqlite3.Connection,
    config: PipelineConfig,
    *,
    photos: PhotosBackend | None,
    log: Callable[[str], None],
) -> ResolvedInput:
    """Resolve the input image from --from-run, a path, an album, or a directory."""
    if config.from_run is not None:
        return _resolve_from_run(conn, config.from_run, config.image_path, log)
    if config.image_path:
        return ResolvedInput(
            _validate_input(config.image_path),
            None,
            None,
            [],
            None,
            None,
        )
    if config.input_album:
        return _resolve_album_input(conn, config.input_album, photos, log)
    if config.input_dir:
        path = _pick_from_directory(conn, config.input_dir)
        log(f"Selected from directory: {path}")
        return ResolvedInput(path, None, None, [], None, None)
    msg = "Provide an image path or configure INPUT_ALBUM or INPUT_DIR"
    raise InputError(msg)


def _step_resize(
    conn: sqlite3.Connection,
    run_id: int,
    input_path: str,
    output_dir: pathlib.Path,
) -> tuple[Image.Image, pathlib.Path]:
    """Resize the input image and record the path in the database."""
    try:
        image, resized_path = resize_image(input_path, output_dir)
    except Exception as e:
        msg = f"Failed to open image: {e}"
        raise ResizeError(msg) from e
    update_run(conn, run_id, resized_file_path=str(resized_path))
    return image, resized_path


def _print_description(console: Console, description: str) -> None:
    console.print(
        Panel(
            Markdown(description),
            title=None,
            border_style="cyan",
            padding=(1, 2),
        ),
    )


def _step_describe(  # noqa: PLR0913
    conn: sqlite3.Connection,
    console: Console,
    run_id: int,
    image: Image.Image,
    config: PipelineConfig,
    *,
    input_path: str,
    people_names: list[str],
    reused_description: str | None,
    reused_description_model: str | None,
    progress: ProgressReporter,
) -> str:
    """Generate (or reuse) and display a description via Claude."""
    console.rule("[dim]Describe[/]", style="dim")

    description = reused_description
    description_model_name = reused_description_model
    if description is None and config.reuse_description:
        description = lookup_description(conn, input_path, config.claude_model)
        if description:
            console.print("  [dim]Reusing cached description from a previous run[/]")
            description_model_name = config.claude_model

    if description is not None:
        run_updates: dict[str, str] = {"generated_description": description}
        if description_model_name is not None:
            run_updates["description_model_name"] = description_model_name
        update_run(conn, run_id, **run_updates)
        _print_description(console, description)
        return description

    with progress.step("moon", "cyan") as log_describe:
        description = _get_description(
            conn,
            run_id,
            image,
            desc_temp=config.desc_temp,
            api_key=config.anthropic_api_key,
            model=config.claude_model,
            story=config.story,
            prompt_suffix=config.desc_prompt_suffix,
            people_names=people_names,
            debug=config.debug,
            log=log_describe,
        )

    _print_description(console, description)
    return description


def _step_style(
    conn: sqlite3.Connection,
    console: Console,
    run_id: int,
    description: str,
    config: PipelineConfig,
) -> str:
    """Apply a style to the description and return the updated prompt."""
    console.rule("[dim]Style[/]", style="dim")
    style = config.style

    if style and config.selected_style_names:
        content = Text()
        content.append(f"Style: {style}", style="bold magenta")
        console.print(Panel(content, title=None, border_style="magenta"))
        description = f"{description}\n\nStyle: {style}"
        update_run(conn, run_id, style=style)
        for style_name in config.selected_style_names:
            increment_style_count(conn, style_name)
    elif style:
        content = Text()
        content.append(f"✦ {style}", style="bold magenta")
        console.print(
            Panel(content, title="[bold]Style (custom)[/]", border_style="magenta"),
        )
        description = f"{description}\n\nStyle: {style}"
        update_run(conn, run_id, style=style)
    else:
        style_name, style_desc = (
            least_used_style(conn) if config.fresh else random_style(conn)
        )
        resolved = f"{style_name}: {style_desc}" if style_name else None

        if resolved and style_name:
            content = Text()
            content.append(f"✦ {style_name}", style="bold magenta")
            if style_desc:
                content.append(f"  —  {style_desc}", style="dim")
            console.print(
                Panel(content, title=None, border_style="magenta"),
            )
            description = f"{description}\n\nStyle: {resolved}"
            update_run(conn, run_id, style=resolved)
            increment_style_count(conn, style_name)

    if config.gen_prompt_suffix:
        description = f"{description}\n\n{config.gen_prompt_suffix}"

    return description


def _step_generate(  # noqa: PLR0913
    conn: sqlite3.Connection,
    console: Console,
    run_id: int,
    description: str,
    image: Image.Image,
    config: PipelineConfig,
    *,
    progress: ProgressReporter,
) -> tuple[str, ...]:
    """Generate the image(s) via Gemini and return the output paths."""
    console.rule("[dim]Generate[/]", style="dim")

    output_paths: list[str] = []
    for index in range(max(1, config.variations)):
        if config.variations > 1:
            console.print(f"  [dim]Variation {index + 1}/{config.variations}[/]")
        with progress.step("smiley", "yellow") as log_generate:
            output_path = _run_generation(
                conn,
                run_id,
                description,
                image,
                img_temp=config.img_temp,
                api_key=config.gemini_api_key,
                output_dir=config.output_dir,
                model=config.gemini_model,
                aspect_ratio=config.aspect_ratio or "4:3",
                debug=config.debug,
                log=log_generate,
            )
        console.print(f"  [dim]Output:[/] [green]{output_path}[/]")
        output_paths.append(output_path)
    return tuple(output_paths)


def _step_album_import(
    output_paths: tuple[str, ...],
    description: str,
    *,
    destination_album: str | None,
    photos: PhotosBackend | None,
    err: Callable[[str], None],
) -> str | None:
    """Optionally import the generated image(s) into a Photos album."""
    if not destination_album or photos is None:
        return None
    for output_path in output_paths:
        try:
            photos.add_to_photos_album(output_path, destination_album, description)
        except Exception as e:
            err(f"Failed to add to Photos album {destination_album!r}: {e}")
            return None
    return destination_album


def _finish_dry_run(
    conn: sqlite3.Connection,
    console: Console,
    run_id: int,
    description: str,
) -> PipelineResult:
    """Show the final prompt and stop before image generation."""
    console.rule("[dim]Dry run[/]", style="dim")
    console.print(
        Panel(
            Text(description),
            title="[bold yellow]Final prompt (no image generated)[/]",
            border_style="yellow",
        ),
    )
    mark_run_success(conn, run_id)
    return PipelineResult(output_paths=(), run_id=run_id)


def _run_steps(  # noqa: PLR0913
    conn: sqlite3.Connection,
    console: Console,
    run_id: int,
    resolved: ResolvedInput,
    config: PipelineConfig,
    *,
    resized_path_holder: list[pathlib.Path],
    progress: ProgressReporter,
    photos: PhotosBackend | None,
    err: Callable[[str], None],
) -> PipelineResult:
    """Run resize → describe → style → generate for an already-created run."""
    if resolved.photo_id:
        update_run(conn, run_id, input_album_photo_id=resolved.photo_id)

    image, resized_path = _step_resize(
        conn,
        run_id,
        resolved.path,
        config.output_dir,
    )
    resized_path_holder.append(resized_path)

    description = _step_describe(
        conn,
        console,
        run_id,
        image,
        config,
        input_path=resolved.path,
        people_names=resolved.people_names,
        reused_description=resolved.reused_description,
        reused_description_model=resolved.reused_description_model,
        progress=progress,
    )

    if resolved.people_names:
        description = (
            f"{description}\n\n"
            f"Characters in the photo: {', '.join(resolved.people_names)}"
        )

    description = _step_style(conn, console, run_id, description, config)

    if len(parts := _IMAGE_MARKER_RE.split(description, maxsplit=1)) > 1:
        description = parts[1].strip()

    if config.dry_run:
        return _finish_dry_run(conn, console, run_id, description)

    output_paths = _step_generate(
        conn,
        console,
        run_id,
        description,
        image,
        config,
        progress=progress,
    )

    added_to_album = _step_album_import(
        output_paths,
        description,
        destination_album=config.destination_album,
        photos=photos,
        err=err,
    )

    mark_run_success(conn, run_id)

    total_s = time.monotonic() - config.t_start
    _print_summary(
        console,
        conn,
        run_id=run_id,
        total_s=total_s,
        input_path=resolved.path,
        input_album=config.input_album,
        output_path=output_paths[0],
        destination_album=added_to_album,
    )

    return PipelineResult(output_paths=output_paths, run_id=run_id)


def run_pipeline(
    conn: sqlite3.Connection,
    console: Console,
    config: PipelineConfig,
    *,
    progress: ProgressReporter,
    photos: PhotosBackend | None = None,
) -> PipelineResult:
    """Run the full resize → describe → style → generate pipeline.

    Raises PipelineError subclasses on failure; the run's status and error
    are recorded in the database.
    """
    console.rule("[bold magenta]imagemine[/]")

    def log(msg: str) -> None:
        console.print(f"  [dim]{msg}[/]")

    def err(msg: str) -> None:
        console.print(f"  [bold red]Error:[/] {msg}")

    resolved: ResolvedInput | None = None
    resized_path_holder: list[pathlib.Path] = []
    try:
        resolved = _resolve_input(conn, config, photos=photos, log=log)
        if resolved.people_names:
            mapped = apply_character_mappings(conn, resolved.people_names)
            if mapped != resolved.people_names:
                log(f"Characters (mapped): {', '.join(mapped)}")
                resolved = resolved._replace(people_names=mapped)

        run_id = insert_run(conn, resolved.path)
        try:
            result = _run_steps(
                conn,
                console,
                run_id,
                resolved,
                config,
                resized_path_holder=resized_path_holder,
                progress=progress,
                photos=photos,
                err=err,
            )
        except Exception as e:
            with suppress(sqlite3.Error, ValueError):
                mark_run_error(conn, run_id, str(e))
            raise

        if config.session_svg:
            svg_path = config.output_dir / f"imagemine_{run_id}.svg"
            console.save_svg(str(svg_path), title="imagemine")
            console.print(f"  [dim]Session saved:[/] [cyan]{svg_path}[/]")

        return result
    finally:
        for resized_path in resized_path_holder:
            resized_path.unlink(missing_ok=True)
        if resolved is not None and resolved.export_dir is not None:
            shutil.rmtree(resolved.export_dir, ignore_errors=True)
