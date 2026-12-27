"""Run the first growth import and goal read before other tests load config."""

from arknights_mower.tests.desktop_startup_import_tests import run_isolated


def test_growth_calculation_does_not_initialize_instance(tmp_path):
    run_isolated(
        """
        import sys
        from arknights_mower.utils import growth

        stock = growth.inventory_counts({"items": [{"id": "2002", "count": 3}]}, {})
        assert stock["growth_exp"] == 1200
        assert "arknights_mower.utils.config" not in sys.modules
        """,
        tmp_path / "instance",
    )
    assert not (tmp_path / "instance/config").exists()


def test_first_goal_read_migrates_legacy_file_and_shares_writer(tmp_path):
    run_isolated(
        """
        import json
        import os
        from pathlib import Path

        root = Path(os.environ["MOWER_DATA_DIR"])
        legacy = root / "tmp/growth_plan.json"
        legacy.parent.mkdir()
        goal = {"char_id": "char_test", "module_id": "level_max"}
        legacy.write_text(json.dumps([goal]), encoding="utf-8")

        from arknights_mower.utils import growth
        assert legacy.is_file()
        assert growth.load_goals() == [goal]
        assert not legacy.exists()
        target = root / "config/growth_plan.json"
        assert json.loads(target.read_text(encoding="utf-8")) == [goal]

        from arknights_mower.utils import config
        assert config.atomic_write is growth.atomic_write
        """,
        tmp_path / "instance",
    )


def test_first_goal_edit_aborts_if_legacy_move_fails(tmp_path):
    run_isolated(
        """
        import os
        from pathlib import Path
        from unittest.mock import patch

        root = Path(os.environ["MOWER_DATA_DIR"])
        legacy = root / "tmp/growth_plan.json"
        legacy.parent.mkdir()
        saved = '[{"char_id": "previous", "module_id": "level_max"}]'
        legacy.write_text(saved, encoding="utf-8")

        from arknights_mower.utils import growth
        skills = {"growth": {"characters": {"a": {"phases": [{"max_level": 30}]}}}}
        box = {"characters": [{"id": "a"}]}
        with patch("os.replace", side_effect=PermissionError("locked")) as move:
            try:
                growth.set_goal("a", "level_max", True, box, skills)
            except OSError as exc:
                assert isinstance(exc.__cause__, PermissionError)
            else:
                raise AssertionError("A failed migration must stop the edit")
        target = root / "config/growth_plan.json"
        move.assert_called_once_with(legacy, target)
        assert legacy.read_text(encoding="utf-8") == saved
        assert not target.exists()
        assert growth.load_goals() == [{"char_id": "previous", "module_id": "level_max"}]
        """,
        tmp_path / "instance",
    )
