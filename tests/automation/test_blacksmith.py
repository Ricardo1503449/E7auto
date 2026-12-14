"""Blacksmith run order and guarded inputs through the production session."""
from dataclasses import fields, replace

import pytest

from e7auto.bootstrap import AutomationSession
from e7auto.configuration.daily_reset import DailyResetSettings
from e7auto.configuration.models import AppConfig
from e7auto.core.domain import OverlayActivityStatus, StopReason
from e7auto.core.observations import Observation
from e7auto.core.types import ClientPoint, ClientRect, Point, Rect
from e7auto.features.blacksmith.configuration import (
    BlacksmithConfig, ChallengeConfig, SkillUpgradeConfig, StorageCountConfig, TEMPLATE_PREFIX,
)
from e7auto.features.blacksmith.vision import Page, Scan, Scene
from e7auto.runtime.stop_control import StopController
from tests.helpers import make_config, make_dependencies


ENTER = ClientPoint(50, 61)
OPEN_STORAGE = Point(68, 63)
SELL = ClientPoint(50, 65)
CLOSE_UPGRADE = ClientPoint(50, 75)
FEVER = ClientPoint(83, 64)
REWARD = ClientPoint(86, 17)
OPEN_SKILLS = Point(12, 48)
SUBMIT_SKILL = ClientPoint(17, 71)
LEAVE_SKILLS = Point(6, 4)
SKILLS = SkillUpgradeConfig(
    scenes={}, open_click=OPEN_SKILLS, submit_click=SUBMIT_SKILL,
    cards_per_view=5, card_spacing_px=16, drag_start=Point(90, 54),
    drag_duration_ms=60, drag_step_ms=10,
    back_click=LEAVE_SKILLS, swipe_after_ms=1000, no_arrow_ms=5000,
)
CHALLENGE = ChallengeConfig(
    scenes={}, open_click=Point(50, 13), start_click=Point(50, 70),
    retry_click=Point(55, 57), confirm_click=Point(50, 57),
)
DAILY_RESET = DailyResetSettings(
    scenes={}, component_layouts={}, observe_ms=2000, poll_ms=100, stable_frames=3,
    page_timeout_ms=15000, close_retry_ms=1500, close_max_attempts=3,
)


def hit(key, point):
    return Observation(key, 1., ClientRect(point.x - 2, point.y - 2, 5, 5), point)


def activity(*, count=0, fever=False, arrow=False, reward=False, challenge=False):
    return Scene(
        Page.ACTIVITY, title=hit(TEMPLATE_PREFIX + "activity_title", ClientPoint(13, 5)),
        storage_count=count,
        fever_full=hit("100%", FEVER) if fever else None,
        skill_arrow=hit("skill_arrow", ClientPoint(16, 45)) if arrow else None,
        reward_ready=hit("quest_reward_ready", REWARD) if reward else None,
        challenge_ready=hit("four_dots", ClientPoint(50, 16)) if challenge else None,
    )


UPGRADE = Scene(Page.LEVELUP, title=hit("levelup", ClientPoint(50, 14)),
                control=hit("close", CLOSE_UPGRADE))
STORAGE = Scene(Page.STORAGE, control=hit("sell", SELL))
PROMPT = Scene(Page.CHALLENGE_PROMPT, control=hit("four_dots", ClientPoint(50, 73)))
RUNNING = Scene(Page.CHALLENGE_RUNNING)
FAILED = Scene(Page.CHALLENGE_FAILED, control=hit("retry", ClientPoint(55, 60)))
SUCCESS = Scene(Page.CHALLENGE_SUCCESS, control=hit("confirm", ClientPoint(50, 57)))
PROGRESS = Scene(Page.PROGRESS_CHANGED, title=hit("progress_changed", ClientPoint(50, 36)),
                 control=hit("date_change_close", ClientPoint(50, 49)))
DATE = Scene(Page.DATE_CHANGE, title=hit("date_change_title", ClientPoint(50, 24)),
             control=hit("date_change_close", ClientPoint(50, 53)))
SIGN_IN = Scene(Page.UNKNOWN, control=hit("daily_signin_confirm", ClientPoint(80, 71)))
HOME = Scene(Page.UNKNOWN, control=hit("entry", ClientPoint(57, 61)))


def skill_panel(*, arrow=False):
    return Scene(
        Page.SKILLS, title=hit("skill_panel", ClientPoint(50, 26)),
        control=hit("activity_title", ClientPoint(13, 5)),
        skill_arrow=hit("skill_arrow", SUBMIT_SKILL) if arrow else None,
    )


