from __future__ import annotations
from pathlib import Path
from math import isfinite
from typing import Any, Literal
import yaml
from e7auto.core.types import Point, Rect, Size
from e7auto.resources.manifest import load_template_manifest
from e7auto.configuration.models import DisplayConfig, TargetConfig, SlotConfig, TimingConfig, RefreshStrategyConfig, ScrollConfig, LoggingConfig, EntryThresholds, InventoryReadinessConfig, AppConfig, ConfigError
from e7auto.configuration.schema import COMMON_TEMPLATE_KEYS, _REQUIRED_TEMPLATES, _REQUIRED_ROIS, PENGUIN_CONTROLS, _REQUIRED_POINTS, _EXPECTED_TARGET_POLICY
from e7auto.configuration.shop_layout import visible_shop_rows
from e7auto.configuration.schema import NAVIGATION_TEMPLATE_KEYS
from e7auto.configuration.navigation import load_startup_navigation
from e7auto.configuration.models import ClickRetryConfig
from e7auto.configuration.models import NetworkConfig, NetworkTargetConfig
from e7auto.configuration.schema import NETWORK_LOADING_TEMPLATE_KEYS, NETWORK_TEMPLATE_KEYS
from e7auto.configuration.game import load_game_clients


def _load_click_retry(root, errors):
    defaults = ClickRetryConfig()
    raw = root.get("click_retry")
    if raw is None and "click_retry" not in root:
        return defaults  # Older standalone configurations use the same bounded policy.
    raw = _mapping(raw, "click_retry", errors)
    names = ("interval_ms", "max_attempts", "minimum_timeout_ms")
    if set(raw) != set(names):
        errors.append("click_retry requires interval_ms, max_attempts and minimum_timeout_ms")
    policy = ClickRetryConfig(*(_positive_int(raw.get(name), "click_retry."+name, errors) for name in names))
    if policy.max_attempts > 2:
        errors.append("click_retry.max_attempts must not exceed 2")
    if policy.minimum_timeout_ms < policy.interval_ms * policy.max_attempts:
        errors.append("click_retry.minimum_timeout_ms must cover all attempt intervals")
    return policy

def _positive_int(value: Any, path: str, errors: list[str]) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        errors.append(f"{path} must be a positive integer")
        return 1
    return value


def _positive_fraction(value: Any, path: str, errors: list[str]) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 < float(value) <= 1
    ):
        errors.append(f"{path} must be in (0, 1]")
        return 1.0
    return float(value)


def _positive_number(value: Any, path: str, errors: list[str]) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or float(value) <= 0
    ):
        errors.append(f"{path} must be a positive number")
        return 1.0
    return float(value)


def _point(value: Any, path: str, errors: list[str]) -> Point:
    if not isinstance(value, dict) or not all(
        isinstance(value.get(k), int) and not isinstance(value.get(k), bool) for k in ("x", "y")
    ):
        errors.append(f"{path} must contain integer x and y")
        return Point(0, 0)
    return Point(value["x"], value["y"])


def _rect(value: Any, path: str, errors: list[str]) -> Rect:
    if not isinstance(value, dict) or not all(
        isinstance(value.get(k), int) and not isinstance(value.get(k), bool)
        for k in ("x", "y", "width", "height")
    ):
        errors.append(f"{path} must contain integer x, y, width, and height")
        return Rect(0, 0, 1, 1)
    width = _positive_int(value["width"], f"{path}.width", errors)
    height = _positive_int(value["height"], f"{path}.height", errors)
    return Rect(value["x"], value["y"], width, height)


def _size(value: Any, path: str, errors: list[str]) -> Size:
    raw = _mapping(value, path, errors)
    return Size(
        _positive_int(raw.get("width"), f"{path}.width", errors),
        _positive_int(raw.get("height"), f"{path}.height", errors),
    )


