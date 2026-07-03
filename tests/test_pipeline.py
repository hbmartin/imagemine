"""Tests for _pipeline helper functions and run_pipeline."""

import pathlib
from contextlib import contextmanager

import pytest
from rich.console import Console

import imagemine._pipeline as pipeline
from imagemine._db import insert_run, update_run
from imagemine._pipeline import (
    PipelineConfig,
    PipelineResult,
    ResolvedInput,
    _pick_from_directory,
    _resolve_input,
    _step_album_import,
    _validate_input,
    run_pipeline,
)
from imagemine.errors import GenerationError, InputError, ResizeError


class _FakeProgress:
    """Fake progress reporter for tests."""

    @staticmethod
    def step(_spinner, _color):
        @contextmanager
        def _noop():
            yield lambda _msg: None

        return _noop()


def _config(tmp_path, **overrides) -> PipelineConfig:
    output_dir = tmp_path / "out"
    output_dir.mkdir(exist_ok=True)
    values = {
        "output_dir": output_dir,
        "anthropic_api_key": "key",
        "gemini_api_key": "key",
        "claude_model": "claude-model",
        "gemini_model": "gemini-model",
    }
    values.update(overrides)
    return PipelineConfig(**values)


# ---------------------------------------------------------------------------
# _validate_input
# ---------------------------------------------------------------------------


def test_validate_input_returns_resolved_path(tmp_path: pathlib.Path) -> None:
    f = tmp_path / "photo.jpg"
    f.write_bytes(b"img")
    assert _validate_input(str(f)) == str(f.resolve())


def test_validate_input_raises_when_not_found() -> None:
    with pytest.raises(InputError, match="not found"):
        _validate_input("/nonexistent/photo.jpg")


def test_validate_input_raises_when_not_a_file(tmp_path: pathlib.Path) -> None:
    with pytest.raises(InputError, match="Not a file"):
        _validate_input(str(tmp_path))


# ---------------------------------------------------------------------------
# _resolve_input
# ---------------------------------------------------------------------------


def test_resolve_input_uses_image_path(conn, tmp_path) -> None:
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"fake")
    config = _config(tmp_path, image_path=str(img))

    resolved = _resolve_input(conn, config, photos=None, log=lambda _msg: None)

    assert resolved == ResolvedInput(str(img.resolve()), None, None, [], None, None)


def test_resolve_input_image_path_takes_priority_over_album(conn, tmp_path) -> None:
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"fake")
    album_calls = []

    class TrackingPhotos:
        def random_photo_from_album(self, album_name, exclude_ids=None):
            album_calls.append(album_name)
            return "/from/album.jpg", "photo-id-123", tmp_path / "export", []

        def add_to_photos_album(self, *_args):
            pass

    config = _config(tmp_path, image_path=str(img), input_album="MyAlbum")
    resolved = _resolve_input(
        conn,
        config,
        photos=TrackingPhotos(),
        log=lambda _msg: None,
    )

    assert resolved.path == str(img.resolve())
    assert album_calls == []


def test_resolve_input_album_without_backend_raises(conn, tmp_path) -> None:
    config = _config(tmp_path, input_album="MyAlbum")
    with pytest.raises(InputError, match="No photos backend"):
        _resolve_input(conn, config, photos=None, log=lambda _msg: None)


def test_resolve_input_no_sources_raises(conn, tmp_path) -> None:
    config = _config(tmp_path)
    with pytest.raises(InputError, match="Provide an image path"):
        _resolve_input(conn, config, photos=None, log=lambda _msg: None)


def test_resolve_input_album_returns_cleanup_dir_and_people(conn, tmp_path) -> None:
    export_dir = tmp_path / "album-export"
    export_dir.mkdir()

    class FakePhotos:
        def random_photo_from_album(self, _album_name, exclude_ids=None):
            return "/from/album.jpg", "photo-id-123", export_dir, ["Alice"]

        def add_to_photos_album(self, *_args):
            pass

    config = _config(tmp_path, input_album="MyAlbum")
    resolved = _resolve_input(
        conn,
        config,
        photos=FakePhotos(),
        log=lambda _msg: None,
    )

    assert resolved.path == "/from/album.jpg"
    assert resolved.photo_id == "photo-id-123"
    assert resolved.export_dir == export_dir
    assert resolved.people_names == ["Alice"]