class Game:
    def __init__(self, transitions, *, network_after_sale=False, stop_on=None):
        self.current = Scene(Page.UNKNOWN)
        self.transitions = iter(transitions)
        self.clicks = []
        self.control = StopController()
        self.network_after_sale = network_after_sale
        self.loading_samples = 0
        self.stop_on = stop_on
        self.storage_samples = 0
        self.events = []

    def home_entry(self, _frame):
        if self.current is HOME:
            return HOME.control
        return hit("entry", ENTER) if not self.clicks else None

    def daily_control(self, _frame, name):
        for control in (self.current.title, self.current.control):
            if control is not None and control.object_id == name:
                return control
        return None

    def entry_destination(self, frame):
        scene = self.scene(frame)
        if scene.page in (Page.ACTIVITY, Page.PROGRESS_CHANGED, Page.DATE_CHANGE):
            return scene.title
        if scene.page is Page.LEVELUP:
            return scene.control
        return None

    def scene(self, frame, confirmed_activity=None, scan=Scan.FULL):
        scene = self.read_scene(frame)
        if scene.page is Page.ACTIVITY:
            if confirmed_activity is not None:
                return replace(scene, title=confirmed_activity)
            if scene.title is None:
                return Scene(Page.UNKNOWN)
        return scene

    def challenge_result(self, frame):
        scene = self.read_scene(frame)
        if scene.page in (Page.CHALLENGE_FAILED, Page.CHALLENGE_SUCCESS):
            return scene
        return Scene(Page.UNKNOWN)

    def skill_control(self, frame, name):
        assert name in ("panel", "card_arrow")
        scene = self.read_scene(frame)
        if scene.page is not Page.SKILLS:
            return None
        return scene.title if name == "panel" else scene.skill_arrow

    def read_scene(self, _frame):
        if self.current.page is Page.STORAGE:
            self.storage_samples += 1
            if self.stop_on == "storage_appeared" and self.storage_samples == 2:
                self.control.request(StopReason.MANUAL_STOP)
        return self.current

    def network_loading(self, _frame):
        if self.loading_samples:
            self.loading_samples -= 1
            return hit("loading", ClientPoint(50, 40))
        return None

    def click(self, _window, point):
        self.clicks.append((point, self.clock.now))
        expected, next_scene = next(self.transitions)
        assert point == expected
        self.current = next_scene
        if point == SELL and self.network_after_sale:
            self.loading_samples = 5

    def run(self, *, skills=None, sale_result_timeout_ms=10000):
        base = make_config(stable_frames=3)
        base = replace(base, timing=replace(
            base.timing, poll_interval_ms=100, entry_timeout_ms=2000,
            dialog_timeout_ms=2000, purchase_result_timeout_ms=5000,
        ))
        config = BlacksmithConfig(
            **{field.name: getattr(base, field.name) for field in fields(AppConfig)},
            storage_count=StorageCountConfig(
                roi=Rect(68, 56, 20, 15), sell_at=40, dark_limit=122, red_delta=65,
                digit_height=(4, 7), slash_height=(7, 9), digit_confidence=0.88, digit_margin=0.10,
            ),
            scenes={}, storage_click=OPEN_STORAGE, fever_retry_ms=3000, skills=skills,
            sale_result_timeout_ms=sale_result_timeout_ms,
            challenge=CHALLENGE, daily_reset=DAILY_RESET,
            reward_click_interval_ms=1500, reward_clear_ms=5000,
        )
        deps, _, inputs, _, logger = make_dependencies(self)
        self.clock = deps.clock
        inputs.click = self.click
        original_event = logger.event

        def event(name, **data):
            original_event(name, **data)
            self.events.append((name, data))
            if name == self.stop_on:
                self.control.request(StopReason.MANUAL_STOP)

        logger.event = event
        snapshots = []
        final = AutomationSession(config, deps, self.control, snapshots.append).run_blacksmith("forge-run")
        assert deps.capture.closed
        assert final.feature_id == "blacksmith"
        return final, [snapshot.overlay_status for snapshot in snapshots]

    @property
    def points(self):
        return [point for point, _ in self.clicks]

    def logged(self, event):
        return [fields for name, fields in self.events if name == event]


def test_upgrade_dismissal_and_sale_precede_fever():
    game = Game([
        (ENTER, UPGRADE),
        (CLOSE_UPGRADE, activity(count=40, fever=True)),
        (OPEN_STORAGE, STORAGE),
        (SELL, UPGRADE),
        (CLOSE_UPGRADE, activity(fever=True)),
        (FEVER, activity()),
    ], stop_on="blacksmith_fever_confirmed")
    final, statuses = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [ENTER, CLOSE_UPGRADE, OPEN_STORAGE, SELL, CLOSE_UPGRADE, FEVER]
    assert game.clicks[2][1] - game.clicks[1][1] < 5.0
    assert len(game.logged("blacksmith_sale_confirmed")) == 1
    assert len(game.logged("blacksmith_fever_confirmed")) == 1
    assert statuses.count(OverlayActivityStatus.BLACKSMITH_CLOSING_UPGRADE) == 2
    assert statuses[-1] is OverlayActivityStatus.STOPPED


def test_quest_rewards_require_three_hits_repeat_at_interval_and_finish_before_sale():
    ready = activity(count=40, fever=True, arrow=True, reward=True)
    moved = ClientPoint(REWARD.x + 1, REWARD.y)
    next_reward = replace(ready, reward_ready=hit("quest_reward_ready", moved))
    cleared = activity(count=40, fever=True, arrow=True)
    game = Game([
        (ENTER, ready), (REWARD, next_reward), (moved, next_reward), (moved, cleared),
        (OPEN_STORAGE, STORAGE), (SELL, activity()),
    ], stop_on="blacksmith_sale_confirmed")
    game.entry_destination = lambda _frame: ready.title
    initial = iter([ready, ready, activity(), ready, ready, ready])
    flash_at = None
    read_scene = game.read_scene

    def border(frame):
        nonlocal flash_at
        scene = read_scene(frame)
        if scene is ready:
            return next(initial)
        if scene is cleared and flash_at is None and game.clock.now >= game.clicks[-1][1] + 4:
            flash_at = game.clock.now
            return next_reward
        return scene

    game.read_scene = border
    final, statuses = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert next(initial, None) is None
    assert game.points == [ENTER, REWARD, moved, moved, OPEN_STORAGE, SELL]
    claims = [at for point, at in game.clicks if point in (REWARD, moved)]
    assert all(1.5 <= later - earlier < 1.65 for earlier, later in zip(claims, claims[1:]))
    assert flash_at is not None and 5 <= game.clicks[-2][1] - flash_at < 5.6
    assert OverlayActivityStatus.BLACKSMITH_CLAIMING_REWARDS in statuses


@pytest.mark.parametrize("interruption", ["levelup", "network"])
def test_quest_reward_absence_pauses_during_interruption(interruption):
    blank = activity(fever=True)
    popup_clicks = [(CLOSE_UPGRADE, UPGRADE), (CLOSE_UPGRADE, blank)] if interruption == "levelup" else []
    game = Game([
        (ENTER, activity(reward=True)), (REWARD, blank), *popup_clicks,
        (FEVER, activity()),
    ], stop_on="blacksmith_fever_confirmed")
    interrupted = False
    resumed_at = None
    read_scene = game.read_scene

    def interrupt_collection(frame):
        nonlocal interrupted, resumed_at
        if game.current is blank:
            if not interrupted and game.clock.now >= game.clicks[-1][1] + 2:
                interrupted = True
                if interruption == "levelup":
                    game.current = UPGRADE
                else:
                    game.loading_samples = 60
            if resumed_at is None and (game.points.count(CLOSE_UPGRADE) == 2 or game.logged("network_recovered")):
                resumed_at = game.clock.now
        return read_scene(frame)

    game.read_scene = interrupt_collection
    final, _ = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [ENTER, REWARD, *[point for point, _ in popup_clicks], FEVER]
    assert resumed_at is not None and 2.8 < game.clicks[-1][1] - resumed_at < 3.8


