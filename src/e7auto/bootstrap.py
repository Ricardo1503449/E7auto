"""Explicit feature selection and production service composition."""
from __future__ import annotations
import uuid
from e7auto.core.domain import RuntimeSnapshot, StopReason
from e7auto.runtime.session import RuntimeSession
from e7auto.runtime.stop_control import StopController
from e7auto.runtime.contracts import RunPolicy
from e7auto.features.blacksmith.flow import BlacksmithFlow
from e7auto.features.shop.flow import ShopFlow
from e7auto.features.penguin.flow import PenguinFlow
from e7auto.features.chaos.flow import ChaosFlow
from e7auto.resources.templates import TemplateRepository
from e7auto.runtime.dependencies import AutomationDependencies, SystemClock
from e7auto.runtime.network import NetworkService
from e7auto.vision.network import NetworkVision
from e7auto.vision.matching import TemplateMatcher
from e7auto.vision.candidates import CandidateCache

NORMAL_COMPLETION = frozenset({
    StopReason.BUDGET_COMPLETE, StopReason.REFRESH_STRATEGY_EXHAUSTED,
    StopReason.PENGUIN_LIMIT_COMPLETE, StopReason.PENGUIN_FUNDS_COMPLETE,
    StopReason.CHAOS_COMPLETE,
})
RUN_POLICY = RunPolicy(
    normal_completion=NORMAL_COMPLETION,
    expected_stops=NORMAL_COMPLETION | {
        StopReason.PURCHASE_FUNDS_INSUFFICIENT, StopReason.MANUAL_STOP,
        StopReason.GAME_WINDOW_NOT_FOUND, StopReason.MULTIPLE_GAME_WINDOWS,
    },
)


def create_network_service(config, templates, feature_id):
    """Use match for baseline network text and retain each scaled text path."""
    if feature_id not in {"shop", "penguin", "chaos", "blacksmith"}:
        raise ValueError(f"Unknown feature: {feature_id}")
    if config.network is None:
        raise ValueError("Production sessions require shared network configuration")
    matcher = TemplateMatcher(templates, CandidateCache(config.candidate_cache_mib * 1024 * 1024))
    detector = NetworkVision(config.network, matcher,
                            baseline_size=config.baseline_client_size,
                            scaled_text_search="locate_all" if feature_id == "chaos" else "match")
    return NetworkService(detector, clear_frames=config.network.clear_frames,
                          clear_ms=config.network.clear_ms, clear_cache=matcher.cache.clear)


def create_production_session(config, feature_id, overlay, logger, on_snapshot, control=None):
    """Called by the worker thread; native capture must never be imported at module scope."""
    if feature_id not in {"shop", "penguin", "chaos", "blacksmith"}:
        raise ValueError(f"Unknown feature: {feature_id}")
    templates = TemplateRepository(config)
    if feature_id == "shop":
        from e7auto.features.shop.vision import ShopVision
        vision = ShopVision(config, templates)
    elif feature_id == "penguin":
        from e7auto.features.penguin.vision import PenguinVision
        vision = PenguinVision(config, templates)
    elif feature_id == "blacksmith":
        from e7auto.features.blacksmith.vision import BlacksmithVision
        vision = BlacksmithVision(config, templates)
    else:
        from e7auto.features.chaos.vision import ChaosVision
        vision = ChaosVision(config, templates)
    from e7auto.platform.wgc_capture import WindowsGraphicsCaptureService
    from e7auto.platform.input import Win32WindowMessageInputService
    from e7auto.platform.windows import Win32RuntimeEnvironment, Win32WindowService

    capture = WindowsGraphicsCaptureService(
        logger=logger, frame_timeout_seconds=config.timing.capture_frame_timeout_ms / 1000,
        recovery_timeout_seconds=config.timing.capture_recovery_timeout_ms / 1000,
        rebuild_cooldown_seconds=config.timing.capture_rebuild_cooldown_ms / 1000,
        rebuild_window_seconds=config.timing.capture_rebuild_window_ms / 1000,
        rebuild_max_attempts=config.timing.capture_rebuild_max_attempts,
    )
    dependencies = AutomationDependencies(
        windows=Win32WindowService(),
        capture=capture,
        inputs=Win32WindowMessageInputService(on_input_complete=capture.mark_input_complete),
        overlay=overlay,
        vision=vision,
        network=create_network_service(config, templates, feature_id),
        clock=SystemClock(),
        logger=logger,
        runtime=Win32RuntimeEnvironment(),
    )
    return AutomationSession(config, dependencies, control if control is not None else StopController(), on_snapshot)

