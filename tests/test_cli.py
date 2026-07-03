import importlib
import pathlib
import sys
import types
from types import SimpleNamespace

import pytest


def _install_import_stubs(monkeypatch) -> None:
    root = pathlib.Path(__file__).resolve().parents[1] / "src"
    monkeypatch.syspath_prepend(str(root))

    anthropic = types.ModuleType("anthropic")
    anthropic.Anthropic = object
    anthropic_types = types.ModuleType("anthropic.types")
    anthropic_beta = types.ModuleType("anthropic.types.beta")

    class BetaTextBlock:
        pass

    anthropic_beta.BetaTextBlock = BetaTextBlock

    gemimg = types.ModuleType("gemimg")
    gemimg.GemImg = object

    class ImageGen:
        image_path = "generated.png"

    gemimg.ImageGen = ImageGen

    pil = types.ModuleType("PIL")

    class ImageModule:
        class Image:
            pass

        class Resampling:
            LANCZOS = object()

    class FakePngInfo:
        def add_text(self, *_args, **_kwargs):
            pass

    class PngImagePluginModule:
        PngInfo = FakePngInfo

    pil.Image = ImageModule
    pil.PngImagePlugin = PngImagePluginModule

    monkeypatch.setitem(sys.modules, "anthropic", anthropic)
    monkeypatch.setitem(sys.modules, "anthropic.types", anthropic_types)
    monkeypatch.setitem(sys.modules, "anthropic.types.beta", anthropic_beta)
    monkeypatch.setitem(sys.modules, "gemimg", gemimg)
    monkeypatch.setitem(sys.modules, "PIL", pil)


def _clear_imagemine_modules() -> None:
    for module_name in tuple(sys.modules):
        if module_name == "imagemine" or module_name.startswith("imagemine."):
            sys.modules.pop(module_name, None)


def _import_cli(monkeypatch):
    _install_import_stubs(monkeypatch)
    _clear_imagemine_modules()
    return importlib.import_module("imagemine.cli")