def test_manual_stop_during_reward_interval_leaves_the_task_on_screen():
    ready = activity(reward=True)
    game = Game([(ENTER, ready), (REWARD, ready)])
    read_scene = game.read_scene

    def stop_while_ready(frame):
        if game.points[-1:] == [REWARD] and game.clock.now >= game.clicks[-1][1] + 1.4:
            game.control.request(StopReason.MANUAL_STOP)
        return read_scene(frame)

    game.read_scene = stop_while_ready
    final, _ = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [ENTER, REWARD] and game.current is ready


def test_sale_requires_three_consecutive_counts_on_each_side_of_the_threshold():
    before, after = activity(count=39), activity(count=None)
    game = Game([(ENTER, before), (OPEN_STORAGE, STORAGE), (SELL, after)],
                stop_on="blacksmith_sale_confirmed")
    game.entry_destination = lambda _frame: before.title
    opening_samples = [39, 40, 39, 40, None, 40, 41, 42]
    result_samples = [4, 5, 6, None, 41, 1, 2, None, 3, 4, 5]
    reads = {id(before): [], id(after): []}
    scripted = {id(before): iter(opening_samples), id(after): iter(result_samples)}
    read_scene = game.read_scene

    def read_count(frame):
        scene = read_scene(frame)
        if scene is before or scene is after:
            count = next(scripted[id(scene)])
            reads[id(scene)].append(count)
            sample = len(reads[id(scene)])
            title = None
            if scene is after and 4 <= sample <= 6:
                title = hit(scene.title.object_id, ClientPoint(13 + 4 * (sample % 3), 5))
            return replace(scene, storage_count=count, title=title)
        return scene

    game.read_scene = read_count
    final, _ = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [ENTER, OPEN_STORAGE, SELL]
    assert reads[id(before)] == opening_samples
    assert reads[id(after)] == result_samples
    assert len(game.logged("blacksmith_sale_confirmed")) == 1


def test_challenge_after_skills_survives_missing_marker_and_recovery_until_success():
    ready = activity(challenge=True, fever=True)
    steps = [
        (ENTER, activity(arrow=True, challenge=True, fever=True)),
        (OPEN_SKILLS, skill_panel()), (LEAVE_SKILLS, ready),
        (CHALLENGE.open_click, PROMPT), (CHALLENGE.start_click, RUNNING),
        (CHALLENGE.retry_click, RUNNING), (CHALLENGE.retry_click, RUNNING),
        (CHALLENGE.retry_click, RUNNING), (CHALLENGE.confirm_click, activity(fever=True)),
        (FEVER, activity()),
    ]
    game = Game(steps, stop_on="blacksmith_fever_confirmed")
    read_scene = game.read_scene
    disconnected = False

    def round_frames(frame):
        nonlocal disconnected
        scene = read_scene(frame)
        if scene is not RUNNING:
            return scene
        elapsed = game.clock.now - game.clicks[-1][1]
        if elapsed < 0.1:
            return RUNNING
        if elapsed < 15:
            if elapsed > 1 and not disconnected:
                game.loading_samples = 5
                disconnected = True
            # Even a long marker dropout with a shared title must not resume activity.
            return activity(count=70, arrow=True, reward=True, fever=True)
        return FAILED if game.points.count(CHALLENGE.retry_click) < 3 else SUCCESS

    game.read_scene = round_frames
    final, statuses = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [point for point, _ in steps]
    assert len(game.logged("network_recovered")) == 1
    assert not game.logged("click_retry")
    assert statuses.count(OverlayActivityStatus.BLACKSMITH_CHALLENGE_RETRY) == 3
    assert OverlayActivityStatus.BLACKSMITH_CHALLENGING in statuses


def test_challenge_requires_three_fresh_ready_frames_and_rechecks_return_after_upgrade():
    ready = activity(challenge=True)
    steps = [
        (ENTER, ready), (CHALLENGE.open_click, PROMPT), (CHALLENGE.start_click, SUCCESS),
        (CHALLENGE.confirm_click, UPGRADE), (CLOSE_UPGRADE, activity(fever=True)), (FEVER, activity()),
    ]
    game = Game(steps, stop_on="blacksmith_fever_confirmed")
    game.entry_destination = lambda _: ready.title
    before = iter([ready, ready, activity(), ready, ready, ready])
    read_scene = game.read_scene
    after = 0

    def frames(frame):
        nonlocal after
        if game.current is ready:
            return next(before)
        if game.points[-1:] == [CLOSE_UPGRADE]:
            after += 1
            if after == 3:
                return replace(activity(fever=True), title=None)
        return read_scene(frame)

    game.read_scene = frames
    final, _ = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert next(before, None) is None
    assert after == 7
    assert game.points == [point for point, _ in steps]


def test_success_button_can_settle_across_a_grid_boundary_before_retry():
    shifted = replace(SUCCESS, control=hit("confirm", ClientPoint(50, 59)))
    steps = [
        (ENTER, activity(challenge=True)), (CHALLENGE.open_click, PROMPT),
        (CHALLENGE.start_click, SUCCESS), (CHALLENGE.confirm_click, shifted),
        (CHALLENGE.confirm_click, activity(fever=True)), (FEVER, activity()),
    ]
    game = Game(steps, stop_on="blacksmith_fever_confirmed")
    final, _ = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [point for point, _ in steps]
    assert game.clicks[4][1] - game.clicks[3][1] >= 3.0
    assert [event["action"] for event in game.logged("click_retry")] == ["blacksmith_challenge_confirm"]


