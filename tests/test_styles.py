from types import SimpleNamespace

import pytest

import imagemine._styles as styles


def test_run_remove_style_deduplicates_selected_indices(monkeypatch) -> None:
    printed = []
    removed = []
    prompt_answers = iter(["1,1,2", "y"])

    fake_console = SimpleNamespace(print=lambda *args, **_kwargs: printed.append(args))
    monkeypatch.setattr(styles, "Console", lambda: fake_console)
    monkeypatch.setattr(
        styles,
        "get_all_styles",
        lambda _conn: [
            ("Alpha", "first", 0, "2026-03-09T00:00:00"),
            ("Beta", "second", 0, "2026-03-09T00:00:00"),
        ],
    )
    monkeypatch.setattr(
        styles.Prompt,
        "ask",
        lambda *_args, **_kwargs: next(prompt_answers),
    )
    monkeypatch.setattr(
        styles,
        "remove_style",
        lambda _conn, name: removed.append(name),
    )

    styles._run_remove_style(object())

    assert removed == ["Alpha", "Beta"]
    assert ("\n  [green]✓[/] Removed 2 style(s).",) in printed


# ---------------------------------------------------------------------------
# export / import
# ---------------------------------------------------------------------------


def test_export_and_import_styles_round_trip(conn, tmp_path) -> None:
    path = tmp_path / "styles.json"
    exported = styles.export_styles(conn, path)
    assert exported > 0

    styles.remove_style(conn, "Watercolor")
    imported = styles.import_styles(conn, path)

    assert imported == exported
    names = [name for name, *_ in styles.get_all_styles(conn)]
    assert "Watercolor" in names


def test_import_styles_preserves_used_count(conn, tmp_path) -> None:
    path = tmp_path / "styles.json"
    styles.increment_style_count(conn, "Watercolor")
    styles.export_styles(conn, path)

    styles.import_styles(conn, path)

    used = {name: count for name, _, count, _ in styles.get_all_styles(conn)}
    assert used["Watercolor"] == 1


def test_import_styles_preserves_created_at(conn, tmp_path) -> None:
    path = tmp_path / "styles.json"
    conn.execute(
        "UPDATE styles SET description = ?, used_count = ?, created_at = ?"
        " WHERE name = ?",
        ("old", 3, "2000-01-01 00:00:00", "Watercolor"),
    )
    conn.commit()
    path.write_text('[{"name": "Watercolor", "description": "updated"}]')

    styles.import_styles(conn, path)

    row = conn.execute(
        "SELECT description, used_count, created_at FROM styles WHERE name = ?",
        ("Watercolor",),
    ).fetchone()
    assert row == ("updated", 3, "2000-01-01 00:00:00")


def test_add_style_preserves_existing_metadata(conn) -> None:
    conn.execute(
        "UPDATE styles SET used_count = ?, created_at = ? WHERE name = ?",
        (2, "2000-01-01 00:00:00", "Watercolor"),
    )
    conn.commit()

    styles.add_style(conn, "Watercolor", "updated")

    row = conn.execute(
        "SELECT description, used_count, created_at FROM styles WHERE name = ?",
        ("Watercolor",),
    ).fetchone()
    assert row == ("updated", 2, "2000-01-01 00:00:00")


def test_import_styles_rejects_non_list(conn, tmp_path) -> None:
    path = tmp_path / "styles.json"
    path.write_text('{"name": "X", "description": "Y"}')
    with pytest.raises(TypeError, match="JSON list"):
        styles.import_styles(conn, path)


def test_import_styles_rejects_invalid_entry(conn, tmp_path) -> None:
    path = tmp_path / "styles.json"
    path.write_text('[{"name": "X"}]')
    with pytest.raises(ValueError, match="Invalid style entry"):
        styles.import_styles(conn, path)


def test_import_styles_rejects_invalid_entry_without_partial_writes(
    conn,
    tmp_path,
) -> None:
    path = tmp_path / "styles.json"
    path.write_text(
        '[{"name": "Atomic", "description": "valid"}, {"name": "Broken"}]',
    )

    with pytest.raises(ValueError, match="Invalid style entry"):
        styles.import_styles(conn, path)

    names = [name for name, *_ in styles.get_all_styles(conn)]
    assert "Atomic" not in names


def test_run_import_styles_exits_on_bad_file(conn, tmp_path, monkeypatch) -> None:
    fake_console = SimpleNamespace(print=lambda *_a, **_k: None)
    monkeypatch.setattr(styles, "Console", lambda: fake_console)
    with pytest.raises(SystemExit) as exc_info:
        styles._run_import_styles(conn, str(tmp_path / "missing.json"))
    assert exc_info.value.code == 1
