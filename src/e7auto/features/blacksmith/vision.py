"""Recognize activity, sale, skill and level challenge scenes on the current client frame."""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum, auto
from math import ceil, floor

import cv2
import numpy as np
from numpy import ndarray

from e7auto.configuration.models import NavigationTemplate
from e7auto.core.observations import Observation
from e7auto.features.blacksmith.configuration import (
    BlacksmithConfig, CHALLENGE_TEMPLATES, SKILL_TEMPLATES, TEMPLATE_PREFIX,
)
from e7auto.resources.templates import TemplateRepository
from e7auto.vision.candidates import CandidateCache
from e7auto.vision.components import ComponentMatcher
from e7auto.vision.digits import DigitMatcher
from e7auto.vision.frames import frame_view
from e7auto.vision.matching import TemplateMatcher
from e7auto.vision.navigation import StartupNavigationVision


class Page(Enum):
    UNKNOWN = auto()
    ACTIVITY = auto()
    PROGRESS_CHANGED = auto()
    DATE_CHANGE = auto()
    STORAGE = auto()
    LEVELUP = auto()
    SKILLS = auto()
    CHALLENGE_PROMPT = auto()
    CHALLENGE_RUNNING = auto()
    CHALLENGE_FAILED = auto()
    CHALLENGE_SUCCESS = auto()


class Scan(Enum):
    """Extra controls needed after identifying the current page."""

    FULL = auto()
    PAGE_ONLY = auto()
    STORAGE_COUNT = auto()
    SKILL_OPTIONS = auto()
    SKILL_BACK = auto()
    CHALLENGE_READY = auto()


@dataclass(frozen=True, slots=True)
class Scene:
    page: Page
    title: Observation | None = None
    control: Observation | None = None
    storage_count: int | None = None
    fever_full: Observation | None = None
    skill_arrow: Observation | None = None
    reward_ready: Observation | None = None
    challenge_ready: Observation | None = None