class AutomationSession:
    """Application facade with explicitly selected feature start requests."""
    def __init__(self, config, dependencies, control, on_snapshot):
        self._config = config
        self._dependencies = dependencies
        self._runner = RuntimeSession(dependencies, control, on_snapshot)

    def request_stop(self):
        self._runner.request_stop()

    def run(
        self,
        refresh_limit: int,
        run_id: str | None = None,
        enabled_optional_target_ids: frozenset[str] = frozenset(),
        *,
        continuous_refresh: bool = False,
    ) -> RuntimeSnapshot:
        if isinstance(refresh_limit, bool) or not isinstance(refresh_limit, int) or refresh_limit < 0:
            raise ValueError("refresh_limit must be a non-negative integer")
        run_id = run_id or uuid.uuid4().hex[:12]
        selectable_ids = {
            target.target_id for target in self._config.targets if target.user_selectable
        }
        unknown_optional_ids = set(enabled_optional_target_ids) - selectable_ids
        if unknown_optional_ids:
            raise ValueError(
                f"Unknown or non-selectable optional targets: {sorted(unknown_optional_ids)}"
            )
        enabled_target_ids = frozenset(
            target.target_id
            for target in self._config.targets
            if not target.user_selectable or target.target_id in enabled_optional_target_ids
        )
        initial = RuntimeSnapshot.initial(
            run_id,
            tuple((target.target_id, target.display_name) for target in self._config.targets),
            refresh_limit,
        )
        self._dependencies.logger.event(
            "refresh_mode",
            continuous_refresh=continuous_refresh,
        )
        self._dependencies.logger.event(
            "target_selection",
            enabled=",".join(sorted(enabled_target_ids)),
            disabled=",".join(sorted(selectable_ids - set(enabled_target_ids))),
        )
        return self._runner.run(
            initial,
            lambda control, publisher: ShopFlow(
                self._config, self._dependencies, control, publisher, enabled_target_ids,
                continuous_refresh=continuous_refresh,
            ),
            RUN_POLICY,
        )

    def run_penguins(self, purchase_limit: int, run_id: str | None = None) -> RuntimeSnapshot:
        if (isinstance(purchase_limit, bool) or not isinstance(purchase_limit, int)
                or not 0 <= purchase_limit <= 2_147_483_647):
            raise ValueError("purchase_limit must be a bounded non-negative integer")

        initial = RuntimeSnapshot.penguins(run_id or uuid.uuid4().hex[:12], purchase_limit)
        return self._runner.run(
            initial,
            lambda control, publisher: PenguinFlow(self._config, self._dependencies, control, publisher),
            RUN_POLICY,
        )

    def run_chaos(self, round_limit: int, run_id: str | None = None) -> RuntimeSnapshot:
        if type(round_limit) is not int or not 1 <= round_limit <= 2_147_483_647:
            raise ValueError("round_limit must be a bounded positive integer")
        initial = RuntimeSnapshot.chaos_run(run_id or uuid.uuid4().hex[:12], round_limit)
        return self._runner.run(
            initial, lambda control, publisher: ChaosFlow(self._config, self._dependencies, control, publisher),
            RUN_POLICY,
        )

    def run_blacksmith(self, run_id: str | None = None) -> RuntimeSnapshot:
        initial = RuntimeSnapshot.blacksmith_run(run_id or uuid.uuid4().hex[:12])
        return self._runner.run(
            initial, lambda control, publisher: BlacksmithFlow(self._config, self._dependencies, control, publisher),
            RUN_POLICY,
        )
