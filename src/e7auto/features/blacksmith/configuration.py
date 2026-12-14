"""Load only the registered blacksmith controls and their runtime bindings."""
from __future__ import annotations

from dataclasses import dataclass, fields
from math import isfinite

import yaml

from e7auto.configuration.daily_reset import DailyResetSettings, load_daily_reset
from e7auto.configuration.models import AppConfig, ConfigError, NavigationTemplate
from e7auto.core.types import Point, Rect, Size
from e7auto.resources.manifest import load_template_manifest


SCENE_KEYS = frozenset({
    "home_entry", "activity_title", "sell_all", "fever_full",
    "levelup_title", "levelup_close", "quest_reward_ready", "progress_changed",
})
TEMPLATE_PREFIX = "blacksmith:"
SKILL_TEMPLATES = {
    "panel": "skill_panel_title",
    "activity_arrow": "skill_upgrade_arrow",
    "card_arrow": "skill_upgrade_arrow",
}
CHALLENGE_TEMPLATES = {
    "open": "challenge_ready",
    "start": "challenge_ready",
    "running": "challenge_retry",
    "retry": "challenge_retry",
    "confirm": "challenge_confirm",
}
_DEFAULT_SKILL_SUBMIT_INTERVAL_MS = 1500


@dataclass(frozen=True, slots=True, kw_only=True)
class StorageCountConfig:
    roi: Rect
    sell_at: int
    dark_limit: int
    red_delta: int
    digit_height: tuple[int, int]
    slash_height: tuple[int, int]
    digit_confidence: float
    digit_margin: float


@dataclass(frozen=True, slots=True, kw_only=True)
class SkillUpgradeConfig:
    scenes: dict[str, NavigationTemplate]
    open_click: Point
    submit_click: Point
    cards_per_view: int
    card_spacing_px: int
    drag_start: Point
    drag_duration_ms: int
    drag_step_ms: int
    back_click: Point
    swipe_after_ms: int
    no_arrow_ms: int
    submit_interval_ms: int = _DEFAULT_SKILL_SUBMIT_INTERVAL_MS

    @property
    def drag_end(self) -> Point:
        return Point(self.drag_start.x - self.cards_per_view * self.card_spacing_px, self.drag_start.y)


@dataclass(frozen=True, slots=True, kw_only=True)
class ChallengeConfig:
    scenes: dict[str, NavigationTemplate]
    open_click: Point
    start_click: Point
    retry_click: Point
    confirm_click: Point


@dataclass(frozen=True, slots=True, kw_only=True)
class BlacksmithConfig(AppConfig):
    scenes: dict[str, NavigationTemplate]
    daily_reset: DailyResetSettings
    storage_click: Point
    storage_count: StorageCountConfig
    sale_result_timeout_ms: int
    fever_retry_ms: int
    reward_click_interval_ms: int
    reward_clear_ms: int
    challenge: ChallengeConfig
    skills: SkillUpgradeConfig | None = None


def _roi(value: object, name: str, baseline: Size, minimum: tuple[int, int] = (1, 1)) -> Rect:
    if not isinstance(value, list) or len(value) != 4 or any(type(n) is not int for n in value):
        raise ValueError(f"{name}: ROI must contain four integers")
    region = Rect(*value)
    if not (0 <= region.x < region.right <= baseline.width
            and 0 <= region.y < region.bottom <= baseline.height
            and minimum[0] <= region.width and minimum[1] <= region.height):
        raise ValueError(f"{name}: ROI must fit the template and stay inside the client")
    return region


def _click_point(value: object, name: str, baseline: Size) -> Point:
    if not isinstance(value, list) or len(value) != 2 or any(type(n) is not int for n in value):
        raise ValueError(f"{name} must contain two integers")
    point = Point(*value)
    if not (0 <= point.x < baseline.width and 0 <= point.y < baseline.height):
        raise ValueError(f"{name} must be inside the client")
    return point


