"""Current SS metadata is generated without activity-specific click coordinates."""

import importlib.util
import json
from copy import deepcopy
from pathlib import Path

import pytest

from arknights_mower.utils import event_shop_data as generation
from arknights_mower.utils import maa_event_shop as runtime
from arknights_mower.utils.res_version import is_package_file

START = 1793487600
END = 1795291199
REWARD_END = 1795895999
ACTIVITY = {
    "basicInfo": {
        "act55side": {
            "name": "时间啊，向前！",
            "templateShopId": "shop_act55side",
            "hasStage": True,
            "startTime": START,
            "endTime": END,
            "rewardEndTime": REWARD_END,
        }
    },
    "zoneToActivity": {f"act55side_zone{i}": "act55side" for i in (1, 2, 3)},
}
ZONES = {
    f"act55side_zone{i}": {"zoneNameSecond": name}
    for i, name in enumerate(("残照终尽", "长冬初青", "世纪之春"), 1)
}
STAGES = {
    code: {
        "code": code,
        "zoneId": f"act55side_zone{i}",
        "stageDropInfo": {
            "displayDetailRewards": [
                {"type": "ACTIVITY_ITEM", "id": "act55side_token_record"}
            ]
        },
    }
    for i, code in enumerate(("TL-1", "TL-EX-1", "TL-S-1"), 1)
}


def generate(activity=None, zones=None, stages=None, now=START + 1):
    return generation.compile_activity_shops(
        activity or ACTIVITY,
        zones=ZONES if zones is None else zones,
        stages=STAGES if stages is None else stages,
        now=now,
    )


def test_current_ss_contains_navigation_metadata_and_no_coordinates():
    shop = generate()[0]
    assert shop["activity_id"] == "act55side"
    assert shop["chapters"] == {"normal": "残照终尽", "ex": "长冬初青", "s": "世纪之春"}
    assert set(shop["entry_names"]) == {"残照终尽", "长冬初青", "世纪之春"}
    assert shop["token_ids"] == ["act55side_token_record"]
    assert {"x", "y", "confirm_text"}.isdisjoint(shop)
    assert shop["end_ts"] == END
    assert shop["reward_end_ts"] == REWARD_END


@pytest.mark.parametrize("now", [END, REWARD_END - 1])
def test_no_current_ss_after_battle_period_even_if_shop_rewards_remain(now):
    assert generate(now=now) == []