def _base_args(tmp_path, **overrides) -> SimpleNamespace:
    values = {
        "image_path": str(tmp_path / "photo.jpg"),
        "input_album": None,
        "input_dir": None,
        "output_dir": str(tmp_path / "out"),
        "desc_temp": None,
        "img_temp": None,
        "destination_album": None,
        "story": None,
        "style": None,
        "fresh": False,
        "choose_style": False,
        "list_styles": False,
        "add_style": False,
        "remove_style": False,
        "export_styles": None,
        "import_styles": None,
        "list_character_mappings": False,
        "add_character_mapping": False,
        "remove_character_mapping": False,
        "silent": False,
        "json_output": False,
        "history": False,
        "config": False,
        "session_svg": False,
        "config_path": None,
        "launchd": None,
        "aspect_ratio": None,
        "debug": False,
        "dry_run": False,
        "reuse_description": False,
        "from_run": None,
        "count": 1,
        "variations": 1,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _patch_resolvers(monkeypatch, cli) -> None:
    monkeypatch.setattr(cli, "dispatch_subcommand", lambda *_args: False)
    monkeypatch.setattr(
        cli,
        "_resolve_required_option",
        lambda *_a, default, **_kw: default,
    )
    monkeypatch.setattr(
        cli,
        "_resolve_option",
        lambda _conn, cli_value, *_args, **_kwargs: cli_value,
    )
    monkeypatch.setattr(cli, "_resolve_api_key", lambda *_a: "key")


def test_main_stops_when_subcommand_is_handled(monkeypatch, tmp_path) -> None:
    cli = _import_cli(monkeypatch)
    args = _base_args(tmp_path)
    init_db_calls = []
    pipeline_calls = []

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(
        cli,
        "init_db",
        lambda db_path: init_db_calls.append(db_path) or object(),
    )
    monkeypatch.setattr(cli, "dispatch_subcommand", lambda *_args: True)
    monkeypatch.setattr(
        cli,
        "run_pipeline",
        lambda *run_args, **run_kwargs: pipeline_calls.append((run_args, run_kwargs)),
    )

    cli.main()

    assert init_db_calls == [cli.DEFAULT_DB_PATH]
    assert pipeline_calls == []
    assert pathlib.Path(args.output_dir).is_dir()


def test_main_runs_pipeline_with_resolved_config(monkeypatch, tmp_path) -> None:
    cli = _import_cli(monkeypatch)
    pipeline_module = importlib.import_module("imagemine._pipeline")
    args = _base_args(
        tmp_path,
        output_dir="relative-output",
        config_path="~/custom/imagemine.db",
        story="some story",
    )
    init_db_calls = []
    pipeline_calls = []
    fake_conn = object()

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(
        cli,
        "init_db",
        lambda db_path: init_db_calls.append(db_path) or fake_conn,
    )
    _patch_resolvers(monkeypatch, cli)
    monkeypatch.setattr(
        cli,
        "run_pipeline",
        lambda *run_args, **run_kwargs: pipeline_calls.append((run_args, run_kwargs))
        or pipeline_module.PipelineResult(output_paths=("/out.png",), run_id=1),
    )

    cli.main()

    assert init_db_calls == [pathlib.Path(args.config_path).expanduser()]
    assert len(pipeline_calls) == 1
    positional, kwargs = pipeline_calls[0]
    conn, _console, config = positional
    assert conn is fake_conn
    assert config.output_dir == pathlib.Path(args.output_dir).resolve()
    assert config.image_path == args.image_path
    assert config.story == "some story"
    assert config.anthropic_api_key == "key"
    assert "progress" in kwargs
    assert kwargs["photos"] is None


def test_main_count_runs_pipeline_multiple_times(monkeypatch, tmp_path) -> None:
    cli = _import_cli(monkeypatch)
    pipeline_module = importlib.import_module("imagemine._pipeline")
    args = _base_args(tmp_path, count=3)
    pipeline_calls = []

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(cli, "init_db", lambda _db_path: object())
    _patch_resolvers(monkeypatch, cli)
    monkeypatch.setattr(
        cli,
        "run_pipeline",
        lambda *run_args, **run_kwargs: pipeline_calls.append(run_args)
        or pipeline_module.PipelineResult(
            output_paths=(f"/out{len(pipeline_calls)}.png",),
            run_id=len(pipeline_calls),
        ),
    )

    cli.main()

    assert len(pipeline_calls) == 3


def test_main_exits_when_every_run_fails(monkeypatch, tmp_path) -> None:
    cli = _import_cli(monkeypatch)
    errors_module = importlib.import_module("imagemine.errors")
    args = _base_args(tmp_path)

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(cli, "init_db", lambda _db_path: object())
    _patch_resolvers(monkeypatch, cli)

    def failing_pipeline(*_args, **_kwargs):
        raise errors_module.InputError("Input file not found: photo.jpg")

    monkeypatch.setattr(cli, "run_pipeline", failing_pipeline)

    with pytest.raises(SystemExit) as exc_info:
        cli.main()
    assert exc_info.value.code == 1


def test_main_continues_after_partial_failure(monkeypatch, tmp_path) -> None:
    cli = _import_cli(monkeypatch)
    pipeline_module = importlib.import_module("imagemine._pipeline")
    errors_module = importlib.import_module("imagemine.errors")
    args = _base_args(tmp_path, count=2)
    calls = []

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(cli, "init_db", lambda _db_path: object())
    _patch_resolvers(monkeypatch, cli)

    def flaky_pipeline(*_args, **_kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise errors_module.GenerationError("boom")
        return pipeline_module.PipelineResult(output_paths=("/out.png",), run_id=2)

    monkeypatch.setattr(cli, "run_pipeline", flaky_pipeline)

    cli.main()

    assert len(calls) == 2


def test_main_rejects_invalid_count(monkeypatch, tmp_path) -> None:
    cli = _import_cli(monkeypatch)
    args = _base_args(tmp_path, count=0)

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(cli, "init_db", lambda _db_path: object())
    monkeypatch.setattr(cli, "dispatch_subcommand", lambda *_args: False)

    with pytest.raises(SystemExit) as exc_info:
        cli.main()
    assert exc_info.value.code == 1


def test_main_rejects_invalid_variations(monkeypatch, tmp_path) -> None:
    cli = _import_cli(monkeypatch)
    args = _base_args(tmp_path, variations=-1)

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(cli, "init_db", lambda _db_path: object())
    monkeypatch.setattr(cli, "dispatch_subcommand", lambda *_args: False)

    with pytest.raises(SystemExit) as exc_info:
        cli.main()
    assert exc_info.value.code == 1


def test_main_rejects_album_and_dir_flags_together(monkeypatch, tmp_path) -> None:
    cli = _import_cli(monkeypatch)
    args = _base_args(tmp_path, input_album="Album", input_dir=str(tmp_path))

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(cli, "init_db", lambda _db_path: object())
    monkeypatch.setattr(cli, "dispatch_subcommand", lambda *_args: False)

    with pytest.raises(SystemExit) as exc_info:
        cli.main()
    assert exc_info.value.code == 1


def test_main_input_dir_flag_overrides_configured_album(monkeypatch, tmp_path) -> None:
    cli = _import_cli(monkeypatch)
    pipeline_module = importlib.import_module("imagemine._pipeline")
    args = _base_args(
        tmp_path,
        image_path=None,
        input_dir=str(tmp_path),
    )
    pipeline_calls = []

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(cli, "init_db", lambda _db_path: object())
    monkeypatch.setattr(cli, "dispatch_subcommand", lambda *_args: False)
    monkeypatch.setattr(
        cli,
        "_resolve_required_option",
        lambda *_a, default, **_kw: default,
    )

    def fake_resolve_option(_conn, cli_value, config_key, **_kwargs):
        if config_key == "INPUT_ALBUM":
            return cli_value if cli_value is not None else "ConfiguredAlbum"
        return cli_value

    monkeypatch.setattr(cli, "_resolve_option", fake_resolve_option)
    monkeypatch.setattr(cli, "_resolve_api_key", lambda *_a: "key")
    monkeypatch.setattr(
        cli,
        "run_pipeline",
        lambda *run_args, **run_kwargs: pipeline_calls.append(run_args)
        or pipeline_module.PipelineResult(output_paths=("/out.png",), run_id=1),
    )

    cli.main()

    config = pipeline_calls[0][2]
    assert config.input_album is None
    assert config.input_dir == str(tmp_path)


def test_main_image_path_overrides_configured_input_album(
    monkeypatch,
    tmp_path,
) -> None:
    cli = _import_cli(monkeypatch)
    pipeline_module = importlib.import_module("imagemine._pipeline")
    args = _base_args(tmp_path)
    pipeline_calls = []

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(cli, "init_db", lambda _db_path: object())
    monkeypatch.setattr(cli, "dispatch_subcommand", lambda *_args: False)
    monkeypatch.setattr(
        cli,
        "_resolve_required_option",
        lambda *_a, default, **_kw: default,
    )

    def fake_resolve_option(_conn, cli_value, config_key, **_kwargs):
        if config_key == "INPUT_ALBUM":
            return cli_value if cli_value is not None else "ConfiguredAlbum"
        return cli_value

    monkeypatch.setattr(cli, "_resolve_option", fake_resolve_option)
    monkeypatch.setattr(cli, "_resolve_api_key", lambda *_a: "key")
    monkeypatch.setattr(
        cli,
        "run_pipeline",
        lambda *run_args, **run_kwargs: pipeline_calls.append((run_args, run_kwargs))
        or pipeline_module.PipelineResult(output_paths=("/out.png",), run_id=1),
    )

    cli.main()

    config = pipeline_calls[0][0][2]
    assert config.image_path == args.image_path
    assert config.input_album is None
    assert config.input_dir is None
    assert pipeline_calls[0][1]["photos"] is None


def test_build_config_from_run_ignores_configured_input_sources(
    monkeypatch,
    tmp_path,
) -> None:
    cli = _import_cli(monkeypatch)
    args = _base_args(tmp_path, image_path=None, from_run=7)

    monkeypatch.setattr(
        cli,
        "_resolve_required_option",
        lambda *_a, default, **_kw: default,
    )

    def fake_resolve_option(_conn, cli_value, config_key, **_kwargs):
        if config_key == "INPUT_ALBUM":
            return "ConfiguredAlbum"
        if config_key == "INPUT_DIR":
            return str(tmp_path)
        return cli_value

    monkeypatch.setattr(cli, "_resolve_option", fake_resolve_option)
    monkeypatch.setattr(cli, "_resolve_api_key", lambda *_a: "key")

    config = cli._build_config(
        object(),
        args,
        tmp_path / "out",
        0.0,
        pytest.fail,
    )

    assert config.from_run == 7
    assert config.input_album is None
    assert config.input_dir is None


def test_main_rejects_configured_album_and_dir(monkeypatch, tmp_path) -> None:
    cli = _import_cli(monkeypatch)
    args = _base_args(tmp_path, image_path=None)
    errors = []

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(cli, "init_db", lambda _db_path: object())
    monkeypatch.setattr(cli, "dispatch_subcommand", lambda *_args: False)
    monkeypatch.setattr(
        cli,
        "_resolve_required_option",
        lambda *_a, default, **_kw: default,
    )

    def fake_resolve_option(_conn, cli_value, config_key, **_kwargs):
        if config_key == "INPUT_ALBUM":
            return "ConfiguredAlbum"
        if config_key == "INPUT_DIR":
            return str(tmp_path)
        return cli_value

    monkeypatch.setattr(cli, "_resolve_option", fake_resolve_option)
    monkeypatch.setattr(cli, "_resolve_api_key", lambda *_a: "key")

    with pytest.raises(SystemExit) as exc_info:
        cli._build_config(
            object(),
            args,
            tmp_path / "out",
            0.0,
            errors.append,
        )

    assert exc_info.value.code == 1
    assert errors == ["INPUT_ALBUM and INPUT_DIR are both configured; set only one."]


def test_main_passes_new_flags_into_config(monkeypatch, tmp_path) -> None:
    cli = _import_cli(monkeypatch)
    pipeline_module = importlib.import_module("imagemine._pipeline")
    args = _base_args(
        tmp_path,
        dry_run=True,
        reuse_description=True,
        from_run=7,
        variations=4,
    )
    pipeline_calls = []

    monkeypatch.setattr(cli, "_parse_args", lambda: args)
    monkeypatch.setattr(cli, "init_db", lambda _db_path: object())
    _patch_resolvers(monkeypatch, cli)
    monkeypatch.setattr(
        cli,
        "run_pipeline",
        lambda *run_args, **run_kwargs: pipeline_calls.append(run_args)
        or pipeline_module.PipelineResult(output_paths=(), run_id=1),
    )

    cli.main()

    config = pipeline_calls[0][2]
    assert config.dry_run is True
    assert config.reuse_description is True
    assert config.from_run == 7
    assert config.variations == 4