def _mapping(value: Any, path: str, errors: list[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        errors.append(f"{path} must be a mapping")
        return {}
    return value


def _load_game(root, errors):
    game = _mapping(root.get("game"), "game", errors)
    clients = load_game_clients(game, errors)
    window_title = game.get("window_title")
    if not isinstance(window_title, str) or not window_title.strip():
        errors.append("game.window_title is required")
        window_title = ""
    baseline_size = _size(game.get("baseline_client_size"), "game.baseline_client_size", errors)
    display_raw = _mapping(root.get("display"), "display", errors)
    display = DisplayConfig(
        reference_mode=_size(display_raw.get("reference_mode"), "display.reference_mode", errors),
        minimum_mode=_size(display_raw.get("minimum_mode"), "display.minimum_mode", errors),
        client_width_fraction=_positive_fraction(
            display_raw.get("client_width_fraction"),
            "display.client_width_fraction",
            errors,
        ),
    )
    expected_display = DisplayConfig(Size(3120, 2080), Size(1920, 1080), 0.60)
    if display != expected_display:
        errors.append(
            "display must use reference_mode 3120x2080, minimum_mode 1920x1080, "
            "and client_width_fraction 0.60"
        )
    return clients, window_title, baseline_size, display


def _load_templates(root, source_path, baseline_size, template_profile, errors):
    catalogs_raw = root.get("template_manifests")
    template_raw = _mapping(root.get("templates", {}), "templates", errors)
    common_keys = (NETWORK_TEMPLATE_KEYS | NAVIGATION_TEMPLATE_KEYS
                   if template_profile == "chaos" else COMMON_TEMPLATE_KEYS)
    template_paths: dict[str, Path] = {}
    template_manifest_paths: dict[str, Path] = {}
    template_sizes: dict[str, tuple[int, int]] = {}
    if catalogs_raw is not None:
        if template_raw:
            errors.append("templates and template_manifests cannot both register filenames")
        catalogs = _mapping(catalogs_raw, "template_manifests", errors)
        for profile in ("common", "shop", "penguin"):
            value = catalogs.get(profile)
            if not isinstance(value, str) or not value:
                errors.append(f"template_manifests.{profile} is required")
                continue
            template_manifest_paths[profile] = (source_path.parent / value).resolve()
        if template_profile in {"chaos", "blacksmith"}:
            value = catalogs.get(template_profile)
            if not isinstance(value, str) or not value:
                errors.append(f"template_manifests.{template_profile} is required")
            else:
                template_manifest_paths[template_profile] = (source_path.parent / value).resolve()
        for profile in (("common", "shop") if template_profile == "shop" else ("common",)):
            if profile not in template_manifest_paths:
                continue
            try:
                registered, sizes = load_template_manifest(
                    template_manifest_paths[profile], (baseline_size.width, baseline_size.height),
                    keys=common_keys if profile == "common" else None,
                )
                if template_paths.keys() & registered.keys():
                    errors.append(f"duplicate template keys in {profile} manifest")
                template_paths.update(registered)
                template_sizes.update(sizes)
            except ValueError as exc:
                errors.append(str(exc))
    required_templates = common_keys if template_profile in {"chaos", "blacksmith", "penguin"} else _REQUIRED_TEMPLATES
    if catalogs_raw is not None:
        required_templates = set(required_templates) | NETWORK_TEMPLATE_KEYS
    selected_templates = required_templates if template_profile != "shop" else set(template_raw)
    for key in sorted((required_templates | selected_templates) if catalogs_raw is None else ()):
        value = template_raw.get(key)
        if not isinstance(value, str) or not value.strip():
            if key in required_templates:
                errors.append(f"templates.{key} is required")
            continue
        candidate = (source_path.parent / value).resolve()
        if not candidate.is_file():
            errors.append(f"templates.{key} does not exist: {candidate}")
        template_paths[key] = candidate
    for key in sorted(required_templates - template_paths.keys()):
        errors.append(f"templates.{key} is required")
    return template_paths, template_manifest_paths, template_sizes


def _load_coordinates(root, template_profile, errors):
    roi_raw = _mapping(root.get("rois"), "rois", errors)
    rois: dict[str, Rect] = {}
    required_rois = _REQUIRED_ROIS | (
        {f"penguin_{name}" for name in PENGUIN_CONTROLS if name != "sanctuary_entry"}
        if template_profile == "penguin" else set()
    )
    for key in sorted(required_rois | set(roi_raw)):
        if roi_raw.get(key) is None:
            if key in required_rois:
                errors.append(f"rois.{key} is required")
            continue
        rois[key] = _rect(roi_raw[key], f"rois.{key}", errors)

    points_raw = _mapping(root.get("points"), "points", errors)
    points: dict[str, Point] = {}
    for key in sorted(_REQUIRED_POINTS | set(points_raw)):
        if points_raw.get(key) is None:
            if key in _REQUIRED_POINTS:
                errors.append(f"points.{key} is required")
            continue
        points[key] = _point(points_raw[key], f"points.{key}", errors)
    return rois, points


def _load_inventory(root, template_paths, template_profile, errors):
    target_templates = (
        {name + suffix for name in _EXPECTED_TARGET_POLICY for suffix in ("", "_confirm", "_purchased")}
        if template_profile != "shop" else template_paths
    )
    targets_raw = root.get("targets")
    targets: list[TargetConfig] = []
    if not isinstance(targets_raw, list) or not targets_raw:
        errors.append("targets must contain at least one calibrated target")
    else:
        for index, item in enumerate(targets_raw):
            item = _mapping(item, f"targets[{index}]", errors)
            target_id = item.get("id")
            display_name = item.get("display_name")
            template = item.get("template")
            confirm_template = item.get("confirm_template")
            purchased_template = item.get("purchased_template")
            user_selectable = item.get("user_selectable", False)
            if not isinstance(target_id, str) or not target_id:
                errors.append(f"targets[{index}].id is required")
                target_id = f"invalid-{index}"
            if not isinstance(display_name, str) or not display_name:
                errors.append(f"targets[{index}].display_name is required")
                display_name = target_id
            if not isinstance(template, str) or template not in target_templates:
                errors.append(f"targets[{index}].template must reference a loaded template")
                template = ""
            if not isinstance(confirm_template, str) or confirm_template not in target_templates:
                errors.append(
                    f"targets[{index}].confirm_template must reference a loaded template"
                )
                confirm_template = ""
            if not isinstance(purchased_template, str) or purchased_template not in target_templates:
                errors.append(
                    f"targets[{index}].purchased_template must reference a loaded template"
                )
                purchased_template = ""
            if not isinstance(user_selectable, bool):
                errors.append(f"targets[{index}].user_selectable must be a boolean")
                user_selectable = False
            targets.append(
                TargetConfig(
                    target_id,
                    display_name,
                    template,
                    confirm_template,
                    purchased_template,
                    user_selectable,
                )
            )

    slots_raw = root.get("slots")
    slots: list[SlotConfig] = []
    if not isinstance(slots_raw, list) or not slots_raw:
        errors.append("slots must contain at least one calibrated slot")
    else:
        for index, item in enumerate(slots_raw):
            item = _mapping(item, f"slots[{index}]", errors)
            slot_id = item.get("id")
            screen = item.get("screen")
            order = item.get("order")
            if not isinstance(slot_id, str) or not slot_id:
                errors.append(f"slots[{index}].id is required")
                slot_id = f"invalid-{index}"
            if screen not in {"top", "bottom"}:
                errors.append(f"slots[{index}].screen must be 'top' or 'bottom'")
                screen = "top"
            if not isinstance(order, int) or isinstance(order, bool) or order < 0:
                errors.append(f"slots[{index}].order must be a non-negative integer")
                order = index
            slots.append(
                SlotConfig(
                    slot_id,
                    screen,
                    order,
                    _rect(item.get("item_roi"), f"slots[{index}].item_roi", errors),
                    _point(item.get("buy_point"), f"slots[{index}].buy_point", errors),
                )
            )
    return targets, slots


def _load_scroll(root, errors):
    scroll_raw = _mapping(root.get("scroll"), "scroll", errors)
    scroll = ScrollConfig(
        _point(scroll_raw.get("cursor_point"), "scroll.cursor_point", errors),
        scroll_raw.get("delta") if isinstance(scroll_raw.get("delta"), int) else 0,
        _positive_int(scroll_raw.get("repetitions"), "scroll.repetitions", errors),
        _positive_int(scroll_raw.get("interval_ms"), "scroll.interval_ms", errors),
        _positive_int(scroll_raw.get("settle_ms"), "scroll.settle_ms", errors),
        _positive_int(
            scroll_raw.get("minimum_settle_ms"),
            "scroll.minimum_settle_ms",
            errors,
        ),
        _positive_int(
            scroll_raw.get("settle_poll_interval_ms"),
            "scroll.settle_poll_interval_ms",
            errors,
        ),
        _positive_int(
            scroll_raw.get("stable_observations"),
            "scroll.stable_observations",
            errors,
        ),
        _positive_number(
            scroll_raw.get("maximum_pairwise_shift_px"),
            "scroll.maximum_pairwise_shift_px",
            errors,
        ),
        _positive_fraction(
            scroll_raw.get("minimum_phase_response"),
            "scroll.minimum_phase_response",
            errors,
        ),
        _positive_int(
            scroll_raw.get("downsample_factor"),
            "scroll.downsample_factor",
            errors,
        ),
        _positive_int(
            scroll_raw.get("minimum_upward_shift_px"),
            "scroll.minimum_upward_shift_px",
            errors,
        ),
        _positive_int(
            scroll_raw.get("difference_threshold"),
            "scroll.difference_threshold",
            errors,
        ),
        _positive_fraction(
            scroll_raw.get("minimum_changed_fraction"),
            "scroll.minimum_changed_fraction",
            errors,
        ),
        _positive_number(scroll_raw.get("maximum_horizontal_shift_px"), "scroll.maximum_horizontal_shift_px", errors),
        _positive_fraction(scroll_raw.get("minimum_overlap_fraction"), "scroll.minimum_overlap_fraction", errors),
        _positive_fraction(scroll_raw.get("minimum_content_score"), "scroll.minimum_content_score", errors),
        _positive_number(scroll_raw.get("minimum_content_stddev"), "scroll.minimum_content_stddev", errors),
        _positive_number(scroll_raw.get("content_alignment_tolerance_px"), "scroll.content_alignment_tolerance_px", errors),
        _positive_int(scroll_raw.get("minimum_content_rows"), "scroll.minimum_content_rows", errors),
        _positive_fraction(scroll_raw.get("minimum_content_margin"), "scroll.minimum_content_margin", errors),
    )
    if scroll.delta == 0:
        errors.append("scroll.delta must be a non-zero integer")
    if scroll.minimum_content_rows < 2:
        errors.append("scroll.minimum_content_rows must require at least two independent rows")
    if isinstance(scroll_raw.get("delta"), bool):
        errors.append("scroll.delta must not be a boolean")
    if scroll.minimum_settle_ms >= scroll.settle_ms:
        errors.append("scroll.minimum_settle_ms must be less than scroll.settle_ms")
    if scroll.minimum_settle_ms + scroll.stable_observations * scroll.settle_poll_interval_ms > scroll.settle_ms:
        errors.append("scroll stable observations must fit within settle_ms")
    for name in ("maximum_horizontal_shift_px", "minimum_content_stddev", "content_alignment_tolerance_px"):
        if not isfinite(getattr(scroll, name)):
            errors.append(f"scroll.{name} must be finite")
    if scroll.content_alignment_tolerance_px >= scroll.minimum_upward_shift_px:
        errors.append("scroll.content_alignment_tolerance_px must be less than minimum_upward_shift_px")
    if scroll.settle_poll_interval_ms > scroll.settle_ms - scroll.minimum_settle_ms:
        errors.append(
            "scroll.settle_poll_interval_ms must fit between minimum_settle_ms and settle_ms"
        )
    if scroll.maximum_pairwise_shift_px >= scroll.minimum_upward_shift_px:
        errors.append(
            "scroll.maximum_pairwise_shift_px must be less than minimum_upward_shift_px"
        )
    return scroll


def _load_inventory_readiness(root, baseline, errors):
    raw = _mapping(root.get("inventory_readiness"), "inventory_readiness", errors)
    prefix = "inventory_readiness."
    settings = InventoryReadinessConfig(
        _positive_int(raw.get("minimum_frames"), prefix + "minimum_frames", errors),
        _positive_int(raw.get("minimum_stable_ms"), prefix + "minimum_stable_ms", errors),
        _positive_int(raw.get("difference_threshold"), prefix + "difference_threshold", errors),
        _positive_fraction(raw.get("maximum_row_changed_fraction"), prefix + "maximum_row_changed_fraction", errors),
        _point(raw.get("pixel_inset"), prefix + "pixel_inset", errors),
        _positive_number(raw.get("minimum_band_stddev"), prefix + "minimum_band_stddev", errors),
        _rect(raw.get("reward_overlay_roi"), prefix + "reward_overlay_roi", errors),
        _positive_fraction(raw.get("reward_overlay_confidence"), prefix + "reward_overlay_confidence", errors),
        _positive_int(raw.get("reference_max_age_ms"), prefix + "reference_max_age_ms", errors),
    )
    roi = settings.reward_overlay_roi
    if settings.minimum_frames < 3:
        errors.append(prefix + "minimum_frames must require at least three fresh frames")
    if roi.x < 0 or roi.y < 0 or roi.right > baseline.width or roi.bottom > baseline.height:
        errors.append(prefix + "reward_overlay_roi must fit inside the baseline client")
    if not isfinite(settings.minimum_band_stddev):
        errors.append(prefix + "minimum_band_stddev must be finite")
    if settings.difference_threshold >= 255:
        errors.append(prefix + "difference_threshold must be less than 255")
    if settings.maximum_row_changed_fraction >= 1:
        errors.append(prefix + "maximum_row_changed_fraction must be less than 1")
    return settings


def _load_timing(root, errors):
    timing_raw = _mapping(root.get("timing"), "timing", errors)
    timing = TimingConfig(
        *(
            _positive_int(timing_raw.get(name), f"timing.{name}", errors)
            for name in (
                "poll_interval_ms",
                "entry_timeout_ms",
                "scan_timeout_ms",
                "dialog_timeout_ms",
                "purchase_result_timeout_ms",
                "refresh_timeout_ms",
                "stable_frames",
            )
        ),
        capture_frame_timeout_ms=_positive_int(
            timing_raw.get("capture_frame_timeout_ms", 1000),
            "timing.capture_frame_timeout_ms", errors,
        ),
        **{
            name: _positive_int(timing_raw.get(name, default), f"timing.{name}", errors)
            for name, default in (
                ("capture_recovery_timeout_ms", 3000),
                ("capture_rebuild_cooldown_ms", 60000),
                ("capture_rebuild_window_ms", 600000),
                ("capture_rebuild_max_attempts", 3),
                ("drag_end_hold_ms", 200),
            )
        },
    )
    return timing


def _load_refresh_strategy(root, errors):
    strategy_raw = _mapping(root.get("refresh_strategy"), "refresh_strategy", errors)

    def positive_integer_tuple(name: str, length: int) -> tuple[int, ...]:
        raw = strategy_raw.get(name)
        if not isinstance(raw, list) or len(raw) != length:
            errors.append(f"refresh_strategy.{name} must contain exactly {length} integers")
            return tuple(1 for _ in range(length))
        return tuple(
            _positive_int(value, f"refresh_strategy.{name}[{index}]", errors)
            for index, value in enumerate(raw)
        )

    refresh_strategy = RefreshStrategyConfig(
        positive_integer_tuple("batch_refreshes", 4),  # type: ignore[arg-type]
        positive_integer_tuple("recovery_wait_seconds", 3),  # type: ignore[arg-type]
    )
    expected_refresh_strategy = RefreshStrategyConfig((13, 13, 13, 10), (5, 180, 5))
    if refresh_strategy != expected_refresh_strategy:
        errors.append(
            "refresh_strategy must use batch_refreshes [13, 13, 13, 10] "
            "and recovery_wait_seconds [5, 180, 5]"
        )
    return refresh_strategy


def _load_vision(root, errors):
    vision_raw = _mapping(root.get("vision"), "vision", errors)
    default_confidence = vision_raw.get("default_confidence")
    anchor_confidence = vision_raw.get("anchor_confidence")
    digit_smoothing_sigma = vision_raw.get("digit_smoothing_sigma")
    if (isinstance(digit_smoothing_sigma, bool)
            or not isinstance(digit_smoothing_sigma, (int, float))
            or not 0 < digit_smoothing_sigma <= 4):
        errors.append("vision.digit_smoothing_sigma must be in (0, 4]")
        digit_smoothing_sigma = 2.0
    entry_raw = _mapping(vision_raw.get("entry_thresholds"), "vision.entry_thresholds", errors)
    entry_thresholds: dict[str, EntryThresholds] = {}
    for feature in ("shop", "penguin"):
        values = _mapping(entry_raw.get(feature), f"vision.entry_thresholds.{feature}", errors)
        parsed = {}
        for name in ("color", "structure"):
            value = values.get(name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 1:
                errors.append(f"vision.entry_thresholds.{feature}.{name} must be in (0, 1]")
                value = 1.0
            parsed[name] = float(value)
        entry_thresholds[feature] = EntryThresholds(**parsed)
    penguin_control_confidence = vision_raw.get("penguin_control_confidence")
    if (isinstance(penguin_control_confidence, bool)
            or not isinstance(penguin_control_confidence, (int, float))
            or not 0 < penguin_control_confidence <= 1):
        errors.append("vision.penguin_control_confidence must be in (0, 1]")
        penguin_control_confidence = 1.0
    sky_stone_digit_confidence = vision_raw.get("sky_stone_digit_confidence")
    sky_stone_digit_margin = vision_raw.get("sky_stone_digit_margin")
    penguin_price_digit_confidence = vision_raw.get("penguin_price_digit_confidence")
    penguin_price_digit_margin = vision_raw.get("penguin_price_digit_margin")
    purchased_button_padding = _point(
        vision_raw.get("purchased_button_padding"), "vision.purchased_button_padding", errors,
    )
    if purchased_button_padding.x < 0 or purchased_button_padding.y < 0:
        errors.append("vision.purchased_button_padding must be non-negative")
    penguin_price_rect = _rect(
        vision_raw.get("penguin_price_rect"), "vision.penguin_price_rect", errors,
    )
    if penguin_price_rect.x < 0 or penguin_price_rect.y < 0:
        errors.append("vision.penguin_price_rect offsets must be non-negative")
    sky_stone_digits_offset = _point(
        vision_raw.get("sky_stone_digits_offset"),
        "vision.sky_stone_digits_offset",
        errors,
    )
    for name, value in (
        ("default_confidence", default_confidence),
        ("anchor_confidence", anchor_confidence),
        ("sky_stone_digit_confidence", sky_stone_digit_confidence),
        ("sky_stone_digit_margin", sky_stone_digit_margin),
        ("penguin_price_digit_confidence", penguin_price_digit_confidence),
        ("penguin_price_digit_margin", penguin_price_digit_margin),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < float(value) <= 1:
            errors.append(f"vision.{name} must be in (0, 1]")
    default_confidence = float(default_confidence) if isinstance(default_confidence, (int, float)) else 1.0
    anchor_confidence = float(anchor_confidence) if isinstance(anchor_confidence, (int, float)) else 1.0
    sky_stone_digit_confidence = (
        float(sky_stone_digit_confidence)
        if isinstance(sky_stone_digit_confidence, (int, float))
        else 1.0
    )
    sky_stone_digit_margin = (
        float(sky_stone_digit_margin)
        if isinstance(sky_stone_digit_margin, (int, float))
        else 1.0
    )
    return default_confidence, anchor_confidence, entry_thresholds, penguin_control_confidence, penguin_price_digit_confidence, penguin_price_digit_margin, purchased_button_padding, penguin_price_rect, sky_stone_digit_confidence, sky_stone_digit_margin, sky_stone_digits_offset, float(digit_smoothing_sigma)


def _load_penguin_control_thresholds(raw, errors):
    values = _mapping(raw.get('penguin_control_thresholds', {}),
                      'vision.penguin_control_thresholds', errors)
    allowed = {f'penguin_{name}' for name in PENGUIN_CONTROLS
               if name not in {'sanctuary_entry', 'penguin_buy_5100'}}
    result = {}
    for key, value in values.items():
        prefix = f'vision.penguin_control_thresholds.{key}'
        if key not in allowed:
            errors.append(prefix + ' is not a supported penguin control')
        else:
            result[key] = _positive_fraction(value, prefix, errors)
    return result


def _load_template_structure_thresholds(raw, errors):
    """Explicit per-template gates; null retains color-only matching."""
    values = _mapping(raw.get('template_structure_thresholds', {}),
                      'vision.template_structure_thresholds', errors)
    allowed = (_REQUIRED_TEMPLATES - NAVIGATION_TEMPLATE_KEYS - {'main_shop_icon'}
               - {key for key in COMMON_TEMPLATE_KEYS if key.startswith('sky_stone_digit_')})
    allowed -= NETWORK_TEMPLATE_KEYS
    allowed |= {f'penguin_{name}' for name in PENGUIN_CONTROLS if name != 'sanctuary_entry'}
    allowed |= {key + suffix for key in _EXPECTED_TARGET_POLICY for suffix in ('', '_confirm', '_purchased')}
    result = {}
    for key, value in values.items():
        prefix = f'vision.template_structure_thresholds.{key}'
        if key not in allowed:
            errors.append(prefix + ' is not a supported single-gate template')
        elif value is None:
            result[key] = None
        elif type(value) not in (float, int) or not isfinite(value) or not 0 < value <= 1:
            errors.append(prefix + ' must be null or in (0, 1]')
        else:
            result[key] = float(value)
    return result


def _validate_geometry(baseline_size, rois, points, template_sizes, slots, scroll, purchased_button_padding, errors):
    def point_in_client(point: Point) -> bool:
        return 0 <= point.x < baseline_size.width and 0 <= point.y < baseline_size.height

    def rect_in_client(rect: Rect) -> bool:
        return (
            rect.x >= 0
            and rect.y >= 0
            and rect.right <= baseline_size.width
            and rect.bottom <= baseline_size.height
        )

    for key, roi in rois.items():
        if not rect_in_client(roi):
            errors.append(f"rois.{key} must fit inside the baseline client")
    for key, (width, height) in template_sizes.items():
        roi_key = "left_icon_column" if key == "main_shop_icon" else key
        roi = rois.get(roi_key)
        if roi is not None and (roi.width < width or roi.height < height):
            errors.append(f"rois.{roi_key} must contain the complete {key} template")
    for key, point in points.items():
        if not point_in_client(point):
            errors.append(f"points.{key} must fit inside the baseline client")
    for index, slot in enumerate(slots):
        if not rect_in_client(slot.item_roi):
            errors.append(f"slots[{index}].item_roi must fit inside the baseline client")
        if not point_in_client(slot.buy_point):
            errors.append(f"slots[{index}].buy_point must fit inside the baseline client")
        if "purchased_button" in template_sizes:
            width, height = template_sizes["purchased_button"]
            width += 2 * purchased_button_padding.x
            height += 2 * purchased_button_padding.y
            button_roi = Rect(slot.buy_point.x - width // 2, slot.buy_point.y - height // 2, width, height)
            if not rect_in_client(button_roi):
                errors.append(f"vision.purchased_button_padding makes slots[{index}] button search exceed the client")
    if not point_in_client(scroll.cursor_point):
        errors.append("scroll.cursor_point must fit inside the baseline client")
    inventory_roi = rois.get("inventory_list")
    content_roi = rois.get("inventory_content")
    if content_roi is not None:
        try:
            visible_shop_rows(tuple(slots), content_roi, "top")
            visible_shop_rows(tuple(slots), content_roi, "bottom")
        except ValueError as exc:
            errors.append(f"slots.viewport_layout: {exc}")
    top_slots = sorted((slot for slot in slots if slot.screen == "top"), key=lambda slot: slot.item_roi.y)
    if len(top_slots) < scroll.minimum_content_rows:
        errors.append("slots must provide scroll.minimum_content_rows top rows")
    for index, slot in enumerate(top_slots):
        item = slot.item_roi
        if content_roi is not None and not (
            content_roi.x <= item.x < item.right <= content_roi.right
            and content_roi.y <= item.y < item.bottom <= content_roi.bottom
        ):
            errors.append(f"slots.{slot.slot_id}.item_roi must fit inside rois.inventory_content")
        if index and top_slots[index - 1].item_roi.bottom > item.y:
            errors.append("top slot item_roi rows must not overlap vertically")
    if content_roi is not None and inventory_roi is not None and not (
        inventory_roi.x <= content_roi.x < content_roi.right <= inventory_roi.right
        and inventory_roi.y <= content_roi.y < content_roi.bottom <= inventory_roi.bottom
        and content_roi.width < inventory_roi.width
    ):
        errors.append("rois.inventory_content must be narrower than and contained in rois.inventory_list")
    if inventory_roi is not None and not (
        inventory_roi.x <= scroll.cursor_point.x < inventory_roi.right
        and inventory_roi.y <= scroll.cursor_point.y < inventory_roi.bottom
    ):
        errors.append("scroll.cursor_point must be inside rois.inventory_list")


def _validate_inventory(targets, slots, errors):
    target_ids = [target.target_id for target in targets]
    if len(set(target_ids)) != len(target_ids):
        errors.append("target ids must be unique")
    actual_target_policy = {
        target.target_id: target.user_selectable for target in targets
    }
    if actual_target_policy != _EXPECTED_TARGET_POLICY:
        errors.append(
            "targets must be exactly covenant_bookmark and mystic_medal as mandatory, "
            "plus friendship_points as user-selectable"
        )
    slot_ids = [slot.slot_id for slot in slots]
    slot_orders = [(slot.screen, slot.order) for slot in slots]
    if len(set(slot_ids)) != len(slot_ids):
        errors.append("slot ids must be unique")
    if len(set(slot_orders)) != len(slot_orders):
        errors.append("slot order must be unique within each screen")
    if slots and {slot.screen for slot in slots} != {"top", "bottom"}:
        errors.append("slots must include calibrated entries for both top and bottom screens")


def _load_network(root, baseline_size, template_sizes, errors):
    # Small standalone configurations without catalog resources remain readable.
    if "network" not in root and "template_manifests" not in root:
        return None
    raw = _mapping(root.get("network"), "network", errors)
    if set(raw) != {"loading", "error", "retry", "clear_frames", "clear_ms"}:
        errors.append("network requires loading, error, retry, clear_frames and clear_ms")

    def target(name, required_keys):
        prefix = "network." + name
        item = _mapping(raw.get(name), prefix, errors)
        if set(item) != {"templates", "roi", "color", "structure"}:
            errors.append(prefix + " requires templates, roi, color and structure")
        keys = item.get("templates")
        if (not isinstance(keys, list) or any(not isinstance(key, str) for key in keys)
                or len(keys) != len(required_keys) or set(keys) != set(required_keys)):
            errors.append(prefix + ".templates must contain exactly its registered network keys")
            keys = list(required_keys)
        region = _rect(item.get("roi"), prefix + ".roi", errors)
        if (region.x < 0 or region.y < 0 or region.right > baseline_size.width
                or region.bottom > baseline_size.height):
            errors.append(prefix + ".roi must fit inside the baseline client")
        for key in keys:
            if key in template_sizes:
                width, height = template_sizes[key]
                if width > region.width or height > region.height:
                    errors.append(prefix + ".roi must contain the complete " + key + " template")
        color = _positive_fraction(item.get("color"), prefix + ".color", errors)
        structure = item.get("structure")
        if structure is not None or name == "loading":
            structure = _positive_fraction(structure, prefix + ".structure", errors)
        return NetworkTargetConfig(tuple(keys), region, color, structure)

    loading = target("loading", NETWORK_LOADING_TEMPLATE_KEYS)
    error = target("error", ("network_connection_abnormal",))
    retry = target("retry", ("network_retry",))
    clear_frames = _positive_int(raw.get("clear_frames"), "network.clear_frames", errors)
    clear_ms = _positive_int(raw.get("clear_ms"), "network.clear_ms", errors)
    if clear_frames < 3 or clear_ms < 300:
        errors.append("network clear confirmation requires at least 3 frames and 300ms")
    return NetworkConfig(loading, error, retry, clear_frames, clear_ms)


def load_config(
    path: str | Path, *, template_profile: Literal["shop", "penguin", "chaos", "blacksmith"] = "shop"
) -> AppConfig:
    if template_profile not in {"shop", "penguin", "chaos", "blacksmith"}:
        raise ConfigError([f"unknown template profile: {template_profile}"])
    source_path = Path(path).resolve()
    errors: list[str] = []
    try:
        raw = yaml.safe_load(source_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError([f"cannot read configuration: {exc}"]) from exc
    root = _mapping(raw, "root", errors)
    if root.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if root.get("calibration_complete") is not True:
        errors.append("calibration_complete must be true after real-machine calibration")

    (
        game_clients,
        window_title,
        baseline_size,
        display,
    ) = _load_game(root, errors)

    economy = _mapping(root.get("economy"), "economy", errors)
    refresh_cost = _positive_int(economy.get("refresh_cost"), "economy.refresh_cost", errors)
    if refresh_cost != 3:
        errors.append("economy.refresh_cost must be the confirmed fixed value 3")

    # Production features use the same catalog loader. Explicit path registries
    # remain supported for small standalone/synthetic configurations.
    template_paths, template_manifest_paths, template_sizes = _load_templates(root, source_path, baseline_size, template_profile, errors)
    startup_navigation = load_startup_navigation(root, baseline_size, template_sizes, errors)
    network = _load_network(root, baseline_size, template_sizes, errors)

    rois, points = _load_coordinates(root, template_profile, errors)

    # Keep validating the shared configuration structure, but penguin startup
    # must not read or require the shop's image files.
    targets, slots = _load_inventory(root, template_paths, template_profile, errors)

    scroll = _load_scroll(root, errors)

    timing = _load_timing(root, errors)
    click_retry = _load_click_retry(root, errors)
    inventory_readiness = _load_inventory_readiness(root, baseline_size, errors)
    inset = inventory_readiness.pixel_inset
    if (inset.x < 0 or inset.y < 0
            or any(slot.item_roi.width <= 2 * inset.x or slot.item_roi.height <= 2 * inset.y for slot in slots)):
        errors.append("inventory_readiness.pixel_inset must leave a nonempty interior in every slot")
    if inventory_readiness.minimum_stable_ms >= min(timing.scan_timeout_ms, scroll.settle_ms):
        errors.append("inventory_readiness.minimum_stable_ms must fit inside scan and scroll timeouts")
    if scroll.minimum_settle_ms + (inventory_readiness.minimum_frames - 1) * scroll.settle_poll_interval_ms > scroll.settle_ms:
        errors.append("inventory_readiness.minimum_frames must fit inside the scroll timeout")

    refresh_strategy = _load_refresh_strategy(root, errors)

    (
        default_confidence,
        anchor_confidence,
        entry_thresholds,
        penguin_control_confidence,
        penguin_price_digit_confidence,
        penguin_price_digit_margin,
        purchased_button_padding,
        penguin_price_rect,
        sky_stone_digit_confidence,
        sky_stone_digit_margin,
        sky_stone_digits_offset,
        digit_smoothing_sigma,
    ) = _load_vision(root, errors)

    vision_mapping = root.get("vision") if isinstance(root.get("vision"), dict) else {}
    template_structure_thresholds = _load_template_structure_thresholds(vision_mapping, errors)
    shop_default_confidence = _positive_fraction(
        vision_mapping.get('shop_default_confidence', default_confidence),
        'vision.shop_default_confidence', errors)
    purchased_button_confidence = _positive_fraction(
        vision_mapping.get('purchased_button_confidence', anchor_confidence),
        'vision.purchased_button_confidence', errors)
    confirm_button_confidence = _positive_fraction(
        vision_mapping.get('confirm_button_confidence', anchor_confidence),
        'vision.confirm_button_confidence', errors)
    penguin_control_thresholds = _load_penguin_control_thresholds(vision_mapping, errors)
    penguin_purchase_body_confidence = _positive_fraction(
        vision_mapping.get('penguin_purchase_body_confidence', penguin_control_confidence),
        'vision.penguin_purchase_body_confidence', errors)
    candidate_cache_mib = _positive_int(vision_mapping.get("candidate_cache_mib", 64),
                                        "vision.candidate_cache_mib", errors)
    overlay_raw = _mapping(root.get("overlay"), "overlay", errors)
    overlay_offset = _point(overlay_raw.get("offset"), "overlay.offset", errors)

    logging_raw = _mapping(root.get("logging"), "logging", errors)
    defaults = LoggingConfig()
    logging_config = LoggingConfig(
        **{
            name: _positive_int(logging_raw.get(name, getattr(defaults, name)), f"logging.{name}", errors)
            for name in ("keep_days", "keep_runs", "max_file_mb", "backup_count", "max_total_mb")
        }
    )

    _validate_geometry(baseline_size, rois, points, template_sizes, slots, scroll, purchased_button_padding, errors)

    _validate_inventory(targets, slots, errors)

    if errors:
        raise ConfigError(errors)
    return AppConfig(
        source_path=source_path,
        game_clients=game_clients,
        window_title=window_title,
        baseline_client_size=baseline_size,
        display=display,
        refresh_cost=refresh_cost,
        template_paths=template_paths,
        rois=rois,
        points=points,
        targets=tuple(targets),
        slots=tuple(sorted(slots, key=lambda item: item.order)),
        scroll=scroll,
        inventory_readiness=inventory_readiness,
        timing=timing,
        refresh_strategy=refresh_strategy,
        default_confidence=default_confidence,
        anchor_confidence=anchor_confidence,
        digit_smoothing_sigma=digit_smoothing_sigma,
        entry_thresholds=entry_thresholds,
        penguin_control_confidence=float(penguin_control_confidence),
        penguin_price_digit_confidence=float(penguin_price_digit_confidence),
        penguin_price_digit_margin=float(penguin_price_digit_margin),
        purchased_button_padding=purchased_button_padding,
        penguin_price_rect=penguin_price_rect,
        sky_stone_digit_confidence=sky_stone_digit_confidence,
        sky_stone_digit_margin=sky_stone_digit_margin,
        sky_stone_digits_offset=sky_stone_digits_offset,
        overlay_offset=overlay_offset,
        logging=logging_config,
        template_manifest_paths=template_manifest_paths,
        network=network,
        candidate_cache_mib=candidate_cache_mib,
        startup_navigation=startup_navigation,
        click_retry=click_retry,
        template_structure_thresholds=template_structure_thresholds,
        purchased_button_confidence=purchased_button_confidence,
        confirm_button_confidence=confirm_button_confidence,
        shop_default_confidence=shop_default_confidence,
        penguin_control_thresholds=penguin_control_thresholds,
        penguin_purchase_body_confidence=penguin_purchase_body_confidence,
    )