def test_lingering_challenge_failure_is_only_one_missed_transition():
    game = Game([
        (ENTER, activity(challenge=True)), (CHALLENGE.open_click, PROMPT),
        (CHALLENGE.start_click, FAILED), (CHALLENGE.retry_click, FAILED), (CHALLENGE.retry_click, FAILED),
    ])
    final, _ = game.run()

    assert final.stop_reason is StopReason.RECOGNITION_TIMEOUT
    assert game.points.count(CHALLENGE.retry_click) == 2
    assert game.clicks[-1][1] - game.clicks[-2][1] >= 3.0
    assert [event["action"] for event in game.logged("click_retry")] == ["blacksmith_challenge_retry"]


def test_fever_clicks_on_single_hits_after_activity_and_retry_are_ready():
    idle = activity()
    game = Game([(ENTER, idle), (FEVER, idle), (FEVER, idle)], stop_on="blacksmith_fever_confirmed")
    game.entry_destination = lambda _frame: idle.title
    first_samples = retry_samples = 0

    def read_single_hits(_frame):
        nonlocal first_samples, retry_samples
        attempts = game.points.count(FEVER)
        if attempts == 0:
            first_samples += 1
            assert first_samples == 1, "the first eligible energy hit should trigger the click"
            return replace(activity(fever=True), title=None)
        if attempts == 1:
            retry_samples += 1
            assert retry_samples <= 35, "a single hit after the response interval should trigger the retry"
            return replace(activity(fever=retry_samples % 2 == 1), title=None)
        return idle

    game.read_scene = read_single_hits
    final, _ = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [ENTER, FEVER, FEVER]
    assert first_samples == 1
    assert game.clicks[2][1] - game.clicks[1][1] >= 3.0
    assert [event["attempt"] for event in game.logged("input")
            if event["action"] == "blacksmith_activate_fever"] == [1, 2]


def test_fever_confirmation_requires_three_consecutive_activity_frames():
    normal = activity()
    no_title = replace(normal, title=None)
    opening_dialog = replace(UPGRADE, control=None)
    samples = iter([no_title] * 2 + [opening_dialog] * 3 + [normal] * 3 + [no_title] * 2)
    game = Game([(ENTER, activity(fever=True)), (FEVER, normal)], stop_on="blacksmith_fever_confirmed")
    read_scene = game.read_scene

    def read_energy(frame):
        if game.points[-1:] == [FEVER]:
            return next(samples)
        return read_scene(frame)

    game.read_scene = read_energy
    final, _ = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [ENTER, FEVER]
    assert next(samples, None) is None


def test_reconnect_confirms_the_activity_again_before_acting_on_fever():
    idle = activity()
    game = Game([(ENTER, idle), (FEVER, idle)], stop_on="blacksmith_fever_confirmed")
    game.entry_destination = lambda _frame: idle.title
    samples_after_recovery = 0

    def read_energy(_frame):
        nonlocal samples_after_recovery
        if game.points[-1:] == [FEVER]:
            return idle
        if not game.logged("network_recovered"):
            assert not game.logged("network_error_detected")
            game.loading_samples = 4
            return idle
        samples_after_recovery += 1
        assert samples_after_recovery <= 5
        scene = activity(fever=True)
        return replace(scene, title=None) if samples_after_recovery <= 2 else scene

    game.read_scene = read_energy
    final, statuses = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert OverlayActivityStatus.RECONNECTING in statuses
    assert game.points == [ENTER, FEVER]
    assert samples_after_recovery == 5


def test_fever_third_attempt_succeeds_and_next_charge_resets_after_interruptions():
    game = Game([
        (ENTER, activity(fever=True)),
        (FEVER, UPGRADE),
        (CLOSE_UPGRADE, activity(count=40, fever=True)),
        (OPEN_STORAGE, STORAGE),
        (SELL, activity(fever=True)),
        (FEVER, activity(fever=True)),
        (FEVER, activity(count=42)),
        (OPEN_STORAGE, STORAGE),
        (SELL, activity(fever=True)),
        (FEVER, activity()),
    ], network_after_sale=True)
    read_scene = game.read_scene

    def stop_after_second_success(frame):
        if len(game.logged("blacksmith_fever_confirmed")) == 2:
            game.control.request(StopReason.MANUAL_STOP)
        return read_scene(frame)

    game.read_scene = stop_after_second_success
    final, statuses = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert OverlayActivityStatus.BLACKSMITH_FEVER_RETRY in statuses
    assert OverlayActivityStatus.RECONNECTING in statuses
    assert game.points == [
        ENTER, FEVER, CLOSE_UPGRADE, OPEN_STORAGE, SELL, FEVER, FEVER, OPEN_STORAGE, SELL, FEVER,
    ]
    assert len(game.logged("blacksmith_fever_confirmed")) == 2
    assert [entry["attempt"] for entry in game.logged("input")
            if entry["action"] == "blacksmith_activate_fever"] == [1, 2, 3, 1]
    timestamps = [time for point, time in game.clicks if point == FEVER]
    assert timestamps[1] - timestamps[0] >= 3.0
    assert timestamps[2] - timestamps[1] >= 3.0


def test_fever_keeps_retrying_after_three_attempts_at_the_same_interval():
    full_energy = activity(fever=True)
    game = Game([(ENTER, full_energy)] + [(FEVER, full_energy)] * 4 + [(FEVER, activity())],
                stop_on="blacksmith_fever_confirmed")
    final, _ = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert [event["attempt"] for event in game.logged("input")
            if event["action"] == "blacksmith_activate_fever"] == [1, 2, 3, 4, 5]
    clicks = [time for point, time in game.clicks if point == FEVER]
    assert all(3.0 <= later - earlier < 3.2 for earlier, later in zip(clicks, clicks[1:]))


