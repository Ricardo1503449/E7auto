from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from e7auto.configuration.models import ConfigError
from e7auto.core.types import Point, Rect, Size
from e7auto.core.ports import GameClient
from e7auto.configuration.loader import load_config
from e7auto.core.domain import OverlayActivityStatus, RunState, RuntimeSnapshot, StopReason
from e7auto.logging.run import RunLogManager
from e7auto.configuration.models import LoggingConfig


def test_chaos_defeats_accumulate_independently_and_freeze_at_stop() -> None:
    initial = RuntimeSnapshot.chaos_run("first", 1)
    counted = initial.with_chaos_defeat().with_chaos_defeat().with_chaos_round()
    assert initial.defeats == 0
    assert counted.defeats == 2 and counted.rounds_completed == 1
    final = counted.finalized(StopReason.MANUAL_STOP)
    assert final.with_chaos_defeat() is final and final.defeats == 2
    assert RuntimeSnapshot.chaos_run("next", 1).defeats == 0
    with pytest.raises(ValueError):
        RuntimeSnapshot.penguins("other", 1).with_chaos_defeat()


def test_default_configuration_loads_after_completed_calibration() -> None:
    config = load_config(Path("config/internal.yaml"))

    assert config.game_clients == (GameClient("stove", "EpicSeven.exe"), GameClient("steam", "EpicSeven_Steam.exe"))
    assert config.rois["purchase_result"] == Rect(975, 210, 400, 300)
    assert config.template_paths["insufficient_funds"].name == "insufficient_funds.png"
    assert config.display.reference_mode == Size(3120, 2080)
    assert config.display.minimum_mode == Size(1920, 1080)
    assert config.display.client_width_fraction == 0.60


def test_calibration_complete_gate_still_fails_closed(tmp_path: Path) -> None:
    source = Path("config/internal.yaml").resolve()
    raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    raw["calibration_complete"] = False
    raw["template_manifests"] = {
        key: str((source.parent / value).resolve())
        for key, value in raw["template_manifests"].items()
    }
    partial = tmp_path / "internal.yaml"
    partial.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    with pytest.raises(ConfigError) as raised:
        load_config(partial)
    assert "calibration_complete" in str(raised.value)


def test_runtime_snapshot_is_immutable_and_freezes_after_final() -> None:
    initial = RuntimeSnapshot.initial("r1", (("wood", "木材"),), 20)
    counted = initial.with_incremented_target("wood").with_refresh_spent(10)
    final = counted.finalized(StopReason.BUDGET_COMPLETE)
    assert initial.targets[0].acquired == 0
    assert initial.refreshes_without_mandatory_target == 0
    assert initial.overlay_status is OverlayActivityStatus.STARTED
    assert final.targets[0].acquired == 1
    assert final.overlay_status is OverlayActivityStatus.COMPLETED
    assert final.with_incremented_target("wood") is final
    assert final.transitioned(RunState.SCANNING_TOP) is final