def _scene_bindings(raw: object, templates: dict[str, str], sizes, baseline: Size) -> dict[str, NavigationTemplate]:
    if not isinstance(raw, dict) or set(raw) != set(templates):
        raise ValueError(f"scene bindings must describe exactly {', '.join(sorted(templates))}")
    scenes = {}
    for name, value in raw.items():
        if not isinstance(value, dict) or set(value) != {"roi", "threshold", "structure_threshold"}:
            raise ValueError(f"{name}: expected roi, threshold and structure_threshold")
        region = _roi(value["roi"], name, baseline, sizes[TEMPLATE_PREFIX + templates[name]])
        gates = (value["threshold"], value["structure_threshold"])
        if any(type(gate) not in (float, int) or not isfinite(gate) or not 0 < gate <= 1 for gate in gates):
            raise ValueError(f"{name}: thresholds must be finite values in (0, 1]")
        scenes[name] = NavigationTemplate(region, *gates)
    return scenes


def _storage_count_config(raw: object, baseline: Size) -> StorageCountConfig:
    name = "storage_count"
    if not isinstance(raw, dict) or set(raw) != {field.name for field in fields(StorageCountConfig)}:
        raise ValueError(f"{name}: incomplete or unknown bindings")
    region = _roi(raw["roi"], f"{name}.roi", baseline)
    sell_at = raw["sell_at"]
    if type(sell_at) is not int or sell_at <= 0:
        raise ValueError(f"{name}.sell_at must be a positive integer")
    for key in ("dark_limit", "red_delta"):
        if type(raw[key]) is not int or not 0 < raw[key] < 255:
            raise ValueError(f"{name}.{key} must be an integer between 1 and 254")
    for key in ("digit_height", "slash_height"):
        value = raw[key]
        if (not isinstance(value, list) or len(value) != 2 or any(type(n) is not int for n in value)
                or not 0 < value[0] <= value[1] < region.height):
            raise ValueError(f"{name}.{key} must be a positive height range within the ROI")
    for key in ("digit_confidence", "digit_margin"):
        value = raw[key]
        if type(value) not in (int, float) or not isfinite(value) or not 0 < value <= 1:
            raise ValueError(f"{name}.{key} must be a finite value in (0, 1]")
    return StorageCountConfig(
        roi=region, sell_at=sell_at, dark_limit=raw["dark_limit"], red_delta=raw["red_delta"],
        digit_height=tuple(raw["digit_height"]), slash_height=tuple(raw["slash_height"]),
        digit_confidence=raw["digit_confidence"], digit_margin=raw["digit_margin"],
    )


def _skill_config(raw: object, sizes, baseline: Size) -> SkillUpgradeConfig:
    if isinstance(raw, dict):
        raw = {"submit_interval_ms": _DEFAULT_SKILL_SUBMIT_INTERVAL_MS, **raw}
    if not isinstance(raw, dict) or set(raw) != {field.name for field in fields(SkillUpgradeConfig)}:
        raise ValueError("skills: incomplete or unknown bindings")
    for key in ("no_arrow_ms", "swipe_after_ms", "submit_interval_ms", "cards_per_view", "card_spacing_px",
                "drag_duration_ms", "drag_step_ms"):
        if type(raw[key]) is not int or raw[key] <= 0:
            raise ValueError(f"skills.{key} must be a positive integer")
    settings = SkillUpgradeConfig(
        scenes=_scene_bindings(raw["scenes"], SKILL_TEMPLATES, sizes, baseline),
        open_click=_click_point(raw["open_click"], "skills.open_click", baseline),
        submit_click=_click_point(raw["submit_click"], "skills.submit_click", baseline),
        cards_per_view=raw["cards_per_view"], card_spacing_px=raw["card_spacing_px"],
        drag_start=_click_point(raw["drag_start"], "skills.drag_start", baseline),
        drag_duration_ms=raw["drag_duration_ms"], drag_step_ms=raw["drag_step_ms"],
        back_click=_click_point(raw["back_click"], "skills.back_click", baseline),
        swipe_after_ms=raw["swipe_after_ms"],
        no_arrow_ms=raw["no_arrow_ms"], submit_interval_ms=raw["submit_interval_ms"],
    )
    last_offset = (settings.cards_per_view - 1) * settings.card_spacing_px
    if (settings.scenes["card_arrow"].region.right + last_offset > baseline.width
            or settings.submit_click.x + last_offset >= baseline.width or settings.drag_end.x < 0):
        raise ValueError("skills: card regions, clicks and drag must stay inside the client")
    if settings.drag_step_ms > settings.drag_duration_ms:
        raise ValueError("skills.drag_step_ms must not exceed drag_duration_ms")
    if settings.swipe_after_ms >= settings.no_arrow_ms:
        raise ValueError("skills.swipe_after_ms must be shorter than no_arrow_ms")
    return settings