def test_error_after_fever_reconnect_requires_joint_hits_and_retries_only_the_close():
    close = PROGRESS.control.anchor
    game = Game([
        (ENTER, activity(fever=True)), (FEVER, activity(fever=True)),
        (close, PROGRESS), (close, activity()),
    ], stop_on="blacksmith_fever_confirmed")
    samples = iter([PROGRESS, PROGRESS, replace(PROGRESS, control=None), PROGRESS, PROGRESS, PROGRESS])
    read_scene = game.read_scene

    def after_fever(frame):
        if game.points[-1:] == [FEVER]:
            if not game.logged("network_recovered"):
                game.loading_samples = 4
                return activity(fever=True)
            return next(samples)
        return read_scene(frame)

    game.read_scene = after_fever
    final, statuses = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert next(samples, None) is None
    assert game.points == [ENTER, FEVER, close, close]
    assert game.clicks[3][1] - game.clicks[2][1] >= 3.0
    closing = statuses.index(OverlayActivityStatus.BLACKSMITH_CLOSING_ERROR)
    assert OverlayActivityStatus.RECONNECTING in statuses[:closing]
    assert statuses[closing + 1] is OverlayActivityStatus.BLACKSMITH_WAITING
    assert [event["action"] for event in game.logged("click_retry")] == ["blacksmith_close_progress"]


@pytest.mark.parametrize("counts", [
    [1, 1, 1], [41, 1, 1, 1], [1, 1, None, 1, 1, 1], [1, 1, 40, 1, 1, 1],
], ids=["already-confirmed", "one-more", "unreadable", "at-threshold"])
def test_sale_counts_continue_across_upgrade_return(counts):
    game = Game([
        (ENTER, activity(count=40)), (OPEN_STORAGE, STORAGE), (SELL, UPGRADE),
        (CLOSE_UPGRADE, activity()),
    ], stop_on="blacksmith_sale_confirmed")
    read_scene = game.read_scene
    samples = iter(counts)

    def after_upgrade(frame):
        if game.points[-1:] == [CLOSE_UPGRADE]:
            return activity(count=next(samples))
        return read_scene(frame)

    game.read_scene = after_upgrade
    final, _ = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert list(samples) == []
    assert game.points == [ENTER, OPEN_STORAGE, SELL, CLOSE_UPGRADE]
    assert len(game.logged("blacksmith_sale_confirmed")) == 1


@pytest.mark.parametrize("before_reset", [
    [(ENTER, activity(fever=True)), (FEVER, DATE)],
    [(ENTER, activity(count=40)), (OPEN_STORAGE, DATE)],
    [(ENTER, activity(arrow=True)), (OPEN_SKILLS, skill_panel(arrow=True)), (SUBMIT_SKILL, DATE)],
    [(ENTER, activity(challenge=True)), (CHALLENGE.open_click, PROMPT),
     (CHALLENGE.start_click, SUCCESS), (CHALLENGE.confirm_click, DATE)],
], ids=["activity", "storage", "skills", "returned-from-challenge"])
def test_date_change_signs_in_and_reenters_from_the_new_home_position(before_reset):
    steps = before_reset + [
        (DATE.control.anchor, SIGN_IN), (SIGN_IN.control.anchor, HOME),
        (HOME.control.anchor, activity(count=40)), (OPEN_STORAGE, STORAGE), (SELL, activity()),
    ]
    game = Game(steps, stop_on="blacksmith_sale_confirmed")
    final, statuses = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [point for point, _ in steps]
    reset = statuses.index(OverlayActivityStatus.BLACKSMITH_DAILY_RESET)
    assert statuses[reset + 1] is OverlayActivityStatus.BLACKSMITH_ENTERING
    assert len(game.logged("daily_reset_completed")) == 1
    assert not game.logged("click_retry")


def test_storage_and_upgrade_each_retry_a_missed_click_before_selling():
    moved_close = ClientPoint(CLOSE_UPGRADE.x + 8, CLOSE_UPGRADE.y)
    moved_upgrade = replace(UPGRADE, control=hit("close", moved_close))
    game = Game([
        (ENTER, activity(count=40, fever=True)),
        (OPEN_STORAGE, activity(count=41, fever=True)),
        (OPEN_STORAGE, UPGRADE),
        (CLOSE_UPGRADE, moved_upgrade),
        (moved_close, STORAGE),
        (SELL, activity()),
    ], stop_on="blacksmith_sale_confirmed")

    final, _ = game.run()

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [ENTER, OPEN_STORAGE, OPEN_STORAGE, CLOSE_UPGRADE, moved_close, SELL]
    assert game.clicks[2][1] - game.clicks[1][1] >= 3.0
    assert game.clicks[4][1] - game.clicks[3][1] >= 3.0
    assert [(record["action"], record["attempts"], record["outcome"])
            for record in game.logged("click_transition")] == [
        ("blacksmith_open_storage", 2, "confirmed"),
        ("blacksmith_dismiss_levelup", 2, "confirmed"),
    ]


@pytest.mark.parametrize(("original", "point", "after_click", "brief_response"), [
    (activity(count=40), OPEN_STORAGE, replace(UPGRADE, control=None), True),
    (UPGRADE, CLOSE_UPGRADE, activity(), True),
    (activity(count=40), OPEN_STORAGE, Scene(Page.UNKNOWN), False),
    (activity(count=40), OPEN_STORAGE, activity(count=39), False),
    (UPGRADE, CLOSE_UPGRADE, replace(UPGRADE, control=None), False),
    (UPGRADE, CLOSE_UPGRADE, replace(UPGRADE, control=hit("other_close", CLOSE_UPGRADE)), False),
], ids=["opening-interrupted", "closing-responded", "unknown-page", "below-threshold", "missing-close", "different-close"])
def test_dialog_retry_requires_original_target_and_no_observed_response(original, point, after_click, brief_response):
    game = Game([(ENTER, original), (point, after_click)])
    read_scene = game.read_scene

    def scene(frame):
        observed = read_scene(frame)
        if brief_response and observed is after_click:
            game.current = original
        return observed

    game.read_scene = scene
    final, _ = game.run()

    assert final.stop_reason is StopReason.RECOGNITION_TIMEOUT
    assert game.points == [ENTER, point]
    transition, = game.logged("click_transition")
    assert transition["attempts"] == 1
    assert transition["response_seen"] is brief_response
    assert transition["elapsed_ms"] == pytest.approx(6000)


