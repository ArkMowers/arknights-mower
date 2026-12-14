"""进驻总览只比对同名片段的候选，缺少有效证据时由选人页核对。"""

import json
import lzma
import pickle
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from PIL import Image

from arknights_mower.tests.staffing_overview_tests import (
    SAMPLED,
    frame,
    short_name_frame,
)
from arknights_mower.utils import overview_avatars as avatars
from arknights_mower.utils import staffing_overview as screen
from arknights_mower.utils.res_version import content_hash, package_file_paths
from auto_get_res_new import write_overview_avatars

ROOT = Path(__file__).resolve().parents[2]
BUNDLED = ROOT / "ui/public/avatar/overview"


def test_bundled_templates_cover_only_ambiguous_names():
    with lzma.open(ROOT / "arknights_mower/models/operator_select.model") as stream:
        templates = pickle.load(stream)
    pairs = {
        (name, other)
        for name in templates
        for other in avatars.longer_names(name, templates)
    }
    assert {("凯尔希", "凯尔希·思衡托"), ("艾雅法拉", "纯烬艾雅法拉")} <= pairs
    files = set(BUNDLED.glob("*.webp"))
    assert {p.stem for p in files} == {name for pair in pairs for name in pair}
    package = set(package_file_paths(ROOT))
    for path in files:
        assert path.relative_to(ROOT) in package
        with Image.open(path) as image:
            assert image.width == 86 and image.height % 70 == 0
            assert all(
                np.ptp(patch)
                for patch in np.asarray(image.convert("L")).reshape(-1, 70, 86)
            )


@pytest.mark.parametrize(
    "room,title,y,top,agent",
    [
        ("records", "制造站1", 487, 0, "杰西卡"),
        ("gold", "制造站2", 132, 78, "调香师"),
        ("trade", "贸易站2", 767, 156, "夜刀"),
    ],
)
def test_same_slot_confirms_only_related_names(monkeypatch, room, title, y, top, agent):
    image = frame(room)
    image[y + 44 : y + 122, 1140:1238] = frame("slot_samples")[top : top + 78]
    monkeypatch.setattr(avatars, "resource_ui_path", lambda _: BUNDLED)
    load = Mock(wraps=avatars.loadimg)
    monkeypatch.setattr(avatars, "loadimg", load)
    verify = Mock()
    result = screen.read_overview(image, SAMPLED, title, y, 3, selection_names=verify)
    assert result.slots[1].name == agent
    verify.assert_not_called()
    assert {Path(c.args[0]).stem for c in load.call_args_list} == {
        agent
    } | screen._longer_names(agent)


@pytest.mark.parametrize(
    "case", ["skin", "unknown", "close", "absent", "old_package", "other_slot", "flat"]
)
def test_skin_or_selection(monkeypatch, tmp_path, case):
    short, full = "艾雅法拉", "纯烬艾雅法拉"
    image = short_name_frame(short)
    y = screen.cards(image, "work")["贸易站1"]
    # 从已发布的候选中取一张非默认头像，模拟同岗位的换装。
    skin = cv2.imread(str(BUNDLED / f"{full}.webp"), 0)[-70:]
    if case == "unknown":
        skin = np.flip(skin, axis=1)
    x = 1146 if case == "other_slot" else 978
    image[y + 48 : y + 118, x : x + 86] = skin[:, :, None]
    for name in (short, full):
        if case == "old_package" or case == "absent" and name == short:
            continue
        source = full if case == "close" else name
        path = tmp_path / f"{name}.webp"
        path.write_bytes((BUNDLED / f"{source}.webp").read_bytes())
        if case == "flat" and name == short:
            Image.new("L", (86, 70)).save(path, lossless=True)
    monkeypatch.setattr(avatars, "resource_ui_path", lambda _: tmp_path)
    verify = Mock(return_value={1: short})
    result = screen.read_overview(
        image, SAMPLED, "贸易站1", y, 3, selection_names=verify
    )
    if case == "skin":
        verify.assert_not_called()
        assert result.slots[0].name == full
    else:
        verify.assert_called_once()
        assert result.slots[0].name == short


def test_new_skin_is_picked_up_when_image_arrives(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    public = Path("ui/public/avatar")
    public.mkdir(parents=True)
    table = Path("gamedata/excel/skin_table.json")
    table.parent.mkdir(parents=True)
    Path("avatar").mkdir()
    names = {"char_a": "甲", "char_a2": "前后左右甲", "char_b": "乙"}
    characters = {key: {"name": name} for key, name in names.items()}
    templates = {}
    for i, name in enumerate(names.values()):
        templates[name] = np.ones((30, 30 * len(name)), np.uint8)
        pixels = np.random.default_rng(i).integers(0, 256, (96, 96), np.uint8)
        Image.fromarray(pixels).save(public / f"{name}.webp", lossless=True)
    skins = {"skin": {"charId": "char_a2", "avatarId": "char_a2_new#2"}}
    table.write_text(json.dumps({"charSkins": skins}), encoding="utf-8")

    def build():
        write_overview_avatars(templates, characters, tmp_path)
        return content_hash(tmp_path, package_file_paths(tmp_path))

    before = build()
    assert "char_a2_new#2" in capsys.readouterr().out
    target = public / "overview"
    assert {f.name for f in target.iterdir()} == {"甲.webp", "前后左右甲.webp"}
    Image.fromarray(np.rot90(pixels)).save("avatar/char_a2_new#2.png")
    after = build()
    assert after != before and build() == after
    with (
        Image.open(target / "甲.webp") as short,
        Image.open(target / "前后左右甲.webp") as long,
    ):
        assert short.size == (86, 70)
        assert long.size == (86, 140)
    del templates["前后左右甲"]
    build()
    assert not list(target.iterdir())
    assert (public / "甲.webp").exists()