def test_preloaded_rerun_switches_at_battle_start(tmp_path, monkeypatch):
    activity, zones, stages = deepcopy((ACTIVITY, ZONES, STAGES))
    rerun_start = END + 1
    activity["basicInfo"]["act46sre"] = {
        "name": "雪山降临1101·复刻",
        "templateShopId": "shop_act46sre",
        "hasStage": True,
        "startTime": rerun_start,
        "endTime": rerun_start + 100,
        "rewardEndTime": rerun_start + 200,
    }
    token = "act46side_token_detector_rep_1"
    icon = "act46side_token_detector"
    for index, (code, title) in enumerate(
        [("OS-1", "圣巡之旅"), ("OS-EX-1", "变革之路"), ("OS-S-1", "喀兰之心")], 1
    ):
        zone = f"act46sre_zone{index}"
        activity["zoneToActivity"][zone] = "act46sre"
        zones[zone] = {"zoneNameSecond": title}
        stages[code] = {
            "code": code,
            "zoneId": zone,
            "stageDropInfo": {
                "displayDetailRewards": [{"type": "ACTIVITY_ITEM", "id": token}]
            },
        }

    activity["missionData"] = [
        {
            "missionGroup": "act55side",
            "rewards": [{"type": "CHAR", "id": "char_first"}],
        },
        {
            "missionGroup": "act46sre",
            "rewards": [
                {"type": "CHAR", "id": "char_rerun"},
                {"type": "FURN", "id": "gift"},
                {"type": "FURN", "id": "plaque"},
            ],
        },
    ]
    output = tmp_path / "event_shop.json"
    kwargs = {
        "zones": zones,
        "stages": stages,
        "items": {
            token: {"iconId": icon},
            "p_char_first": {"name": "甲的信物"},
            "p_char_rerun": {"name": "乙的信物"},
        },
        "furnitures": {
            "gift": {"themeId": "room", "name": "赠品", "obtainApproach": "活动获得"},
            "chair": {"themeId": "room", "name": "转椅", "obtainApproach": "活动获得"},
            "lamp": {
                "themeId": "room",
                "name": "灯",
                "obtainApproach": "家具商店限时购买",
            },
            "plaque": {"themeId": "", "name": "饰牌", "obtainApproach": "活动获得"},
            "other": {"themeId": "", "name": "摆件", "obtainApproach": "活动获得"},
        },
    }
    shops = generation.write_event_shop_data(activity, output, now=START + 1, **kwargs)
    assert [shop["activity_id"] for shop in shops] == ["act55side", "act46sre"]
    assert shops[1]["token_ids"] == [token]
    assert shops[1]["token_icon_ids"] == [icon]
    assert shops[1]["chapters"] == {
        "normal": "圣巡之旅",
        "ex": "变革之路",
        "s": "喀兰之心",
    }

    monkeypatch.setattr(runtime, "resource_pkg_path", lambda _: output)
    monkeypatch.setattr(runtime, "weekly_plan_uses_activity", lambda *_: True)
    assert runtime.select_shop(object(), START - 1) is None
    first = runtime.select_shop(object(), END - 1)
    assert first["activity_id"] == "act55side"
    assert first["operator_token_names"] == ["甲的信物"]
    assert "furniture_names" not in first
    rerun = runtime.select_shop(object(), rerun_start)
    assert rerun["token_icon_ids"] == [icon]
    assert rerun["operator_token_names"] == ["乙的信物"]
    assert rerun["furniture_names"] == ["转椅"]
    assert runtime.select_shop(object(), rerun_start + 100) is None

    del zones["act46sre_zone2"]
    assert [
        shop["activity_id"]
        for shop in generation.write_event_shop_data(
            activity, output, now=START, **kwargs
        )
    ] == ["act55side"]
    with pytest.raises(ValueError, match="act46sre"):
        generation.write_event_shop_data(activity, output, now=rerun_start, **kwargs)


def test_special_event_and_activity_without_shop_are_not_ss_candidates():
    d = deepcopy(ACTIVITY)
    d["basicInfo"]["act55side"]["templateShopId"] = ""
    d["basicInfo"]["act999mini"] = dict(ACTIVITY["basicInfo"]["act55side"])
    assert generate(activity=d) == []


@pytest.mark.parametrize("missing", ["zones", "stages", "token"])
def test_incomplete_inputs_do_not_publish_empty_adaptation(missing):
    zones, stages = deepcopy(ZONES), deepcopy(STAGES)
    if missing == "zones":
        zones.clear()
    elif missing == "stages":
        stages.clear()
    else:
        for stage in stages.values():
            stage["stageDropInfo"]["displayDetailRewards"] = []
    with pytest.raises(ValueError):
        generate(zones=zones, stages=stages)


def test_generated_package_is_readable_and_respects_current_ss_window(
    tmp_path, monkeypatch
):
    output = tmp_path / "event_shop.json"
    generation.write_event_shop_data(
        ACTIVITY, output, zones=ZONES, stages=STAGES, now=START + 1
    )
    monkeypatch.setattr(runtime, "resource_pkg_path", lambda _: output)
    monkeypatch.setattr(
        runtime,
        "weekly_plan_uses_activity",
        lambda manager, activity: activity == "时间啊，向前！",
    )
    selected = runtime.select_shop(object(), START + 1)
    assert selected["token_ids"] == ["act55side_token_record"]
    assert selected["chapters"]["ex"] == "长冬初青"
    assert runtime.select_shop(object(), END) is None
    assert is_package_file("arknights_mower/data/event_shop.json")
    assert not is_package_file("arknights_mower/data/event_shop_layouts.json")


@pytest.fixture
def layouts():
    return json.loads(generation.LAYOUTS.read_text("utf-8"))