@pytest.mark.parametrize(("seconds_per_frame", "confirmed"), [(3.2, True), (3.3, False)])
def test_sale_checks_its_own_deadline_after_processing_the_third_frame(seconds_per_frame, confirmed):
    game = Game([
        (ENTER, activity(count=40)), (OPEN_STORAGE, STORAGE), (SELL, activity()),
    ], stop_on="blacksmith_sale_confirmed")
    read_scene = game.read_scene

    def slow_result(frame):
        if game.points[-1:] == [SELL]:
            game.clock.sleep(seconds_per_frame)
        return read_scene(frame)

    game.read_scene = slow_result
    final, _ = game.run()

    # Two polling intervals put the final result at 9.8 or 10.1 seconds.
    assert game.points == [ENTER, OPEN_STORAGE, SELL]
    assert bool(game.logged("blacksmith_sale_confirmed")) is confirmed
    assert final.stop_reason is (StopReason.MANUAL_STOP if confirmed else StopReason.RECOGNITION_TIMEOUT)


def test_sale_upgrade_respects_pending_sale_deadline_after_reconnecting():
    game = Game([
        (ENTER, activity(count=40)),
        (OPEN_STORAGE, STORAGE),
        (SELL, STORAGE),
        (CLOSE_UPGRADE, UPGRADE),
    ], network_after_sale=True)
    read_scene = game.read_scene
    recovered_at = None

    def upgrade_after_recovery(frame):
        nonlocal recovered_at
        if game.points[-1:] == [SELL] and game.logged("network_recovered"):
            if recovered_at is None:
                recovered_at = game.clock.now
            if game.clock.now - recovered_at >= 0.5:
                game.current = UPGRADE
        return read_scene(frame)

    game.read_scene = upgrade_after_recovery
    final, statuses = game.run(sale_result_timeout_ms=2000)

    assert final.stop_reason is StopReason.RECOGNITION_TIMEOUT
    assert game.points == [ENTER, OPEN_STORAGE, SELL, CLOSE_UPGRADE]
    assert OverlayActivityStatus.RECONNECTING in statuses
    assert not game.logged("blacksmith_sale_confirmed")
    close = game.logged("click_transition")[-1]
    assert close["action"] == "blacksmith_dismiss_levelup"
    assert close["attempts"] == 1
    assert 0 < close["elapsed_ms"] <= 1500
    assert close["outcome"] == "recognition_timeout"


@pytest.mark.parametrize(("sale_result", "confirmed"), [
    (STORAGE, False), (activity(count=42), False), (activity(count=2), True),
], ids=["dialog-still-open", "above-threshold", "confirmed"])
def test_a_submitted_sale_is_not_replayed_after_reconnecting(sale_result, confirmed):
    game = Game([
        (ENTER, activity(count=42)),
        (OPEN_STORAGE, STORAGE),
        (SELL, sale_result),
    ], network_after_sale=True, stop_on="blacksmith_sale_confirmed")
    final, statuses = game.run()

    assert game.points == [ENTER, OPEN_STORAGE, SELL]
    assert OverlayActivityStatus.RECONNECTING in statuses
    if not confirmed:
        assert final.stop_reason is StopReason.RECOGNITION_TIMEOUT
        assert game.logged("run_stopped")[0]["detail"] == "blacksmith timeout: sale result"
        assert not game.logged("blacksmith_sale_confirmed")
    else:
        assert final.stop_reason is StopReason.MANUAL_STOP
        assert len(game.logged("blacksmith_sale_confirmed")) == 1


def test_manual_stop_before_sale_confirmation_retains_the_current_page():
    game = Game([
        (ENTER, activity(count=40)),
        (OPEN_STORAGE, STORAGE),
    ], stop_on="storage_appeared")
    final, _ = game.run()

    assert game.points == [ENTER, OPEN_STORAGE]
    assert game.current is STORAGE
    assert final.stop_reason is StopReason.MANUAL_STOP


def test_confirmed_activity_keeps_waiting_when_a_control_has_not_settled():
    game = Game([(ENTER, activity())])
    read_scene = game.read_scene
    samples = 0

    def scene(frame):
        nonlocal samples
        current = read_scene(frame)
        if current.page is Page.ACTIVITY:
            samples += 1
            if samples == 45:
                game.control.request(StopReason.MANUAL_STOP)
            return activity(count=40 if samples % 2 == 1 else None)
        return current

    game.read_scene = scene
    final, _ = game.run()

    assert samples == 45
    assert game.points == [ENTER]
    assert final.stop_reason is StopReason.MANUAL_STOP


