from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum


class RunState(str, Enum):
    IDLE = "idle"
    PREPARING = "preparing"
    ENTERING_STORE = "entering_store"
    SCANNING_TOP = "scanning_top"
    SCANNING_BOTTOM = "scanning_bottom"
    PURCHASING = "purchasing"
    REFRESHING = "refreshing"
    ENTERING_SANCTUARY = "entering_sanctuary"
    GROWING_PENGUINS = "growing_penguins"
    RETURNING_MAIN = "returning_main"
    EXPLORING_CHAOS = "exploring_chaos"
    BLACKSMITHING = "blacksmithing"
    STOPPED = "stopped"


class OverlayActivityStatus(str, Enum):
    STARTED = "已启动"
    REFRESHING = "刷新ing..."
    TRANSFERRING = "转运ing..."
    RECONNECTING = "重连中"
    NAVIGATING = "进入成长祭坛中"
    BUYING_PENGUINS = "购买企鹅中"
    RETURNING = "返回主界面中"
    RUNNING = "运行中"
    COMPLETED = "已完成"
    BLACKSMITH_ENTERING = "进入活动中"
    BLACKSMITH_WAITING = "等待收菜"
    BLACKSMITH_SELLING = "出售装备中"
    BLACKSMITH_CLAIMING_REWARDS = "领取任务奖励中"
    BLACKSMITH_FEVER_STARTING = "开启狂热中"
    BLACKSMITH_FEVER_RETRY = "狂热重试中"
    BLACKSMITH_CLOSING_ERROR = "关闭报错中"
    BLACKSMITH_DAILY_RESET = "跨日恢复中"
    BLACKSMITH_CLOSING_UPGRADE = "关闭升级弹窗中"
    BLACKSMITH_UPGRADING_SKILLS = "升级技能中"
    BLACKSMITH_CHALLENGE_STARTING = "开启挑战中"
    BLACKSMITH_CHALLENGING = "挑战进行中"
    BLACKSMITH_CHALLENGE_RETRY = "重新挑战中"
    STOPPED = "已停止"


class StopReason(str, Enum):
    BUDGET_COMPLETE = "budget_complete"
    REFRESH_STRATEGY_EXHAUSTED = "refresh_strategy_exhausted"
    MANUAL_STOP = "manual_stop"
    PURCHASE_FUNDS_INSUFFICIENT = "purchase_funds_insufficient"
    WINDOW_ABNORMAL = "window_abnormal"
    GAME_WINDOW_NOT_FOUND = "game_window_not_found"
    MULTIPLE_GAME_WINDOWS = "multiple_game_windows"
    INVALID_DISPLAY_GEOMETRY = "invalid_display_geometry"
    UNSUPPORTED_DISPLAY_RESOLUTION = "unsupported_display_resolution"
    DISPLAY_CHANGED = "display_changed"
    PERMISSION_REQUIRED = "permission_required"
    CAPTURE_FAILURE = "capture_failure"
    INPUT_FAILURE = "input_failure"
    RECOGNITION_TIMEOUT = "recognition_timeout"
    REFRESH_CLICK_UNACKNOWLEDGED = "refresh_click_unacknowledged"
    PURCHASE_RESULT_AMBIGUOUS = "purchase_result_ambiguous"
    REFRESH_BALANCE_MISMATCH = "refresh_balance_mismatch"
    SCROLL_VERIFICATION_FAILED = "scroll_verification_failed"
    CONFIG_INCOMPLETE = "config_incomplete"
    ENTRY_FAILURE = "entry_failure"
    INTERNAL_ERROR = "internal_error"
    PENGUIN_LIMIT_COMPLETE = "penguin_limit_complete"
    PENGUIN_FUNDS_COMPLETE = "penguin_funds_complete"
    CHAOS_COMPLETE = "chaos_complete"
    CHAOS_FAILED = "chaos_failed"
    CHAOS_UNSUPPORTED_STAGE = "chaos_unsupported_stage"
    CHAOS_STAGE_SWITCH_FAILED = "chaos_stage_switch_failed"
    CHAOS_UNKNOWN_CONTENT = "chaos_unknown_content"
    CHAOS_BATTLE_TIMEOUT = "chaos_battle_timeout"


NORMAL_COMPLETION = frozenset({
    StopReason.BUDGET_COMPLETE, StopReason.REFRESH_STRATEGY_EXHAUSTED,
    StopReason.PENGUIN_LIMIT_COMPLETE, StopReason.PENGUIN_FUNDS_COMPLETE,
    StopReason.CHAOS_COMPLETE,
})