def test_legacy_client_geometry_helper_remains_readable(layouts):
    for chain in layouts["act55side"]["chains"]:
        assert generation.button_rect(chain) == pytest.approx(
            (1361.2812532, 205.0799474, 1561.2812532, 305.0799474)
        )


def test_starlight_market_layout_on_standard_frame():
    # act56side 的完整画布内，group_btn 居中，btn_shop 锚定在其右边中点。
    def node(anchor_x, width, height, x, y):
        return {
            "m_AnchorMin": {"x": anchor_x, "y": 0.5},
            "m_AnchorMax": {"x": anchor_x, "y": 0.5},
            "m_SizeDelta": {"x": width, "y": height},
            "m_AnchoredPosition": {"x": x, "y": y},
            "m_Pivot": {"x": 0.5, "y": 0.5},
            "m_LocalScale": {"x": 1, "y": 1},
            "m_LocalRotation": {"x": 0, "y": 0, "z": 0, "w": 1},
        }

    group = node(0.5, 1280, 720, 0, 0)
    button = node(1, 136, 136, -632, -277)
    assert generation.button_rect(
        [group, button], reference_size=(1280, 720)
    ) == pytest.approx((870, 853.5, 1074, 1057.5))


@pytest.mark.parametrize("reference_size", [(0, 0), (1280, 800)])
def test_button_rect_rejects_unknown_viewport_mapping(layouts, reference_size):
    with pytest.raises(ValueError, match="视口"):
        generation.button_rect(
            layouts["act55side"]["chains"][0], reference_size=reference_size
        )


def test_real_studio_dump_regenerates_the_button_layout(tmp_path):
    root = Path(__file__).resolve().parents[2]
    script = root / ".agents/skills/mower-version-update/scripts/extract_shop_layout.py"
    spec = importlib.util.spec_from_file_location("shop_layout_extract", script)
    extractor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(extractor)
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/event_shop_act55side.json").read_text(
            "utf-8"
        )
    )
    asset_list = tmp_path / "assets.xml"
    asset_list.write_text(fixture["asset_list"], "utf-8")
    for relative, text in fixture["files"].items():
        output = tmp_path / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, "utf-8")
    chains = extractor.extract_chains(tmp_path, asset_list, fixture["container"])
    assert len(chains) == 2
    assert {chain[-2]["name"] for chain in chains} == {"kv_01_ui", "kv_02_ui"}
    assert len({chain[-1]["id"] for chain in chains}) == 2
    for chain in chains:
        assert generation.button_rect(chain) == pytest.approx(
            (1361.2812532, 205.0799474, 1561.2812532, 305.0799474)
        )


def test_parent_translation_and_scale_affect_click_rect(layouts):
    chain = layouts["act55side"]["chains"][0]
    chain[-2]["m_AnchoredPosition"] = {"x": -100, "y": -40}
    chain[-1]["m_LocalScale"] = {"x": 0.5, "y": 0.5, "z": 1}
    assert generation.button_rect(chain) == pytest.approx(
        (1311.2812532, 270.0799474, 1411.2812532, 320.0799474)
    )


def test_later_chapter_titles_survive_before_stage_rows_are_available():
    stages = {"TL-1": STAGES["TL-1"]}
    shop = generate(stages=stages)[0]
    assert shop["chapters"]["ex"] == "长冬初青"
    assert shop["chapters"]["s"] == "世纪之春"


def test_preloaded_chapter_uses_zone_window_before_stage_rows_arrive():
    windows = {
        "act55side_zone2": {"startTs": START + 600, "endTs": END},
        "act55side_zone3": {"startTs": START + 1200, "endTs": END},
    }
    (shop,) = generation.compile_activity_shops(
        ACTIVITY,
        zones=ZONES,
        zone_windows=windows,
        stages={"TL-1": STAGES["TL-1"]},
        now=START,
    )
    resource = runtime.ShopNavigation.model_validate(shop).model_dump(
        exclude_unset=True
    )
    assert resource["chapter_windows"] == {
        "ex": {"startTs": START + 600, "endTs": END},
        "s": {"startTs": START + 1200, "endTs": END},
    }
    assert runtime.shop_identity(resource) == ("act55side", START)