def test_skills_use_single_arrow_samples_between_sale_and_fever_with_guarded_navigation():
    ready = activity(fever=True)
    missed_open = replace(ready, title=hit(ready.title.object_id, ClientPoint(19, 5)))
    panel = skill_panel()
    game = Game([
        (ENTER, UPGRADE), (CLOSE_UPGRADE, activity(count=40, fever=True, arrow=True)),
        (OPEN_STORAGE, STORAGE), (SELL, ready),
        (OPEN_SKILLS, missed_open), (OPEN_SKILLS, panel),
        (SUBMIT_SKILL, panel), (SUBMIT_SKILL, panel),
        (LEAVE_SKILLS, panel), (LEAVE_SKILLS, ready),
        (FEVER, activity()),
    ], stop_on="blacksmith_fever_confirmed")
    read_scene = game.read_scene
    entry_samples = 0
    card_samples = [0, 0]
    return_samples = 0

    def read_one_frame_arrows(frame):
        nonlocal entry_samples, return_samples
        observed = read_scene(frame)
        if observed is ready and game.points[-1:] == [SELL] and game.logged("blacksmith_sale_confirmed"):
            entry_samples += 1
            if entry_samples == 1:
                return replace(ready, title=None, skill_arrow=hit("skill_arrow", ClientPoint(16, 45)))
        if observed is ready and game.points[-1:] == [LEAVE_SKILLS]:
            return_samples += 1
            if return_samples <= 2 or return_samples == 6:
                return replace(ready, title=None)
        if observed is panel and any(
            row["action"] == "blacksmith_open_skills" and row["outcome"] == "confirmed"
            for row in game.logged("click_transition")
        ):
            submitted = game.points.count(SUBMIT_SKILL)
            if submitted < len(card_samples):
                if submitted == 1 and game.clock.now < game.clicks[-1][1] + 1.5:
                    return skill_panel(arrow=True)
                card_samples[submitted] += 1
                if card_samples[submitted] == 1:
                    return skill_panel(arrow=True)
        return observed

    game.read_scene = read_one_frame_arrows
    final, statuses = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [ENTER, CLOSE_UPGRADE, OPEN_STORAGE, SELL, OPEN_SKILLS, OPEN_SKILLS,
                           SUBMIT_SKILL, SUBMIT_SKILL, LEAVE_SKILLS, LEAVE_SKILLS, FEVER]
    assert OverlayActivityStatus.BLACKSMITH_UPGRADING_SKILLS in statuses
    assert entry_samples == 1
    assert card_samples == [1, 1]
    assert return_samples == 6
    first_open, retry_open = (at for point, at in game.clicks if point == OPEN_SKILLS)
    assert retry_open - first_open >= 3.0
    first_skill, second_skill = (at for point, at in game.clicks if point == SUBMIT_SKILL)
    assert 1.5 <= second_skill - first_skill <= 1.61
    assert game.clicks[8][1] - game.clicks[7][1] >= 5.0
    retries = [event["action"] for event in game.logged("click_retry")]
    assert retries == ["blacksmith_open_skills", "blacksmith_leave_skills"]


@pytest.mark.parametrize("at_press", [False, True], ids=["during-first-second", "before-pointer-down"])
def test_first_view_arrow_cancels_swipe_and_clicks_immediately(at_press):
    gap = skill_panel()
    game = Game([
        (ENTER, activity(arrow=True)), (OPEN_SKILLS, gap), (SUBMIT_SKILL, activity(fever=True)),
        (FEVER, activity()),
    ], stop_on="blacksmith_fever_confirmed")
    read_scene = game.read_scene
    first_empty_at = None
    arrow_at = None

    def panel(frame):
        nonlocal first_empty_at, arrow_at
        scene = read_scene(frame)
        if scene is gap and game.logged("click_transition"):
            if first_empty_at is None:
                first_empty_at = game.clock.now
            if not at_press and arrow_at is None and game.clock.now - first_empty_at >= 0.8:
                arrow_at = game.clock.now
                return skill_panel(arrow=True)
        return scene

    def guard(frame, name):
        nonlocal arrow_at
        if name == "panel":
            return gap.title
        if at_press:
            arrow_at = game.clock.now
            return skill_panel(arrow=True).skill_arrow
        return None

    game.read_scene = panel
    game.skill_control = guard
    final, _ = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert first_empty_at is not None and arrow_at is not None
    if at_press:
        assert 1 <= arrow_at - first_empty_at < 1.2
    assert game.clicks[2] == (SUBMIT_SKILL, arrow_at)
    assert not game.logged("drag_released")


def test_skills_follow_replacement_cards_and_swipe_once_per_visit_with_one_clear_timer():
    second = ClientPoint(33, 71)
    fifth = ClientPoint(81, 71)
    gap = skill_panel()
    steps = [
        (ENTER, activity(arrow=True)),
        (OPEN_SKILLS, replace(gap, skill_arrow=hit("skill_arrow", second))),
        (second, gap), (SUBMIT_SKILL, gap),
        (fifth, gap), (LEAVE_SKILLS, activity(arrow=True)),
        (OPEN_SKILLS, gap), (LEAVE_SKILLS, activity(fever=True)), (FEVER, activity()),
    ]
    game = Game(steps, stop_on="blacksmith_fever_confirmed")
    read_scene = game.read_scene
    empty_second_visit = None

    def cards(frame):
        nonlocal empty_second_visit
        scene = read_scene(frame)
        if scene is not gap:
            return scene
        point, clicked_at = game.clicks[-1]
        if point == second and game.clock.now - clicked_at >= 0.6:
            # A temporary gap during the click interval must not scroll past the replacement.
            assert not game.logged("drag_released")
            return skill_panel(arrow=True)
        if point == SUBMIT_SKILL and game.logged("drag_released"):
            return replace(gap, skill_arrow=hit("skill_arrow", fifth))
        if point == OPEN_SKILLS and empty_second_visit is None:
            openings = [row for row in game.logged("click_transition") if row["action"] == "blacksmith_open_skills"]
            if len(openings) == 2:
                empty_second_visit = game.clock.now
        return scene

    game.read_scene = cards
    final, _ = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [point for point, _ in steps]
    downs = [row for row in game.logged("input") if row["action"] == "blacksmith_swipe_skills_down"]
    assert [(row["client_x"], row["client_y"]) for row in downs] == [(90, 54), (90, 54)]
    assert [(row["client_x"], row["client_y"]) for row in game.logged("drag_released")] == [(10, 54), (10, 54)]
    _, _, first, replacement, after_swipe, first_back, _, second_back, _ = (at for _, at in game.clicks)
    assert 1.5 <= replacement - first < 1.7
    assert 1.5 <= after_swipe - replacement < 2.3
    assert 5 <= first_back - after_swipe < 5.2
    assert empty_second_visit is not None and 5 <= second_back - empty_second_visit < 5.2