def test_resolve_input_album_passes_used_photo_ids(conn, tmp_path) -> None:
    run_id = insert_run(conn, "/old.jpg")
    update_run(conn, run_id, input_album_photo_id="used-id")
    captured = []

    class FakePhotos:
        def random_photo_from_album(self, _album_name, exclude_ids=None):
            captured.append(exclude_ids)
            return "/from/album.jpg", "fresh-id", tmp_path / "export", []

        def add_to_photos_album(self, *_args):
            pass

    config = _config(tmp_path, input_album="MyAlbum")
    _resolve_input(conn, config, photos=FakePhotos(), log=lambda _msg: None)

    assert captured == [frozenset({"used-id"})]


def test_resolve_input_album_failure_raises_input_error(conn, tmp_path) -> None:
    class FailingPhotos:
        def random_photo_from_album(self, _album_name, exclude_ids=None):
            raise RuntimeError("album failed")

        def add_to_photos_album(self, *_args):
            pass

    config = _config(tmp_path, input_album="MyAlbum")
    with pytest.raises(
        InputError,
        match="Failed to fetch photo from album 'MyAlbum': album failed",
    ):
        _resolve_input(conn, config, photos=FailingPhotos(), log=lambda _msg: None)


# ---------------------------------------------------------------------------
# --from-run
# ---------------------------------------------------------------------------


def test_resolve_input_from_run_reuses_description(conn, tmp_path) -> None:
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"fake")
    run_id = insert_run(conn, str(img))
    update_run(conn, run_id, generated_description="stored story")

    config = _config(tmp_path, from_run=run_id)
    resolved = _resolve_input(conn, config, photos=None, log=lambda _msg: None)

    assert resolved.path == str(img.resolve())
    assert resolved.reused_description == "stored story"


def test_resolve_input_from_run_missing_run_raises(conn, tmp_path) -> None:
    config = _config(tmp_path, from_run=999)
    with pytest.raises(InputError, match="Run 999 not found"):
        _resolve_input(conn, config, photos=None, log=lambda _msg: None)


def test_resolve_input_from_run_without_description_raises(conn, tmp_path) -> None:
    run_id = insert_run(conn, "/photo.jpg")
    config = _config(tmp_path, from_run=run_id)
    with pytest.raises(InputError, match="has no stored description"):
        _resolve_input(conn, config, photos=None, log=lambda _msg: None)


def test_resolve_input_from_run_prefers_explicit_image(conn, tmp_path) -> None:
    other = tmp_path / "other.jpg"
    other.write_bytes(b"fake")
    run_id = insert_run(conn, "/gone/original.jpg")
    update_run(conn, run_id, generated_description="stored story")

    config = _config(tmp_path, from_run=run_id, image_path=str(other))
    resolved = _resolve_input(conn, config, photos=None, log=lambda _msg: None)

    assert resolved.path == str(other.resolve())
    assert resolved.reused_description == "stored story"


# ---------------------------------------------------------------------------
# --input-dir
# ---------------------------------------------------------------------------


def test_pick_from_directory_returns_an_image(conn, tmp_path) -> None:
    (tmp_path / "a.jpg").write_bytes(b"a")
    (tmp_path / "notes.txt").write_text("skip me")

    picked = _pick_from_directory(conn, str(tmp_path))

    assert picked == str((tmp_path / "a.jpg").resolve())


def test_pick_from_directory_prefers_unused_images(conn, tmp_path) -> None:
    used = tmp_path / "used.jpg"
    fresh = tmp_path / "fresh.jpg"
    used.write_bytes(b"a")
    fresh.write_bytes(b"b")
    insert_run(conn, str(used.resolve()))

    picked = _pick_from_directory(conn, str(tmp_path))

    assert picked == str(fresh.resolve())


def test_pick_from_directory_falls_back_when_all_used(conn, tmp_path) -> None:
    only = tmp_path / "only.jpg"
    only.write_bytes(b"a")
    insert_run(conn, str(only.resolve()))

    assert _pick_from_directory(conn, str(tmp_path)) == str(only.resolve())


def test_pick_from_directory_raises_for_missing_dir(conn, tmp_path) -> None:
    with pytest.raises(InputError, match="Not a directory"):
        _pick_from_directory(conn, str(tmp_path / "missing"))


def test_pick_from_directory_raises_when_empty(conn, tmp_path) -> None:
    with pytest.raises(InputError, match="No images found"):
        _pick_from_directory(conn, str(tmp_path))


def test_resolve_input_uses_input_dir(conn, tmp_path) -> None:
    (tmp_path / "a.jpg").write_bytes(b"a")
    config = _config(tmp_path, input_dir=str(tmp_path))

    resolved = _resolve_input(conn, config, photos=None, log=lambda _msg: None)

    assert resolved.path == str((tmp_path / "a.jpg").resolve())
    assert resolved.photo_id is None