@dataclass(frozen=True, slots=True)
class TargetTally:
    target_id: str
    display_name: str
    acquired: int = 0

    def incremented(self) -> "TargetTally":
        return replace(self, acquired=self.acquired + 1)


@dataclass(frozen=True, slots=True)
class RuntimeSnapshot:
    run_id: str
    state: RunState
    targets: tuple[TargetTally, ...]
    refresh_spent: int
    refresh_limit: int
    refreshes_without_mandatory_target: int = 0
    overlay_status: OverlayActivityStatus = OverlayActivityStatus.STARTED
    is_final: bool = False
    stop_reason: StopReason | None = None
    feature_id: str = "shop_refresh"
    purchases_completed: int = 0
    purchase_limit: int = 0
    rounds_completed: int = 0
    round_limit: int = 0
    defeats: int = 0

    @classmethod
    def chaos_run(cls, run_id: str, round_limit: int) -> "RuntimeSnapshot":
        return cls(run_id=run_id, state=RunState.PREPARING, targets=(),
                   refresh_spent=0, refresh_limit=0, feature_id="chaos", round_limit=round_limit,
                   overlay_status=OverlayActivityStatus.RUNNING)

    def with_chaos_round(self) -> "RuntimeSnapshot":
        if self.is_final:
            return self
        if self.feature_id != "chaos" or self.rounds_completed >= self.round_limit:
            raise ValueError("chaos round would exceed the configured limit")
        return replace(self, rounds_completed=self.rounds_completed + 1)

    def with_chaos_defeat(self) -> "RuntimeSnapshot":
        if self.is_final:
            return self
        if self.feature_id != "chaos":
            raise ValueError("defeat count is only available for chaos")
        return replace(self, defeats=self.defeats + 1)

    @classmethod
    def penguins(cls, run_id: str, purchase_limit: int) -> "RuntimeSnapshot":
        return cls(
            run_id=run_id, state=RunState.PREPARING, targets=(),
            refresh_spent=0, refresh_limit=0, feature_id="penguin_exchange",
            purchase_limit=purchase_limit,
        )

    def with_penguin_purchase(self) -> "RuntimeSnapshot":
        if self.is_final:
            return self
        if self.feature_id != "penguin_exchange" or self.purchases_completed >= self.purchase_limit:
            raise ValueError("penguin purchase would exceed the configured limit")
        return replace(self, purchases_completed=self.purchases_completed + 1)

    @classmethod
    def blacksmith_run(cls, run_id: str) -> "RuntimeSnapshot":
        return cls(run_id=run_id, state=RunState.PREPARING, targets=(),
                   refresh_spent=0, refresh_limit=0, feature_id="blacksmith")

    @classmethod
    def initial(
        cls,
        run_id: str,
        targets: tuple[tuple[str, str], ...],
        refresh_limit: int,
    ) -> "RuntimeSnapshot":
        return cls(
            run_id=run_id,
            state=RunState.PREPARING,
            targets=tuple(TargetTally(target_id, name) for target_id, name in targets),
            refresh_spent=0,
            refresh_limit=refresh_limit,
        )

    def transitioned(self, state: RunState) -> "RuntimeSnapshot":
        if self.is_final:
            return self
        return replace(self, state=state)

    def with_refresh_spent(self, amount: int) -> "RuntimeSnapshot":
        if self.is_final:
            return self
        return replace(self, refresh_spent=amount)

    def with_refreshes_without_mandatory_target(
        self,
        count: int,
    ) -> "RuntimeSnapshot":
        if self.is_final:
            return self
        if count < 0:
            raise ValueError("refreshes_without_mandatory_target must be non-negative")
        return replace(self, refreshes_without_mandatory_target=count)

    def with_overlay_status(
        self,
        status: OverlayActivityStatus,
    ) -> "RuntimeSnapshot":
        if self.is_final:
            return self
        return replace(self, overlay_status=status)

    def with_incremented_target(self, target_id: str) -> "RuntimeSnapshot":
        if self.is_final:
            return self
        found = False
        updated: list[TargetTally] = []
        for tally in self.targets:
            if tally.target_id == target_id:
                found = True
                updated.append(tally.incremented())
            else:
                updated.append(tally)
        if not found:
            raise KeyError(f"Unknown target: {target_id}")
        return replace(self, targets=tuple(updated))

    def finalized(self, reason: StopReason) -> "RuntimeSnapshot":
        if self.is_final:
            return self
        return replace(
            self,
            state=RunState.STOPPED,
            overlay_status=(OverlayActivityStatus.COMPLETED if reason in NORMAL_COMPLETION
                            else OverlayActivityStatus.STOPPED),
            is_final=True,
            stop_reason=reason,
        )
