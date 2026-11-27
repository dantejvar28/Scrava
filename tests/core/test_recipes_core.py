"""Core contract for the ingestion recipe store and transform engine."""

from __future__ import annotations

from scrava_core.recipes import store, transform
from scrava_core.recipes.transform import script_store
from scrava_core.runtime import resolve_runtime


def test_store_paths_use_the_runtime_data_dir():
    data_dir = resolve_runtime().data_dir

    assert store.DATA_DIR == data_dir
    assert store.DB_PATH == data_dir / "source_recipes.db"
    assert store.REFERENCES_DIR == data_dir / "references"


def test_script_store_uses_the_runtime_data_dir():
    assert script_store.SCRIPTS_DIR == (
        resolve_runtime().data_dir / "SourceTransformScripts"
    )


def test_store_round_trip_in_temporary_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "source_recipes.db")
    monkeypatch.setattr(store, "REFERENCES_DIR", tmp_path / "references")

    saved = store.save_recipe(
        "TablaDemo", "mapping", {"columns": [{"target": "A"}]}, "qa@ceven.com"
    )
    assert saved.ok and saved.version == 1

    recipe = store.get_recipe("TablaDemo")
    assert recipe["config"]["columns"][0]["target"] == "A"
    assert (tmp_path / "source_recipes.db").exists()


def test_transform_public_api_is_available():
    for name in ("run_recipe", "read_input", "apply_step", "render_python"):
        assert callable(getattr(transform, name))


def test_recipes_package_reexports_the_store_and_transform_modules():
    import scrava_core.recipes as recipes

    assert recipes.store is store
    assert recipes.transform is transform
    assert recipes.save_recipe is store.save_recipe


def test_transform_submodules_import_from_the_core_package():
    from scrava_core.recipes.transform import script_store as core_script_store
    from scrava_core.recipes.transform.operations import apply_step as core_apply_step

    assert core_script_store.write_recipe_script is script_store.write_recipe_script
    assert core_apply_step is transform.apply_step