def _challenge_config(raw: object, sizes, baseline: Size) -> ChallengeConfig:
    if not isinstance(raw, dict) or set(raw) != {field.name for field in fields(ChallengeConfig)}:
        raise ValueError("challenge: incomplete or unknown bindings")
    return ChallengeConfig(
        scenes=_scene_bindings(raw["scenes"], CHALLENGE_TEMPLATES, sizes, baseline),
        open_click=_click_point(raw["open_click"], "challenge.open_click", baseline),
        start_click=_click_point(raw["start_click"], "challenge.start_click", baseline),
        retry_click=_click_point(raw["retry_click"], "challenge.retry_click", baseline),
        confirm_click=_click_point(raw["confirm_click"], "challenge.confirm_click", baseline),
    )


def with_blacksmith_config(config: AppConfig) -> BlacksmithConfig:
    baseline = config.baseline_client_size
    try:
        raw = yaml.safe_load(config.source_path.read_text(encoding="utf-8"))["blacksmith"]
        timings = ("sale_result_timeout_ms", "fever_retry_ms", "reward_click_interval_ms", "reward_clear_ms")
        required = {"scenes", "storage_click", "storage_count", "challenge", *timings}
        if not isinstance(raw, dict) or not required <= set(raw) <= required | {"skills"}:
            raise ValueError(f"expected {', '.join(sorted(required))} and optional skills")

        template_keys = SCENE_KEYS.union(CHALLENGE_TEMPLATES.values())
        if "skills" in raw:
            template_keys = template_keys.union(SKILL_TEMPLATES.values())
        asset_paths, sizes = load_template_manifest(
            config.template_manifest_paths["blacksmith"], (baseline.width, baseline.height),
            prefix=TEMPLATE_PREFIX, keys=template_keys,
        )

        scenes = _scene_bindings(raw["scenes"], {name: name for name in SCENE_KEYS}, sizes, baseline)
        skills = _skill_config(raw["skills"], sizes, baseline) if "skills" in raw else None
        challenge = _challenge_config(raw["challenge"], sizes, baseline)
        point = _click_point(raw["storage_click"], "storage_click", baseline)
        storage_count = _storage_count_config(raw["storage_count"], baseline)
        for name in timings:
            if type(raw[name]) is not int or raw[name] <= 0:
                raise ValueError(f"{name} must be a positive integer")
    except (KeyError, TypeError, ValueError, OSError, yaml.YAMLError) as exc:
        raise ConfigError([f"blacksmith: {exc}"]) from exc

    daily_reset, shared_paths = load_daily_reset(config)
    settings = {field.name: getattr(config, field.name) for field in fields(AppConfig)}
    settings["template_paths"] = {**config.template_paths, **shared_paths, **asset_paths}
    return BlacksmithConfig(**settings, scenes=scenes, daily_reset=daily_reset,
                            storage_click=point, storage_count=storage_count,
                            sale_result_timeout_ms=raw["sale_result_timeout_ms"],
                            fever_retry_ms=raw["fever_retry_ms"], skills=skills, challenge=challenge,
                            reward_click_interval_ms=raw["reward_click_interval_ms"], reward_clear_ms=raw["reward_clear_ms"])
