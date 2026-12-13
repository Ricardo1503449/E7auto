"""The persistent blacksmith activity and its guarded actions."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from e7auto.core.domain import OverlayActivityStatus as Status, RunState, StopReason
from e7auto.core.observations import Observation
from e7auto.core.ports import CachedGameFrame
from e7auto.features.blacksmith.configuration import BlacksmithConfig, TEMPLATE_PREFIX
from e7auto.features.blacksmith.vision import BlacksmithVision, Page, Scan, Scene
from e7auto.runtime.action_retry import Transition, click_and_wait, observation_signature
from e7auto.runtime.capture import RecoveryProbe
from e7auto.runtime.context import RuntimeContext
from e7auto.runtime.daily_reset import DailyResetHandler, DailyResetResult
from e7auto.runtime.dependencies import AutomationDependencies
from e7auto.runtime.snapshots import SnapshotPublisher
from e7auto.runtime.stop_control import StopController, StopExecution


_CHALLENGE_ACTIONS = {
    Page.CHALLENGE_PROMPT: "challenge_start",
    Page.CHALLENGE_RUNNING: "challenge_running",
    Page.CHALLENGE_FAILED: "challenge_retry",
    Page.CHALLENGE_SUCCESS: "challenge_confirm",
}

type Decision = tuple[str, Observation | None]
type SceneTransition = tuple[Transition[Decision], Observation | None]


class _ActivityPopup(Exception):
    """Leave an interrupted panel or transition without replaying its pending click."""

    def __init__(self, page: Page) -> None:
        super().__init__(page.name)
        self.page = page


@dataclass(slots=True)
class _SkillPanelState:
    swiped: bool = False
    no_arrow_since: float | None = None


@dataclass(slots=True)
class _PendingSale:
    """One submission keeps its deadline and count streak across dialog closes."""

    deadline: float
    sell_at: int
    below_threshold_frames: int = 0

    def reset(self) -> None:
        self.below_threshold_frames = 0

    def observe(self, scene: Scene) -> None:
        count = scene.storage_count
        if scene.page is Page.ACTIVITY and count is not None and count < self.sell_at:
            self.below_threshold_frames += 1
        else:
            self.reset()


def _decision_signature(decision: Decision) -> tuple[str, tuple[str, int, int] | None]:
    action, target = decision
    return action, observation_signature(target) if target is not None else None


class BlacksmithFlow:
    def __init__(
        self, config: BlacksmithConfig, dependencies: AutomationDependencies[BlacksmithVision],
        control: StopController, publisher: SnapshotPublisher,
    ) -> None:
        self._config = config
        self._runtime = RuntimeContext(config, dependencies, control, publisher)
        self._required_frames = max(3, config.timing.stable_frames)
        self._activity_title: Observation | None = None
        self._activity_frames = 0
        self._next_skill_click_at = 0.0
        self._next_reward_click_at: float | None = None
        self._reward_absent_seconds = 0.0
        self._last_reward_absent_at: float | None = None
        self._fever_attempts = 0
        self._fever_retry_at = 0.0

    def cached_game_frame(self) -> CachedGameFrame | None:
        return self._runtime.cached_game_frame()

    def release_cached_game_frame(self) -> None:
        self._runtime.release_cached_game_frame()

    def finish_normal_run(self, reason: StopReason) -> None:
        """This continuous feature has no automatic return navigation."""

    def execute(self) -> None:
        runtime = self._runtime
        vision = runtime.deps.vision
        runtime.prepare()
        self._status(Status.BLACKSMITH_ENTERING)
        home = runtime.wait_startup_icon("blacksmith_home_entry", vision.home_entry, minimum_stable_frames=3)
        self._enter_activity(home)
        runtime.transition(RunState.BLACKSMITHING)
        while True:
            self._status(Status.BLACKSMITH_WAITING)
            try:
                self._run_activity()
            except _ActivityPopup as popup:
                self._reset_activity()
                if popup.page is Page.DATE_CHANGE:
                    self._recover_date_change()
                # Progress messages are handled by the activity loop on fresh frames.

    def _enter_activity(self, home: Observation) -> None:
        runtime = self._runtime
        vision = runtime.deps.vision
        arrival = runtime.enter_with_retry(
            entry_name="blacksmith", main=home, main_detector=vision.home_entry,
            destination_name="blacksmith_activity", destination_detector=vision.entry_destination,
            click_action="blacksmith_enter",
        )
        if arrival.object_id == TEMPLATE_PREFIX + "activity_title":
            self._activity_title = arrival

    def _recover_date_change(self) -> None:
        runtime = self._runtime
        vision = runtime.deps.vision
        self._status(Status.BLACKSMITH_DAILY_RESET)
        home = None

        def home_entry(frame: object) -> Observation | None:
            nonlocal home
            home = runtime.vision_call(vision.home_entry, frame)
            return home

        handler = DailyResetHandler(runtime, self._config.daily_reset, vision.daily_control, home_entry)
        if handler.wait_for_ready(vision.entry_destination) is DailyResetResult.HOME:
            # The shared handler has already confirmed this entry on the latest home frame.
            assert home is not None
            self._next_reward_click_at = None
            self._reward_absent_seconds = 0.0
            self._status(Status.BLACKSMITH_ENTERING)
            self._enter_activity(home)

    def _run_activity(self) -> None:
        runtime = self._runtime
        while True:
            action, observation = self._wait(
                "activity", self._activity_action, self._config.timing.entry_timeout_ms,
                watch_activity=True,
            )
            if action == "progress":
                assert observation is not None
                self._dismiss_progress(observation)
            elif action == "upgrade":
                assert observation is not None
                self._dismiss_upgrade(observation)
            elif action == "claim_reward":
                assert observation is not None
                self._status(Status.BLACKSMITH_CLAIMING_REWARDS)
                runtime.click("blacksmith_claim_reward", observation.anchor)
                self._next_reward_click_at = runtime.deps.clock.monotonic() + self._config.reward_click_interval_ms / 1000
            elif action == "sell":
                assert observation is not None
                self._sell(observation)
            elif action == "skills":
                assert observation is not None
                self._upgrade_skills(observation)
            elif action == "challenge_open" or action in _CHALLENGE_ACTIONS.values():
                self._run_challenge(action, observation)
            elif action == "fever":
                assert observation is not None
                self._activate_fever(observation)

    def _status(self, status: Status) -> None:
        publisher = self._runtime.publisher
        if publisher.snapshot.overlay_status is not status:
            publisher.mutate(lambda snapshot: snapshot.with_overlay_status(status))

    def _reset_activity(self) -> None:
        self._activity_title = None
        self._activity_frames = 0
        self._last_reward_absent_at = None

    def _observe_scene(
        self, frame: object, scan: Scan, confirmed_activity: Observation | None = None, *,
        handle_progress: bool = False,
    ) -> Scene:
        runtime = self._runtime
        scene = runtime.vision_call(runtime.deps.vision.scene, frame, confirmed_activity, scan)
        if scene.page is Page.DATE_CHANGE or (scene.page is Page.PROGRESS_CHANGED and not handle_progress):
            if runtime.handling_network:
                return Scene(Page.UNKNOWN)
            raise _ActivityPopup(scene.page)
        return scene

    def _read_scene(self, frame: object, scan: Scan, *, handle_progress: bool = False) -> Scene:
        scene = self._observe_scene(frame, scan, self._activity_title, handle_progress=handle_progress)
        if scene.page is not Page.ACTIVITY:
            self._reset_activity()
        elif self._activity_title is None:
            self._activity_frames += 1
            if self._activity_frames >= self._required_frames:
                self._activity_title = scene.title
        return scene

    def _wait(
        self, stage: str, choose: Callable[[Scene], Decision | None], timeout_ms: int | None,
        *, sale: _PendingSale | None = None, watch_activity: bool = False,
        detector: Callable[[object], Scene] | None = None,
    ) -> Decision:
        runtime = self._runtime
        timeout = timeout_ms / 1000 if timeout_ms is not None else float("inf")
        deadline = sale.deadline if sale is not None else runtime.active_monotonic() + timeout
        scan = Scan.STORAGE_COUNT if sale is not None else Scan.FULL
        required = self._required_frames
        previous = None
        stable = 0
        fever_clear_frames = 0

        def reset() -> None:
            nonlocal previous, stable, fever_clear_frames
            previous, stable, fever_clear_frames = None, 0, 0
            self._reset_activity()
            if sale is not None:
                sale.reset()

        def observe(frame: object) -> tuple[Decision, bool] | None:
            nonlocal previous, stable, fever_clear_frames, deadline
            if runtime.handling_network:
                return None
            if detector is None:
                scene = self._read_scene(frame, scan, handle_progress=True)
            else:
                scene = runtime.vision_call(detector, frame)
            activity_confirmed = self._activity_title is not None
            if sale is not None:
                sale.observe(scene)
                if activity_confirmed and sale.below_threshold_frames >= required:
                    return ("sold", scene.title), False
            if watch_activity:
                if activity_confirmed and scene.fever_full is None:
                    fever_clear_frames += 1
                else:
                    fever_clear_frames = 0
                now = runtime.active_monotonic()
                if activity_confirmed and now < deadline:
                    # An open activity remains valid while its transient controls settle.
                    deadline = now + timeout
            fever_confirmed = self._fever_attempts > 0 and fever_clear_frames >= required
            decision = choose(scene)
            if decision is None:
                previous, stable = None, 0
                return None
            action = decision[0]
            stable = stable + 1 if action == previous else 1
            previous = action
            if scene.page is Page.ACTIVITY and not activity_confirmed:
                return None
            if (action == "claim_reward" and self._next_reward_click_at is not None
                    and sampled_at < self._next_reward_click_at):
                return ("idle", scene.title), fever_confirmed
            if action in ("skills", "challenge_running", "fever"):
                return decision, fever_confirmed
            if stable >= required:
                return decision, fever_confirmed
            if fever_confirmed:
                return ("idle", scene.title), True
            return None

        probe = RecoveryProbe(observe, reset)
        while runtime.active_monotonic() < deadline:
            runtime.control.checkpoint()
            sampled_at = runtime.deps.clock.monotonic()
            result = probe.capture(runtime)
            runtime.control.checkpoint()
            remaining = deadline - runtime.active_monotonic()
            if remaining <= 0:
                break
            if result is not None:
                decision, fever_confirmed = result
                if fever_confirmed:
                    self._fever_attempts = 0
                    self._fever_retry_at = 0.0
                    runtime.deps.logger.event("blacksmith_fever_confirmed")
                if decision[0] != "idle":
                    return decision
                # Keep the current activity confirmation while waiting for a transient control.
                self._status(Status.BLACKSMITH_WAITING if self._next_reward_click_at is None
                             else Status.BLACKSMITH_CLAIMING_REWARDS)
            runtime.deps.clock.sleep(self._config.timing.poll_interval_ms / 1000)
        runtime.control.checkpoint()
        raise StopExecution(StopReason.RECOGNITION_TIMEOUT, f"blacksmith timeout: {stage}")

    @staticmethod
    def _upgrade_action(scene: Scene) -> Decision | None:
        if scene.page is Page.LEVELUP and scene.control is not None:
            return "upgrade", scene.control
        return None

    def _dialog_action(self, scene: Scene) -> Decision | None:
        if scene.page is Page.PROGRESS_CHANGED and scene.control is not None:
            return "progress", scene.control
        return self._upgrade_action(scene)

    def _activity_action(self, scene: Scene) -> Decision | None:
        if scene.page is not Page.ACTIVITY:
            return self._dialog_action(scene) or self._challenge_action(scene)
        reward = self._reward_action(scene)
        if reward is not None:
            return reward
        sale_source = self._sale_source(scene)
        if sale_source is not None:
            return "sell", sale_source
        if scene.skill_arrow is not None:
            return "skills", scene.title
        if scene.challenge_ready is not None:
            return "challenge_open", scene.challenge_ready
        if scene.fever_full is not None:
            if self._fever_attempts and self._runtime.active_monotonic() < self._fever_retry_at:
                return None
            return "fever", scene.fever_full
        return "idle", scene.title

    def _reward_action(self, scene: Scene) -> Decision | None:
        if scene.reward_ready is not None:
            self._reward_absent_seconds = 0.0
            self._last_reward_absent_at = None
            return "claim_reward", scene.reward_ready
        if self._next_reward_click_at is None:
            return None
        if self._activity_title is not None:
            now = self._runtime.active_monotonic()
            if self._last_reward_absent_at is not None:
                self._reward_absent_seconds += now - self._last_reward_absent_at
            self._last_reward_absent_at = now
            if self._reward_absent_seconds >= self._config.reward_clear_ms / 1000:
                self._next_reward_click_at = None
                self._last_reward_absent_at = None
                self._reward_absent_seconds = 0.0
                return None
        return "idle", scene.title

    def _sale_source(self, scene: Scene) -> Observation | None:
        if (scene.page is Page.ACTIVITY and scene.storage_count is not None
                and scene.storage_count >= self._config.storage_count.sell_at):
            return scene.title
        return None

    def _click_scene_transition(
        self, initial: Observation, *, name: str, stage: str,
        click: Callable[[Observation], None], observe_scene: Callable[[Scene], SceneTransition],
        scan: Scan = Scan.PAGE_ONLY, sale: _PendingSale | None = None,
        target_signature: Callable[[Observation], object] = observation_signature,
        single_success: Callable[[Decision], bool] | None = None,
        handle_progress: bool = False,
    ) -> Decision:
        runtime = self._runtime
        self._reset_activity()
        if sale is not None:
            scan = Scan.STORAGE_COUNT
            sale.reset()
        retry_target: Observation | None = None

        def observe(frame: object) -> Transition[Decision]:
            nonlocal retry_target
            scene = self._observe_scene(frame, scan, handle_progress=handle_progress)
            if sale is not None:
                sale.observe(scene)
            response, retry_target = observe_scene(scene)
            # The shared retry checks stability across fresh frames at the new location.
            if retry_target is not None and retry_target.object_id != initial.object_id:
                retry_target = None
            return response

        def source(_frame: object) -> Observation | None:
            # The shared loop calls source after observe on the same frame.
            return retry_target

        decision = click_and_wait(
            runtime, name=name, stage=stage, initial=initial, click=click, source=source,
            observe=observe, signature=_decision_signature, target_signature=target_signature,
            timeout_ms=self._config.timing.dialog_timeout_ms,
            stable_frames=self._required_frames, single_success=single_success,
            outer_deadline=sale.deadline if sale is not None else None,
            reset_observation=sale.reset if sale is not None else None,
        )
        if decision[0] == "activity":
            self._activity_title = decision[1]
        return decision

    def _dismiss_progress(self, close: Observation, *, sale: _PendingSale | None = None) -> None:
        self._status(Status.BLACKSMITH_CLOSING_ERROR)

        def after_close(scene: Scene) -> SceneTransition:
            if scene.page is Page.ACTIVITY:
                return Transition(("activity", scene.title)), None
            if scene.page is Page.PROGRESS_CHANGED:
                return Transition(), scene.control
            if scene.page is Page.LEVELUP:
                return Transition(self._upgrade_action(scene), responded=True), None
            return Transition(blocked=True), None

        action, target = self._click_scene_transition(
            close, name="blacksmith_close_progress", stage="return after error dialog",
            click=lambda target: self._runtime.click("blacksmith_close_progress", target.anchor),
            observe_scene=after_close, handle_progress=True, sale=sale,
        )
        self._status(Status.BLACKSMITH_SELLING if sale is not None else Status.BLACKSMITH_WAITING)
        if action == "upgrade":
            assert target is not None
            self._dismiss_upgrade(target, sale=sale)

    def _dismiss_upgrade(
        self, close: Observation, *, return_panel: Page | None = None, sale: _PendingSale | None = None,
    ) -> Decision:
        runtime = self._runtime
        previous_status = runtime.publisher.snapshot.overlay_status
        self._status(Status.BLACKSMITH_CLOSING_UPGRADE)
        if sale is not None and runtime.active_monotonic() >= sale.deadline:
            raise StopExecution(StopReason.RECOGNITION_TIMEOUT, "blacksmith timeout: sale result")

        def after_close(scene: Scene) -> SceneTransition:
            if scene.page is Page.ACTIVITY:
                return Transition(("activity", scene.title)), None
            if scene.page is Page.STORAGE:
                storage = ("storage", scene.control) if return_panel is Page.STORAGE else None
                return Transition(storage, responded=True), None
            if scene.page is Page.SKILLS and return_panel is Page.SKILLS:
                return Transition(("skills", scene.title)), None
            if scene.page is Page.LEVELUP:
                return Transition(), scene.control
            return Transition(blocked=True), None

        result = self._click_scene_transition(
            close, name="blacksmith_dismiss_levelup", stage="return after upgrade",
            click=lambda target: runtime.click("blacksmith_dismiss_levelup", target.anchor),
            observe_scene=after_close, sale=sale,
        )
        self._status(previous_status)
        return result

    def _sell(self, source: Observation) -> None:
        runtime = self._runtime
        self._status(Status.BLACKSMITH_SELLING)

        def storage_or_upgrade(scene: Scene) -> SceneTransition:
            if scene.page is Page.STORAGE:
                return Transition(("storage", scene.control)), None
            if scene.page is Page.LEVELUP:
                return Transition(self._upgrade_action(scene), responded=True), None
            if scene.page is Page.ACTIVITY:
                return Transition(), self._sale_source(scene)
            return Transition(blocked=True), None

        action, target = self._click_scene_transition(
            source, name="blacksmith_open_storage", stage="storage dialog",
            click=lambda _target: runtime.click("blacksmith_open_storage", self._config.storage_click),
            observe_scene=storage_or_upgrade, scan=Scan.STORAGE_COUNT, target_signature=lambda _: Page.ACTIVITY,
        )
        if action == "upgrade":
            assert target is not None
            action, target = self._dismiss_upgrade(target, return_panel=Page.STORAGE)
            if action == "activity":
                return
        assert target is not None
        runtime.click("blacksmith_sell_all", target.anchor)

        timeout = self._config.timing.purchase_result_timeout_ms
        sale = _PendingSale(runtime.active_monotonic() + timeout / 1000, self._config.storage_count.sell_at)
        while sale.below_threshold_frames < self._required_frames:
            action, target = self._wait("sale result", self._dialog_action, timeout, sale=sale)
            if action == "sold":
                break
            assert target is not None
            if action == "progress":
                self._dismiss_progress(target, sale=sale)
            else:
                self._dismiss_upgrade(target, return_panel=Page.STORAGE, sale=sale)
        runtime.deps.logger.event("blacksmith_sale_confirmed")

    def _upgrade_skills(self, activity_title: Observation) -> None:
        settings = self._config.skills
        assert settings is not None
        runtime = self._runtime
        self._status(Status.BLACKSMITH_UPGRADING_SKILLS)

        def after_open(scene: Scene) -> SceneTransition:
            if scene.page is Page.SKILLS:
                return Transition(("skills", scene.title)), None
            if scene.page is Page.LEVELUP:
                return Transition(self._upgrade_action(scene), responded=True), None
            if scene.page is Page.ACTIVITY:
                return Transition(), scene.title
            return Transition(blocked=True), None

        action, target = self._click_scene_transition(
            activity_title, name="blacksmith_open_skills", stage="skill panel",
            click=lambda _: runtime.click("blacksmith_open_skills", settings.open_click),
            observe_scene=after_open, target_signature=lambda _: Page.ACTIVITY,
        )
        panel = _SkillPanelState()
        while action != "activity":
            if action == "upgrade":
                assert target is not None
                action, target = self._dismiss_upgrade(target, return_panel=Page.SKILLS)
                continue
            if action == "leave_skills":
                assert target is not None
                action, target = self._leave_skills(target)
                continue
            if action == "submit_skill":
                assert target is not None
                runtime.click("blacksmith_upgrade_skill", target.anchor)
                self._next_skill_click_at = runtime.deps.clock.monotonic() + settings.submit_interval_ms / 1000
            elif action == "swipe_skills":
                arrow = self._swipe_skills(panel)
                if arrow is not None:
                    action, target = "submit_skill", arrow
                    continue
            action, target = self._wait_skill_action(panel)

    def _swipe_skills(self, panel: _SkillPanelState) -> Observation | None:
        settings = self._config.skills
        assert settings is not None
        runtime = self._runtime
        detect = runtime.deps.vision.skill_control
        arrow = None

        def on_panel(frame: object) -> bool:
            nonlocal arrow
            if runtime.vision_call(runtime.deps.vision.daily_control, frame, "date_change_title") is not None:
                raise _ActivityPopup(Page.DATE_CHANGE)
            if runtime.vision_call(detect, frame, "panel") is None:
                return False
            if not panel.swiped:
                # The last frame before pressing can already show a purchasable card.
                arrow = runtime.vision_call(detect, frame, "card_arrow")
                if arrow is not None:
                    return False
                panel.swiped = True
            return True

        completed = runtime.drag(
            "blacksmith_swipe_skills", settings.drag_start, settings.drag_end,
            duration_ms=settings.drag_duration_ms, step_ms=settings.drag_step_ms,
            frame_guard=on_panel, frame_check_ms=None,
        )
        if not completed:
            panel.no_arrow_since = None
        if arrow is not None:
            return arrow
        runtime.deps.clock.sleep(self._config.timing.poll_interval_ms / 1000)
        return None

    def _leave_skills(self, back: Observation) -> Decision:
        settings = self._config.skills
        assert settings is not None
        runtime = self._runtime

        def after_close(scene: Scene) -> SceneTransition:
            if scene.page is Page.ACTIVITY:
                return Transition(("activity", scene.title)), None
            if scene.page is Page.LEVELUP:
                return Transition(self._upgrade_action(scene), responded=True), None
            if scene.page is Page.SKILLS:
                return Transition(), scene.control
            return Transition(blocked=True), None

        return self._click_scene_transition(
            back, name="blacksmith_leave_skills", stage="return from skill panel",
            click=lambda _: runtime.click("blacksmith_leave_skills", settings.back_click),
            observe_scene=after_close, scan=Scan.SKILL_BACK,
        )

    def _wait_skill_action(self, panel: _SkillPanelState) -> Decision:
        settings = self._config.skills
        assert settings is not None
        runtime = self._runtime
        swipe_after_seconds = settings.swipe_after_ms / 1000
        no_arrow_seconds = settings.no_arrow_ms / 1000
        deadline = runtime.active_monotonic() + self._config.timing.entry_timeout_ms / 1000 + no_arrow_seconds
        upgrade_frames = 0

        def reset() -> None:
            nonlocal upgrade_frames
            panel.no_arrow_since = None
            upgrade_frames = 0
            self._reset_activity()

        def observe(frame: object) -> Decision | None:
            nonlocal upgrade_frames
            if runtime.handling_network:
                return None
            scene = self._read_scene(frame, Scan.SKILL_OPTIONS)
            upgrade = self._upgrade_action(scene)
            upgrade_frames = upgrade_frames + 1 if upgrade is not None else 0
            if scene.page is not Page.SKILLS:
                panel.no_arrow_since = None
                if self._activity_title is not None:
                    return "activity", scene.title
                if upgrade_frames >= self._required_frames:
                    return upgrade
                return None
            if scene.skill_arrow is not None:
                panel.no_arrow_since = None
                return "submit_skill", scene.skill_arrow
            now = runtime.active_monotonic()
            if panel.no_arrow_since is None:
                panel.no_arrow_since = now
            absent_seconds = now - panel.no_arrow_since
            if not panel.swiped:
                if absent_seconds >= swipe_after_seconds:
                    return "swipe_skills", scene.title
                return None
            if scene.control is not None and absent_seconds >= no_arrow_seconds:
                return "leave_skills", scene.control
            return None

        probe = RecoveryProbe(observe, reset)
        while runtime.active_monotonic() < deadline:
            runtime.control.checkpoint()
            sampled_at = runtime.deps.clock.monotonic()
            result = probe.capture(runtime)
            runtime.control.checkpoint()
            remaining = deadline - runtime.active_monotonic()
            if remaining <= 0:
                break
            if result is not None:
                # Keep observing during the click interval, including gaps as cards shift.
                if result[0] not in ("submit_skill", "swipe_skills") or sampled_at >= self._next_skill_click_at:
                    return result
            runtime.deps.clock.sleep(self._config.timing.poll_interval_ms / 1000)
        runtime.control.checkpoint()
        raise StopExecution(StopReason.RECOGNITION_TIMEOUT, "blacksmith timeout: skill panel options")

    @staticmethod
    def _challenge_action(scene: Scene) -> Decision | None:
        action = _CHALLENGE_ACTIONS.get(scene.page)
        if action is not None:
            return action, scene.control
        return None

    def _run_challenge(self, action: str, target: Observation | None) -> None:
        settings = self._config.challenge
        runtime = self._runtime
        clicks = {
            "challenge_open": settings.open_click,
            "challenge_start": settings.start_click,
            "challenge_retry": settings.retry_click,
            "challenge_confirm": settings.confirm_click,
        }
        while action != "activity":
            if action == "upgrade":
                assert target is not None
                self._dismiss_upgrade(target)
                break
            if action == "challenge_running":
                self._status(Status.BLACKSMITH_CHALLENGING)
                # A round can outlast any dialog timeout. Ignore the shared title and
                # read only result buttons, including on fresh frames after recovery.
                action, target = self._wait(
                    "challenge result", self._challenge_action, timeout_ms=None,
                    detector=runtime.deps.vision.challenge_result,
                )
                continue
            if action == "challenge_retry":
                self._status(Status.BLACKSMITH_CHALLENGE_RETRY)
            elif action in ("challenge_open", "challenge_start"):
                self._status(Status.BLACKSMITH_CHALLENGE_STARTING)
            assert target is not None
            name = "blacksmith_" + action
            action, target = self._click_scene_transition(
                target, name=name, stage=action,
                click=lambda _: runtime.click(name, clicks[action]),
                observe_scene=lambda scene: self._after_challenge_click(action, scene),
                scan=Scan.CHALLENGE_READY if action == "challenge_open" else Scan.PAGE_ONLY,
                single_success=lambda decision: decision[0] == "challenge_running",
            )
        self._status(Status.BLACKSMITH_WAITING)

    def _after_challenge_click(self, action: str, scene: Scene) -> SceneTransition:
        if action in ("challenge_open", "challenge_confirm"):
            if scene.page is Page.LEVELUP:
                return Transition(self._upgrade_action(scene), responded=True), None
            if scene.page is Page.ACTIVITY:
                if action == "challenge_confirm":
                    return Transition(("activity", scene.title)), None
                return Transition(), scene.challenge_ready

        next_action = self._challenge_action(scene)
        if next_action is None:
            return Transition(blocked=True), None
        if next_action[0] == action:
            # The previous failure dialog can linger after pressing retry.
            return Transition(), scene.control
        if action == "challenge_confirm" or (
            scene.page is Page.CHALLENGE_PROMPT and action != "challenge_open"
        ):
            return Transition(blocked=True), None
        return Transition(next_action), None

    def _activate_fever(self, target: Observation) -> None:
        runtime = self._runtime
        retry = self._fever_attempts > 0
        self._status(Status.BLACKSMITH_FEVER_RETRY if retry else Status.BLACKSMITH_FEVER_STARTING)
        attempt = self._fever_attempts + 1
        runtime.click("blacksmith_activate_fever", target.anchor, attempt=attempt, retry=retry)
        self._fever_attempts = attempt
        self._fever_retry_at = runtime.active_monotonic() + self._config.fever_retry_ms / 1000