class BlacksmithVision:
    def __init__(self, config: BlacksmithConfig, templates: TemplateRepository) -> None:
        self._scenes = config.scenes
        self._count = config.storage_count
        self._skills = config.skills
        self._challenge = config.challenge
        self._matcher = TemplateMatcher(templates, CandidateCache(config.candidate_cache_mib * 1024 * 1024))
        self._daily = config.daily_reset.scenes
        self._components = ComponentMatcher(templates, self._matcher, config.daily_reset.component_layouts)
        self._digits = DigitMatcher(templates, smoothing_sigma=config.digit_smoothing_sigma)
        self._navigation = StartupNavigationVision(config, self._matcher)

    def navigation_menu(self, frame: object) -> Observation | None:
        return self._navigation.navigation_menu(frame)

    def navigation_tavern(self, frame: object) -> Observation | None:
        return self._navigation.navigation_tavern(frame)

    def clear_template_cache(self) -> None:
        self._matcher.cache.clear()

    def control(self, frame: object, name: str) -> Observation | None:
        return self._match(frame, name, self._scenes[name])

    def daily_control(self, frame: object, name: str) -> Observation | None:
        scene = self._daily[name]
        key = scene.template_key
        if key in self._components.layouts:
            hits = self._components.locate_all(
                frame, key, scene.region, scene.threshold, scene.structure, limit=1,
            )
            return hits[0] if hits else None
        return self._matcher.match(
            frame, key, scene.region, scene.threshold, structure_threshold=scene.structure,
        )

    def skill_control(self, frame: object, name: str) -> Observation | None:
        skills = self._skills
        if skills is None:
            return None
        template = skills.scenes[name]
        if name != "card_arrow":
            return self._match(frame, SKILL_TEMPLATES[name], template)

        # A card can disappear after purchase. Always start at the left of this frame.
        for index in range(skills.cards_per_view):
            offset = index * skills.card_spacing_px
            region = replace(template.region, x=template.region.x + offset)
            arrow = self._match(frame, SKILL_TEMPLATES[name], replace(template, region=region))
            if arrow is not None:
                button = replace(skills.submit_click, x=skills.submit_click.x + offset)
                return replace(arrow, anchor=frame_view(frame).transform.point(button))
        return None

    def _challenge_control(self, frame: object, name: str) -> Observation | None:
        return self._match(frame, CHALLENGE_TEMPLATES[name], self._challenge.scenes[name])

    def challenge_result(self, frame: object) -> Scene:
        # Only the two result dialogs are actionable while a challenge is running.
        retry = self._challenge_control(frame, "retry")
        if retry is not None:
            return Scene(Page.CHALLENGE_FAILED, control=retry)
        confirm = self._challenge_control(frame, "confirm")
        if confirm is not None:
            return Scene(Page.CHALLENGE_SUCCESS, control=confirm)
        return Scene(Page.UNKNOWN)

    def _match(self, frame: object, name: str, template: NavigationTemplate) -> Observation | None:
        return self._matcher.match(
            frame, TEMPLATE_PREFIX + name, template.region, template.threshold,
            structure_threshold=template.structure_threshold,
        )

    def home_entry(self, frame: object) -> Observation | None:
        return self.control(frame, "home_entry")

    def entry_destination(self, frame: object) -> Observation | None:
        scene = self.scene(frame, scan=Scan.PAGE_ONLY)
        if scene.page in (Page.ACTIVITY, Page.DATE_CHANGE, Page.PROGRESS_CHANGED):
            return scene.title
        if scene.page is Page.LEVELUP:
            return scene.control
        return None

    def _challenge_scene(self, frame: object) -> Scene | None:
        # The activity title remains visible in a challenge, even after reconnecting.
        result = self.challenge_result(frame)
        if result.page is not Page.UNKNOWN:
            return result
        prompt = self._challenge_control(frame, "start")
        if prompt is not None:
            return Scene(Page.CHALLENGE_PROMPT, control=prompt)
        if self._challenge_control(frame, "running") is not None:
            return Scene(Page.CHALLENGE_RUNNING)
        return None

    def scene(
        self, frame: object, confirmed_activity: Observation | None = None, scan: Scan = Scan.FULL,
    ) -> Scene:
        title = self.control(frame, "levelup_title")
        if title is not None:
            return Scene(Page.LEVELUP, title=title, control=self.control(frame, "levelup_close"))

        sell = self.control(frame, "sell_all")
        panel = self.skill_control(frame, "panel") if sell is None else None
        if sell is None and panel is None:
            challenge = self._challenge_scene(frame)
            if challenge is not None:
                return challenge

        # A date change can cover either panel as well as the activity.
        date = self.daily_control(frame, "date_change_title")
        if date is not None:
            return Scene(Page.DATE_CHANGE, title=date)

        if sell is not None:
            return Scene(Page.STORAGE, control=sell)
        if panel is not None:
            back = arrow = None
            if scan in (Scan.FULL, Scan.SKILL_OPTIONS, Scan.SKILL_BACK):
                back = self.control(frame, "activity_title")
            if scan in (Scan.FULL, Scan.SKILL_OPTIONS):
                arrow = self.skill_control(frame, "card_arrow")
            return Scene(Page.SKILLS, title=panel, control=back, skill_arrow=arrow)

        # Both popups use the same close text. Only the message identifies this one.
        message = self.control(frame, "progress_changed")
        if message is not None:
            close = self.daily_control(frame, "date_change_close")
            return Scene(Page.PROGRESS_CHANGED, title=message, control=close)

        title = confirmed_activity or self.control(frame, "activity_title")
        if title is None or self.control(frame, "levelup_close") is not None:
            return Scene(Page.UNKNOWN)
        storage_count = skill_arrow = fever_full = reward_ready = challenge_ready = None
        if scan in (Scan.FULL, Scan.STORAGE_COUNT):
            storage_count = self._read_storage_count(frame)
        if scan is Scan.FULL:
            skill_arrow = self.skill_control(frame, "activity_arrow")
            fever_full = self.control(frame, "fever_full")
            reward_ready = self.control(frame, "quest_reward_ready")
        if scan in (Scan.FULL, Scan.CHALLENGE_READY):
            challenge_ready = self._challenge_control(frame, "open")
        if (confirmed_activity is not None and storage_count is None and skill_arrow is None
                and fever_full is None and reward_ready is None and challenge_ready is None):
            # An entirely unrecognized view may have left the activity.
            title = self.control(frame, "activity_title")
            if title is None:
                return Scene(Page.UNKNOWN)
        return Scene(
            Page.ACTIVITY, title=title,
            storage_count=storage_count, skill_arrow=skill_arrow,
            fever_full=fever_full, reward_ready=reward_ready,
            challenge_ready=challenge_ready,
        )

    def _read_storage_count(self, frame: object) -> int | None:
        settings = self._count
        view = frame_view(frame).crop(settings.roi)
        image = view.raw
        ink = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) < settings.dark_limit
        # The current count can be brown or orange in the same field.
        ink |= cv2.subtract(image[:, :, 2], image[:, :, 1]) >= settings.red_delta

        _, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
        sx, sy = view.transform.scale_x, view.transform.scale_y
        digit_min, digit_max = floor(settings.digit_height[0] * sy), ceil(settings.digit_height[1] * sy)
        slash_min, slash_max = floor(settings.slash_height[0] * sy), ceil(settings.slash_height[1] * sy)
        variants, _ = self._digits.template_variants(sx)
        parts: list[list[str]] = [[]]
        line_top = previous_right = None
        for index in sorted(range(1, len(stats)), key=lambda i: stats[i, 0]):
            x, y, width, height, _ = map(int, stats[index])
            if height < digit_min / 2:
                continue
            right, bottom = x + width, y + height
            if x == 0 or y == 0 or right >= ink.shape[1] or bottom >= ink.shape[0]:
                return None
            if line_top is None:
                line_top = y
            if abs(y - line_top) > ceil(digit_min / 4):
                return None
            if previous_right is not None and not 0 <= x - previous_right <= ceil(settings.digit_height[0] * sx / 2):
                return None
            previous_right = right

            glyph = labels[y:bottom, x:right] == index
            if slash_min <= height <= slash_max and _is_slash(glyph):
                if len(parts) != 1 or not parts[0]:
                    return None
                parts.append([])
                continue
            if not digit_min <= height <= digit_max:
                return None
            match = self._digits.best_match(glyph, variants, width_scale=sx)
            if match.confidence < settings.digit_confidence or match.margin < settings.digit_margin:
                return None
            parts[-1].append(match.digit)

        if len(parts) != 2 or not parts[1]:
            return None
        count, capacity = (int("".join(digits)) for digits in parts)
        return count if capacity > 0 and count <= capacity else None


def _is_slash(glyph: ndarray) -> bool:
    height, width = glyph.shape
    band = max(1, height // 3)
    top_x = np.nonzero(glyph[:band])[1].mean()
    bottom_x = np.nonzero(glyph[-band:])[1].mean()
    return top_x - bottom_x >= width / 3