# ---------------------------------------------------------------------------
# _step_album_import
# ---------------------------------------------------------------------------


def test_step_album_import_returns_none_without_album() -> None:
    result = _step_album_import(
        ("/out.png",),
        "desc",
        destination_album=None,
        photos=None,
        err=lambda _msg: None,
    )
    assert result is None


def test_step_album_import_imports_every_output() -> None:
    added = []

    class FakePhotos:
        def add_to_photos_album(self, path, album, desc):
            added.append((path, album, desc))

    result = _step_album_import(
        ("/one.png", "/two.png"),
        "desc",
        destination_album="MyAlbum",
        photos=FakePhotos(),
        err=lambda _msg: None,
    )
    assert result == "MyAlbum"
    assert added == [
        ("/one.png", "MyAlbum", "desc"),
        ("/two.png", "MyAlbum", "desc"),
    ]


def test_step_album_import_returns_none_on_error() -> None:
    class FakePhotos:
        def add_to_photos_album(self, path, album, desc):
            msg = "fail"
            raise RuntimeError(msg)

    errors: list[str] = []
    result = _step_album_import(
        ("/out.png",),
        "desc",
        destination_album="MyAlbum",
        photos=FakePhotos(),
        err=errors.append,
    )
    assert result is None
    assert "Failed to add" in errors[0]


# ---------------------------------------------------------------------------
# run_pipeline
# ---------------------------------------------------------------------------


def _prepare_run(monkeypatch, tmp_path, description="story\n\nIMAGE: a prompt"):
    """Patch out the API-calling steps; return (input_path, resized, output)."""
    input_path = tmp_path / "photo.jpg"
    input_path.write_bytes(b"input")
    output_dir = tmp_path / "out"
    output_dir.mkdir(exist_ok=True)
    resized_path = output_dir / "photo_resized.jpg"
    resized_path.write_bytes(b"resized")
    output_path = output_dir / "generated.png"
    output_path.write_bytes(b"generated")

    monkeypatch.setattr(
        pipeline,
        "resize_image",
        lambda *_args, **_kwargs: (object(), resized_path),
    )
    monkeypatch.setattr(
        pipeline,
        "_get_description",
        lambda *_args, **_kwargs: description,
    )
    monkeypatch.setattr(
        pipeline,
        "_run_generation",
        lambda *_args, **_kwargs: str(output_path),
    )
    return input_path, resized_path, output_path


def _run_status(conn, run_id):
    return conn.execute(
        "SELECT status, error FROM runs WHERE id = ?",
        (run_id,),
    ).fetchone()


def test_run_pipeline_success_records_status(conn, monkeypatch, tmp_path) -> None:
    input_path, resized_path, output_path = _prepare_run(monkeypatch, tmp_path)
    config = _config(tmp_path, image_path=str(input_path))

    result = run_pipeline(
        conn,
        Console(quiet=True),
        config,
        progress=_FakeProgress(),
    )

    assert result.output_paths == (str(output_path),)
    assert result.output_path == str(output_path)
    assert _run_status(conn, result.run_id) == ("success", None)
    assert not resized_path.exists()


def test_run_pipeline_records_error_status_on_failure(
    conn,
    monkeypatch,
    tmp_path,
) -> None:
    input_path, resized_path, _ = _prepare_run(monkeypatch, tmp_path)

    def failing_generation(*_args, **_kwargs):
        msg = "Image generation failed: boom"
        raise GenerationError(msg)

    monkeypatch.setattr(pipeline, "_run_generation", failing_generation)
    config = _config(tmp_path, image_path=str(input_path))

    with pytest.raises(GenerationError, match="boom"):
        run_pipeline(conn, Console(quiet=True), config, progress=_FakeProgress())

    status, error = conn.execute(
        "SELECT status, error FROM runs ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert status == "error"
    assert "boom" in error
    assert not resized_path.exists()


def test_run_pipeline_resize_failure_raises_resize_error(
    conn,
    monkeypatch,
    tmp_path,
) -> None:
    input_path = tmp_path / "photo.jpg"
    input_path.write_bytes(b"input")
    monkeypatch.setattr(
        pipeline,
        "resize_image",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("bad image")),
    )
    config = _config(tmp_path, image_path=str(input_path))

    with pytest.raises(ResizeError, match="Failed to open image: bad image"):
        run_pipeline(conn, Console(quiet=True), config, progress=_FakeProgress())