def test_skill_arrow_seen_only_during_interval_does_not_trigger_another_click():
    panel = skill_panel()
    steps = [
        (ENTER, activity(arrow=True)), (OPEN_SKILLS, skill_panel(arrow=True)),
        (SUBMIT_SKILL, panel), (LEAVE_SKILLS, activity(fever=True)), (FEVER, activity()),
    ]
    game = Game(steps, stop_on="blacksmith_fever_confirmed")
    read_scene = game.read_scene

    def residual_arrow(frame):
        scene = read_scene(frame)
        if scene is panel:
            elapsed = game.clock.now - game.clicks[-1][1]
            if 0.35 <= elapsed < 0.85:
                return skill_panel(arrow=True)
        return scene

    game.read_scene = residual_arrow
    final, _ = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [point for point, _ in steps]
    clicked_at, left_at = (at for point, at in game.clicks if point in (SUBMIT_SKILL, LEAVE_SKILLS))
    assert 5.85 <= left_at - clicked_at <= 6.05


@pytest.mark.parametrize(("after_open", "attempts", "response_seen"), [
    pytest.param(Page.ACTIVITY, 2, False, id="retry-limit"),
    pytest.param(Page.UNKNOWN, 1, False, id="only-two-consecutive-activity-frames"),
    pytest.param(Page.SKILLS, 1, True, id="one-panel-frame-disables-retry"),
])
def test_open_skills_retry_obeys_activity_stability_and_response(after_open, attempts, response_seen):
    normal = activity()
    game = Game([(ENTER, activity(arrow=True)), (OPEN_SKILLS, normal), (OPEN_SKILLS, normal)])
    read_scene = game.read_scene
    samples = 0

    def scene(frame):
        nonlocal samples
        observed = read_scene(frame)
        if observed is normal:
            samples += 1
            if after_open is Page.UNKNOWN and samples % 3 == 0:
                return Scene(Page.UNKNOWN)
            if after_open is Page.SKILLS and samples == 1:
                return skill_panel()
        return observed

    game.read_scene = scene
    final, _ = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.RECOGNITION_TIMEOUT
    assert game.points == [ENTER] + [OPEN_SKILLS] * attempts
    transition, = game.logged("click_transition")
    assert transition["attempts"] == attempts
    assert transition["response_seen"] is response_seen


@pytest.mark.parametrize("before_popup", [
    pytest.param([(OPEN_SKILLS, UPGRADE)], id="opening"),
    pytest.param([(OPEN_SKILLS, skill_panel(arrow=True)), (SUBMIT_SKILL, UPGRADE)], id="upgrading"),
    pytest.param([(OPEN_SKILLS, skill_panel()), (LEAVE_SKILLS, UPGRADE)], id="leaving"),
])
def test_skills_continue_on_the_panel_after_dismissing_a_levelup(before_popup):
    steps = [
        (ENTER, activity(arrow=True)), *before_popup,
        (CLOSE_UPGRADE, skill_panel(arrow=True)), (SUBMIT_SKILL, skill_panel()),
        (LEAVE_SKILLS, activity(fever=True)), (FEVER, activity()),
    ]
    game = Game(steps, stop_on="blacksmith_fever_confirmed")
    final, _ = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [point for point, _ in steps]
    assert game.clicks[-2][1] - game.clicks[-3][1] >= 5.0


def test_skill_levelup_returning_to_activity_resumes_sale_priority():
    steps = [
        (ENTER, activity(arrow=True)), (OPEN_SKILLS, UPGRADE),
        (CLOSE_UPGRADE, activity(count=40, arrow=True, fever=True)),
        (OPEN_STORAGE, STORAGE), (SELL, activity()),
    ]
    game = Game(steps, stop_on="blacksmith_sale_confirmed")
    final, _ = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [point for point, _ in steps]


def test_first_skill_panel_frame_disables_levelup_close_retry():
    panel = skill_panel(arrow=True)
    steps = [
        (ENTER, activity(arrow=True)), (OPEN_SKILLS, UPGRADE), (CLOSE_UPGRADE, panel),
        (SUBMIT_SKILL, skill_panel()), (LEAVE_SKILLS, activity(fever=True)), (FEVER, activity()),
    ]
    game = Game(steps, stop_on="blacksmith_fever_confirmed")
    first_panel_at = None
    read_scene = game.read_scene

    def delayed_panel(frame):
        nonlocal first_panel_at
        scene = read_scene(frame)
        if scene is panel:
            if first_panel_at is None:
                first_panel_at = game.clock.now
            elif game.clock.now - first_panel_at < 3.5:
                return UPGRADE
        return scene

    game.read_scene = delayed_panel
    final, _ = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [point for point, _ in steps]
    assert not game.logged("click_retry")


def test_skills_resume_from_a_fresh_arrow_after_network_recovery():
    panel = skill_panel(arrow=True)
    game = Game([
        (ENTER, activity(arrow=True)), (OPEN_SKILLS, panel),
        (SUBMIT_SKILL, panel), (SUBMIT_SKILL, skill_panel()),
        (LEAVE_SKILLS, activity()),
    ])
    send = game.click

    def disconnect_after_submit(window, point):
        send(window, point)
        if point == SUBMIT_SKILL:
            if game.points.count(SUBMIT_SKILL) == 1:
                game.loading_samples = 5
            else:
                assert game.logged("network_recovered")
        if point == LEAVE_SKILLS:
            game.control.request(StopReason.MANUAL_STOP)

    game.click = disconnect_after_submit
    final, statuses = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [ENTER, OPEN_SKILLS, SUBMIT_SKILL, SUBMIT_SKILL, LEAVE_SKILLS]
    assert OverlayActivityStatus.RECONNECTING in statuses


def test_recovery_from_skills_continues_on_the_returned_activity_page():
    panel = skill_panel(arrow=True)
    game = Game([
        (ENTER, activity(arrow=True)), (OPEN_SKILLS, panel),
        (SUBMIT_SKILL, activity(fever=True)), (FEVER, activity()),
    ], stop_on="blacksmith_fever_confirmed")
    send = game.click

    def disconnect_after_submit(window, point):
        send(window, point)
        if point == SUBMIT_SKILL:
            game.loading_samples = 5
        if point == FEVER:
            assert game.logged("network_recovered")

    game.click = disconnect_after_submit
    final, _ = game.run(skills=SKILLS)

    assert final.stop_reason is StopReason.MANUAL_STOP
    assert game.points == [ENTER, OPEN_SKILLS, SUBMIT_SKILL, FEVER]