def test_complete_synthetic_configuration_loads(tmp_path: Path) -> None:
    template_keys = {
        "navigation_menu", "navigation_menu_notification", "navigation_tavern",
        "main_shop_icon",
        "shop_refresh_button",
        "shop_exit_icon",
        "refresh_confirm_prompt",
        "refresh_confirm_button",
        "confirm_button",
        "insufficient_funds",
        "purchased_button",
        "sky_stone_icon",
        "covenant_bookmark",
        "covenant_bookmark_confirm",
        "covenant_bookmark_purchased",
        "mystic_medal",
        "mystic_medal_confirm",
        "mystic_medal_purchased",
        "friendship_points",
        "friendship_points_confirm",
        "friendship_points_purchased",
        *(f"sky_stone_digit_{digit}" for digit in range(10)),
    }
    template_dir = tmp_path / "templates"
    template_dir.mkdir()
    for key in template_keys:
        (template_dir / f"{key}.bin").write_bytes(b"reference-template")
    rect = {"x": 0, "y": 0, "width": 10, "height": 10}
    raw = {
        "schema_version": 1,
        "calibration_complete": True,
        "game": {"executable_path": "Game.exe", "window_title": "Game", "baseline_client_size": {"width": 100, "height": 80}},
        "display": {
            "reference_mode": {"width": 3120, "height": 2080},
            "minimum_mode": {"width": 1920, "height": 1080},
            "client_width_fraction": 0.60,
        },
        "economy": {"refresh_cost": 3},
        "templates": {key: f"templates/{key}.bin" for key in template_keys},
        "startup_navigation": {key: {"roi": [0, 0, 10, 10], "threshold": .92,
                                      "structure_threshold": .8}
                               for key in ("navigation_menu", "navigation_menu_notification", "navigation_tavern")},
        "rois": {key: rect for key in ("left_icon_column", "shop_refresh_button", "shop_exit_icon", "refresh_confirm_prompt", "refresh_confirm_button", "inventory_list", "confirm_item", "confirm_button", "purchase_result", "sky_stone_icon", "sky_stone_digits")},
        "points": {
            key: {"x": 5, "y": 5}
            for key in (
                "shop_icon",
                "shop_exit_button",
                "main_screen_wake",
                "refresh_button",
                "refresh_confirm_button",
                "confirm_button",
            )
        },
        "targets": [
            {"id": "covenant_bookmark", "display_name": "圣约书签", "template": "covenant_bookmark", "confirm_template": "covenant_bookmark_confirm", "purchased_template": "covenant_bookmark_purchased"},
            {"id": "mystic_medal", "display_name": "神秘奖牌", "template": "mystic_medal", "confirm_template": "mystic_medal_confirm", "purchased_template": "mystic_medal_purchased"},
            {"id": "friendship_points", "display_name": "友情点数", "template": "friendship_points", "confirm_template": "friendship_points_confirm", "purchased_template": "friendship_points_purchased", "user_selectable": True},
        ],
        "slots": [
            {"id": "top-1", "screen": "top", "order": 0, "item_roi": rect, "buy_point": {"x": 5, "y": 5}},
            {"id": "bottom-1", "screen": "bottom", "order": 0, "item_roi": rect, "buy_point": {"x": 5, "y": 5}},
        ],
        "scroll": {
            "cursor_point": {"x": 5, "y": 5},
            "delta": -120,
            "repetitions": 1,
            "interval_ms": 100,
            "settle_ms": 800,
            "minimum_settle_ms": 200,
            "settle_poll_interval_ms": 100,
            "stable_observations": 2,
            "maximum_pairwise_shift_px": 1.0,
            "minimum_phase_response": 0.80,
            "downsample_factor": 4,
            "minimum_upward_shift_px": 300,
            "difference_threshold": 8,
            "minimum_changed_fraction": 0.30,
            "maximum_horizontal_shift_px": 4.0,
            "minimum_overlap_fraction": .50,
            "minimum_content_score": .75,
            "minimum_content_stddev": 8.0,
            "content_alignment_tolerance_px": 4.0,
            "minimum_content_rows": 2,
            "minimum_content_margin": .05,
        },
        "timing": {"poll_interval_ms": 10, "entry_timeout_ms": 10, "scan_timeout_ms": 10, "dialog_timeout_ms": 10, "purchase_result_timeout_ms": 10, "refresh_timeout_ms": 10, "stable_frames": 1},
        "refresh_strategy": {
            "batch_refreshes": [13, 13, 13, 10],
            "recovery_wait_seconds": [5, 180, 5],
        },
        "vision": {
            "default_confidence": 0.9,
            "anchor_confidence": 0.95,
            "digit_smoothing_sigma": 2.0,
            "entry_thresholds": {"shop": {"color": 0.93, "structure": 0.8}, "penguin": {"color": 0.96, "structure": 0.8}},
            "penguin_control_confidence": 0.96,
            "penguin_price_digit_confidence": 0.84,
            "penguin_price_digit_margin": 0.09,
            "purchased_button_padding": {"x": 18, "y": 16},
            "penguin_price_rect": {"x": 115, "y": 25, "width": 210, "height": 62},
            "sky_stone_digit_confidence": 0.8,
            "sky_stone_digit_margin": 0.08,
            "sky_stone_digits_offset": {"x": 1, "y": 2},
        },
        "overlay": {"offset": {"x": 1, "y": 2}},
        "logging": {"keep_days": 7, "keep_runs": 2},
    }
    raw["inventory_readiness"] = {"minimum_frames": 3, "minimum_stable_ms": 1, "difference_threshold": 8,
                                  "pixel_inset": {"x": 0, "y": 0},
                                  "maximum_row_changed_fraction": .02, "minimum_band_stddev": 5.0,
                                  "reward_overlay_roi": rect, "reward_overlay_confidence": .9,
                                  "reference_max_age_ms": 500}
    raw["rois"]["inventory_content"] = {**rect, "width": 5}
    raw["slots"][0]["item_roi"] = {"x": 0, "y": 0, "width": 5, "height": 4}
    raw["slots"][1]["item_roi"] = {"x": 0, "y": 0, "width": 5, "height": 4}
    raw["slots"].insert(1, {"id": "top-2", "screen": "top", "order": 1,
                            "item_roi": {"x": 0, "y": 5, "width": 5, "height": 4},
                            "buy_point": {"x": 5, "y": 5}})
    path = tmp_path / "internal.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    loaded = load_config(path)
    assert loaded.refresh_cost == 3
    assert loaded.game_clients == (GameClient("legacy", "Game.exe"),)
    assert loaded.sky_stone_digit_confidence == 0.8
    assert loaded.digit_smoothing_sigma == 2.0
    assert loaded.sky_stone_digit_margin == 0.08
    assert loaded.sky_stone_digits_offset == Point(1, 2)
    assert loaded.refresh_strategy.batch_refreshes == (13, 13, 13, 10)
    assert loaded.refresh_strategy.recovery_wait_seconds == (5, 180, 5)
    assert loaded.scroll.minimum_settle_ms == 200
    assert loaded.scroll.settle_poll_interval_ms == 100
    assert loaded.scroll.stable_observations == 2
    assert loaded.scroll.maximum_pairwise_shift_px == 1.0
    assert loaded.scroll.minimum_phase_response == 0.80
    assert loaded.scroll.downsample_factor == 4
    assert [target.target_id for target in loaded.targets] == [
        "covenant_bookmark",
        "mystic_medal",
        "friendship_points",
    ]
    assert loaded.slots[0].screen == "top"