def test_run_pipeline_dry_run_skips_generation(conn, monkeypatch, tmp_path) -> None:
    input_path, _, _ = _prepare_run(monkeypatch, tmp_path)
    generation_calls = []
    monkeypatch.setattr(
        pipeline,
        "_run_generation",
        lambda *_args, **_kwargs: generation_calls.append(1),
    )
    config = _config(tmp_path, image_path=str(input_path), dry_run=True)

    result = run_pipeline(conn, Console(quiet=True), config, progress=_FakeProgress())

    assert result.output_paths == ()
    assert result.output_path is None
    assert generation_calls == []
    assert _run_status(conn, result.run_id) == ("success", None)


def test_run_pipeline_variations_generates_multiple_images(
    conn,
    monkeypatch,
    tmp_path,
) -> None:
    input_path, _, output_path = _prepare_run(monkeypatch, tmp_path)
    generation_calls = []

    def fake_generation(*_args, **_kwargs):
        generation_calls.append(1)
        return f"{output_path}.{len(generation_calls)}"

    monkeypatch.setattr(pipeline, "_run_generation", fake_generation)
    config = _config(tmp_path, image_path=str(input_path), variations=3)

    result = run_pipeline(conn, Console(quiet=True), config, progress=_FakeProgress())

    assert len(generation_calls) == 3
    assert len(result.output_paths) == 3
    assert result.output_path == f"{output_path}.1"


def test_run_pipeline_reuses_cached_description(conn, monkeypatch, tmp_path) -> None:
    input_path, _, _ = _prepare_run(monkeypatch, tmp_path)
    previous = insert_run(conn, str(input_path.resolve()))
    update_run(
        conn,
        previous,
        generated_description="cached story\n\nIMAGE: cached prompt",
        description_model_name="claude-model",
    )
    monkeypatch.setattr(
        pipeline,
        "_get_description",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Claude should not be called"),
        ),
    )
    generated_prompts = []

    def fake_generation(_conn, _run_id, description, *_args, **_kwargs):
        generated_prompts.append(description)
        return str(tmp_path / "out" / "generated.png")

    monkeypatch.setattr(pipeline, "random_style", lambda _conn: (None, None))
    monkeypatch.setattr(pipeline, "_run_generation", fake_generation)
    config = _config(
        tmp_path,
        image_path=str(input_path),
        reuse_description=True,
        style="Custom glow",
    )

    result = run_pipeline(conn, Console(quiet=True), config, progress=_FakeProgress())

    assert _run_status(conn, result.run_id) == ("success", None)
    assert generated_prompts == ["cached prompt\n\nStyle: Custom glow"]


def test_run_pipeline_from_run_skips_describe(conn, monkeypatch, tmp_path) -> None:
    input_path, _, output_path = _prepare_run(monkeypatch, tmp_path)
    previous = insert_run(conn, str(input_path.resolve()))
    update_run(
        conn,
        previous,
        generated_description="old story\n\nIMAGE: old prompt",
        description_model_name="claude-source-model",
    )
    monkeypatch.setattr(
        pipeline,
        "_get_description",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Claude should not be called"),
        ),
    )
    config = _config(tmp_path, from_run=previous, style="Custom glow")

    result = run_pipeline(conn, Console(quiet=True), config, progress=_FakeProgress())

    assert result.output_paths == (str(output_path),)
    stored = conn.execute(
        "SELECT generated_description, description_model_name FROM runs WHERE id = ?",
        (result.run_id,),
    ).fetchone()
    assert stored == ("old story\n\nIMAGE: old prompt", "claude-source-model")


def test_run_pipeline_from_run_leaves_unknown_source_model_unset(
    conn,
    monkeypatch,
    tmp_path,
) -> None:
    input_path, _, _ = _prepare_run(monkeypatch, tmp_path)
    previous = insert_run(conn, str(input_path.resolve()))
    update_run(conn, previous, generated_description="old story\n\nIMAGE: old prompt")
    monkeypatch.setattr(
        pipeline,
        "_get_description",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Claude should not be called"),
        ),
    )
    config = _config(tmp_path, from_run=previous)

    result = run_pipeline(conn, Console(quiet=True), config, progress=_FakeProgress())

    stored_model = conn.execute(
        "SELECT description_model_name FROM runs WHERE id = ?",
        (result.run_id,),
    ).fetchone()[0]
    assert stored_model is None


def test_run_pipeline_extracts_image_prompt_case_insensitively(
    conn,
    monkeypatch,
    tmp_path,
) -> None:
    input_path, _, _ = _prepare_run(
        monkeypatch,
        tmp_path,
        description="story text\n\nImage: mixed-case prompt",
    )
    generated_prompts = []

    def fake_generation(_conn, _run_id, description, *_args, **_kwargs):
        generated_prompts.append(description)
        return str(tmp_path / "out" / "generated.png")

    monkeypatch.setattr(pipeline, "random_style", lambda _conn: (None, None))
    monkeypatch.setattr(pipeline, "_run_generation", fake_generation)
    config = _config(tmp_path, image_path=str(input_path))

    run_pipeline(conn, Console(quiet=True), config, progress=_FakeProgress())

    assert generated_prompts == ["mixed-case prompt"]


def test_run_pipeline_extracts_only_explicit_image_marker_line(
    conn,
    monkeypatch,
    tmp_path,
) -> None:
    input_path, _, _ = _prepare_run(
        monkeypatch,
        tmp_path,
        description=(
            "story text mentions image: as ordinary prose\n"
            "and the word pilgrimage: as a normal word\n\n"
            "IMAGE: final prompt"
        ),
    )
    generated_prompts = []

    def fake_generation(_conn, _run_id, description, *_args, **_kwargs):
        generated_prompts.append(description)
        return str(tmp_path / "out" / "generated.png")

    monkeypatch.setattr(pipeline, "random_style", lambda _conn: (None, None))
    monkeypatch.setattr(pipeline, "_run_generation", fake_generation)
    config = _config(tmp_path, image_path=str(input_path))

    run_pipeline(conn, Console(quiet=True), config, progress=_FakeProgress())

    assert generated_prompts == ["final prompt"]


def test_run_pipeline_cleans_up_export_dir_on_insert_failure(
    conn,
    monkeypatch,
    tmp_path,
) -> None:
    export_dir = tmp_path / "album-export"
    export_dir.mkdir()
    exported_file = export_dir / "input.jpg"
    exported_file.write_bytes(b"input")

    monkeypatch.setattr(
        pipeline,
        "_resolve_input",
        lambda *_args, **_kwargs: ResolvedInput(
            str(exported_file),
            "photo-id-123",
            export_dir,
            [],
            None,
            None,
        ),
    )
    monkeypatch.setattr(
        pipeline,
        "insert_run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("db failed")),
    )
    config = _config(tmp_path, input_album="Album")

    with pytest.raises(RuntimeError, match="db failed"):
        run_pipeline(conn, Console(quiet=True), config, progress=_FakeProgress())

    assert not export_dir.exists()


def test_run_pipeline_cleans_up_export_dir_on_character_mapping_failure(
    conn,
    monkeypatch,
    tmp_path,
) -> None:
    export_dir = tmp_path / "album-export"
    export_dir.mkdir()
    exported_file = export_dir / "input.jpg"
    exported_file.write_bytes(b"input")

    monkeypatch.setattr(
        pipeline,
        "_resolve_input",
        lambda *_args, **_kwargs: ResolvedInput(
            str(exported_file),
            "photo-id-123",
            export_dir,
            ["Alice"],
            None,
            None,
        ),
    )
    monkeypatch.setattr(
        pipeline,
        "apply_character_mappings",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("mapping failed")),
    )
    config = _config(tmp_path, input_album="Album")

    with pytest.raises(ValueError, match="mapping failed"):
        run_pipeline(conn, Console(quiet=True), config, progress=_FakeProgress())

    assert not export_dir.exists()


def test_run_pipeline_album_import_failure_is_non_fatal(
    conn,
    monkeypatch,
    tmp_path,
) -> None:
    input_path, _, output_path = _prepare_run(monkeypatch, tmp_path)

    class FailingPhotos:
        def random_photo_from_album(self, _name, exclude_ids=None):
            return None

        def add_to_photos_album(self, *_args):
            msg = "import failed"
            raise RuntimeError(msg)

    console = Console(record=True, width=200)
    config = _config(tmp_path, image_path=str(input_path), destination_album="Dest")

    result = run_pipeline(
        conn,
        console,
        config,
        progress=_FakeProgress(),
        photos=FailingPhotos(),
    )

    assert result.output_paths == (str(output_path),)
    assert _run_status(conn, result.run_id) == ("success", None)
    assert "Failed to add to Photos album" in console.export_text()


def test_run_pipeline_session_svg_saved(conn, monkeypatch, tmp_path) -> None:
    input_path, _, _ = _prepare_run(monkeypatch, tmp_path)
    console = Console(quiet=True, record=True)
    config = _config(tmp_path, image_path=str(input_path), session_svg=True)

    result = run_pipeline(conn, console, config, progress=_FakeProgress())

    assert (tmp_path / "out" / f"imagemine_{result.run_id}.svg").exists()


def test_pipeline_result_output_path_none_when_empty() -> None:
    assert PipelineResult(output_paths=(), run_id=1).output_path is None
