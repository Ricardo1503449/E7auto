from __future__ import annotations

from pathlib import Path
import json
import threading

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget
import pytest

from e7auto.core.types import Rect
from e7auto.configuration.loader import load_config
from e7auto.core.domain import OverlayActivityStatus, RunState, RuntimeSnapshot, StopReason, TargetTally
from e7auto.ui.position import OverlayPositionStore, SavedOverlayPosition
from e7auto.ui import OverlayCommand, StatsOverlay
from tests.helpers import make_config
from tests.helpers.paths import ROOT
import e7auto.ui.overlay as overlay_module


@pytest.mark.parametrize("feature", ["shop", "penguin", "chaos", "blacksmith"])
def test_stop_button_requires_expanded_panel_and_resets_each_run(feature):
    application = QApplication.instance() or QApplication([])
    overlay = StatsOverlay()
    configure = {"shop": overlay.configure, "penguin": overlay.configure_penguins,
                 "chaos": overlay.configure_chaos, "blacksmith": overlay.configure_blacksmith}[feature]
    initial = {"shop": RuntimeSnapshot.initial("stop", (), 3),
               "penguin": RuntimeSnapshot.penguins("stop", 2),
               "chaos": RuntimeSnapshot.chaos_run("stop", 2),
               "blacksmith": RuntimeSnapshot.blacksmith_run("stop")}[feature]
    requests = []
    overlay.stop_requested.connect(lambda: requests.append(True))
    try:
        configure(make_config())
        overlay.show()
        overlay.update_snapshot(initial)
        application.processEvents()
        expanded_size = overlay.size()
        stop = overlay._stop_button
        assert all(not widget.toolTip() for widget in [overlay, *overlay.findChildren(QWidget)])
        assert stop.size() == overlay._collapse_button.size()
        assert stop.x() == overlay._collapse_button.x()
        assert stop.y() > overlay._collapse_button.geometry().bottom()
        assert "background: #c62828" in overlay.styleSheet()
        assert all(not stop.geometry().intersects(label.geometry())
                   for label in overlay.findChildren(QLabel) if label.isVisible())

        overlay._collapse_button.click()
        assert overlay._collapsed_icon.isVisible()
        assert overlay.toolTip() == ""
        assert not stop.isVisible()
        assert not requests
        QTest.mouseClick(overlay, Qt.MouseButton.LeftButton, pos=overlay.rect().center())
        assert stop.isVisible() and stop.isEnabled()
        QTest.mouseClick(stop, Qt.MouseButton.LeftButton)
        assert requests == [True]
        assert not stop.isEnabled()
        assert overlay._stop_button.toolTip() == ""
        assert overlay._stop_button.accessibleDescription() == "正在停止…"
        overlay.update_snapshot(initial.with_overlay_status(OverlayActivityStatus.RECONNECTING))
        stop.click()
        assert requests == [True] and not stop.isEnabled()
        assert overlay._stop_button.toolTip() == ""
        assert overlay._stop_button.accessibleDescription() == "正在停止…"
        overlay.update_snapshot(initial.finalized(StopReason.MANUAL_STOP))
        assert not stop.isEnabled() and overlay._close_button.isVisible()
        assert overlay.size() == expanded_size
        configure(make_config())
        overlay.update_snapshot(initial)
        assert stop.isEnabled() and not overlay._close_button.isVisible()
    finally:
        overlay.close()
        application.processEvents()


def test_blacksmith_overlay_shows_only_elapsed_and_status_across_runs(qt_application):
    overlay = StatsOverlay()
    config = make_config()
    overlay.configure(config)
    overlay.show()
    overlay.configure_blacksmith(config)
    overlay.start_elapsed_timer()
    initial = RuntimeSnapshot.blacksmith_run("forge")
    overlay.update_snapshot(initial)
    qt_application.processEvents()

    def visible_labels():
        return [label for label in overlay.findChildren(QLabel) if label.isVisible()]

    assert visible_labels() == [overlay._elapsed, overlay._status]
    assert overlay._stop_button.geometry().bottom() < overlay._panel.height()
    expanded = overlay.size()
    for status in (OverlayActivityStatus.BLACKSMITH_CLOSING_UPGRADE, OverlayActivityStatus.BLACKSMITH_UPGRADING_SKILLS,
                   OverlayActivityStatus.BLACKSMITH_CLAIMING_REWARDS, OverlayActivityStatus.BLACKSMITH_FEVER_STARTING,
                   OverlayActivityStatus.BLACKSMITH_FEVER_RETRY, OverlayActivityStatus.BLACKSMITH_CLOSING_ERROR,
                   OverlayActivityStatus.BLACKSMITH_DAILY_RESET,
                   OverlayActivityStatus.BLACKSMITH_CHALLENGE_STARTING, OverlayActivityStatus.BLACKSMITH_CHALLENGING,
                   OverlayActivityStatus.BLACKSMITH_CHALLENGE_RETRY,
                   OverlayActivityStatus.RECONNECTING):
        overlay.update_snapshot(initial.with_overlay_status(status))
        qt_application.processEvents()
        assert overlay._status.text() == f"当前状态：{status.value}"
        assert overlay._status.sizeHint().width() <= overlay._status.width()
        assert overlay.size() == expanded
    assert overlay._elapsed_timer.isActive()

    overlay.update_snapshot(initial.finalized(StopReason.MANUAL_STOP))
    overlay.stop_elapsed_timer()
    assert overlay._status.text() == "当前状态：已停止"
    assert not overlay._elapsed_timer.isActive()
    assert overlay._close_button.isVisible()

    overlay.configure(config)
    assert overlay._currency.isVisible()
    assert overlay._no_target.isVisible()


@pytest.mark.parametrize("miss_count", [50, 100, 9_999_999, 2_147_483_647 // 3])
def test_stats_overlay_keeps_one_size_for_all_runtime_values(miss_count) -> None:
    application = QApplication.instance() or QApplication([])
    overlay = StatsOverlay()
    config = make_config(include_friendship=True)
    overlay.configure(config)
    targets = tuple(
        (target.target_id, target.display_name) for target in config.targets
    )
    initial = RuntimeSnapshot.initial("fixed-size", targets, 1)
    maximum = RuntimeSnapshot(
        run_id="fixed-size",
        state=RunState.REFRESHING,
        targets=tuple(
            TargetTally(target_id, display_name, 9_999_999)
            for target_id, display_name in targets
        ),
        refresh_spent=9_999_999,
        refresh_limit=9_999_999,
        refreshes_without_mandatory_target=miss_count,
        overlay_status=OverlayActivityStatus.REFRESHING,
    )

    try:
        overlay.show()
        overlay.update_snapshot(initial)
        application.processEvents()
        fixed_size = overlay.size()

        overlay.start_elapsed_timer()
        assert overlay._format_elapsed(3_661) == "已耗时：1时1分1秒"

        overlay.update_snapshot(maximum)
        application.processEvents()
        assert overlay.size() == fixed_size
        assert overlay._no_target.text() == f"已经{miss_count}次未出货"
        assert overlay._status.text() == "当前状态：刷新ing..."

        reconnecting = maximum.with_overlay_status(OverlayActivityStatus.RECONNECTING)
        overlay.update_snapshot(reconnecting)
        application.processEvents()
        assert overlay._status.text() == "当前状态：重连中"
        assert overlay.size() == fixed_size

        overlay.update_snapshot(maximum.finalized(StopReason.REFRESH_STRATEGY_EXHAUSTED))
        overlay.stop_elapsed_timer()
        application.processEvents()
        assert overlay.size() == fixed_size
        assert not overlay._elapsed_timer.isActive()
        assert overlay.isVisible()
        assert overlay._status.text() == "当前状态：已停止"
        assert overlay._stop_button.toolTip() == ""
        assert overlay._stop_button.accessibleDescription() == "已停止"
        assert all(label.sizeHint().width() <= label.width() for label in overlay.findChildren(QLabel))
    finally:
        overlay.close()
        application.processEvents()


def test_stats_overlay_close_button_is_available_only_after_stop() -> None:
    application = QApplication.instance() or QApplication([])
    overlay = StatsOverlay()
    config = make_config()
    targets = tuple(
        (target.target_id, target.display_name) for target in config.targets
    )
    try:
        overlay.configure(config)
        overlay.show()
        initial = RuntimeSnapshot.initial("dismiss-overlay", targets, 0)
        overlay.update_snapshot(initial)
        application.processEvents()

        button = overlay.findChild(QPushButton, "overlayCloseButton")
        panel = overlay.findChild(QWidget, "panel")
        assert button is not None
        assert panel is not None
        assert not button.isVisible()
        assert not overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        overlay.update_snapshot(initial.finalized(StopReason.BUDGET_COMPLETE))
        application.processEvents()

        assert button.isVisible()
        assert button.accessibleName() == "关闭悬浮窗"
        assert not overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        assert button.geometry().top() == 4
        assert button.geometry().right() == panel.rect().right() - 4
        assert overlay.isVisible()

        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        application.processEvents()
        assert not overlay.isVisible()

        overlay.configure(config)
        overlay.show()
        overlay.update_snapshot(RuntimeSnapshot.initial("next-run", targets, 0))
        application.processEvents()
        assert not button.isVisible()
        assert not overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    finally:
        overlay.close()
        application.processEvents()


@pytest.mark.parametrize("start_position", [(100, 100), (-1000, -500)])
def test_stats_overlay_collapses_to_draggable_logo_and_click_restores(
    tmp_path: Path,
    start_position: tuple[int, int],
) -> None:
    application = QApplication.instance() or QApplication([])
    store = OverlayPositionStore(tmp_path / "overlay.json")
    overlay = StatsOverlay(
        store,
        ROOT / "assets" / "ui" / "e7auto-icon-256.png",
    )
    config = make_config()
    try:
        overlay.configure(config)
        overlay.show()
        application.processEvents()

        panel = overlay.findChild(QWidget, "panel")
        collapse = overlay.findChild(QPushButton, "overlayCollapseButton")
        close = overlay.findChild(QPushButton, "overlayCloseButton")
        icon = overlay.findChild(QWidget, "collapsedOverlayIcon")
        assert panel is not None
        assert collapse is not None
        assert close is not None
        assert icon is not None
        assert collapse.text() == "收起"
        assert collapse.font().pixelSize() == overlay._FONT_SIZE_PX
        assert f"background: {overlay._ACCENT_GREEN}" in overlay.styleSheet()
        assert (collapse.geometry().left(), collapse.geometry().top()) == (4, 4)
        assert close.geometry().top() == collapse.geometry().top()
        assert panel.isVisible()
        assert not icon.isVisible()

        overlay.move(*start_position)
        expanded_position = overlay.pos()
        expanded_center = overlay.mapToGlobal(overlay.rect().center())
        QTest.mouseClick(collapse, Qt.MouseButton.LeftButton)
        application.processEvents()

        assert overlay._collapsed
        assert not panel.isVisible()
        assert icon.isVisible()
        assert overlay.size() == QSize(
            overlay._COLLAPSED_DIAMETER_PX,
            overlay._COLLAPSED_DIAMETER_PX,
        )
        assert not overlay._collapsed_icon._logo.isNull()
        assert overlay.mapToGlobal(overlay.rect().center()) == expanded_center
        assert store.load() == SavedOverlayPosition(expanded_center.x(), expanded_center.y())
        collapsed_position = overlay.pos()

        QTest.mousePress(
            overlay,
            Qt.MouseButton.LeftButton,
            pos=QPoint(34, 34),
        )
        QTest.mouseMove(overlay, QPoint(54, 54), delay=10)
        QTest.mouseRelease(
            overlay,
            Qt.MouseButton.LeftButton,
            pos=QPoint(54, 54),
        )
        application.processEvents()

        drag_delta = QPoint(20, 20)
        moved_center = expanded_center + drag_delta
        assert overlay.pos() == collapsed_position + drag_delta
        assert overlay._collapsed
        assert store.load() == SavedOverlayPosition(moved_center.x(), moved_center.y())

        QTest.mouseClick(
            overlay,
            Qt.MouseButton.LeftButton,
            pos=overlay.rect().center(),
        )
        application.processEvents()

        assert not overlay._collapsed
        assert panel.isVisible()
        assert not icon.isVisible()
        assert overlay.pos() == expanded_position + drag_delta
        assert overlay.mapToGlobal(overlay.rect().center()) == moved_center

        for _ in range(5):
            collapse.click()
            assert overlay.mapToGlobal(overlay.rect().center()) == moved_center
            QTest.mouseClick(overlay, Qt.MouseButton.LeftButton, pos=overlay.rect().center())
            assert overlay.pos() == expanded_position + drag_delta
    finally:
        overlay.close()
        application.processEvents()


def test_covenant_and_mystic_overlay_rows_are_green() -> None:
    application = QApplication.instance() or QApplication([])
    overlay = StatsOverlay()
    config = load_config(ROOT / "config" / "internal.yaml")
    try:
        overlay.configure(config)
        overlay.show()
        application.processEvents()

        assert overlay._ACCENT_GREEN == "#26985a"
        assert overlay._TARGET_TEXT_GREEN == "#04d86a"
        assert overlay._target_labels["covenant_bookmark"].styleSheet() == (
            f"color: {overlay._TARGET_TEXT_GREEN};"
        )
        assert overlay._target_labels["mystic_medal"].styleSheet() == (
            f"color: {overlay._TARGET_TEXT_GREEN};"
        )
        assert overlay._target_labels["friendship_points"].styleSheet() == ""
    finally:
        overlay.close()
        application.processEvents()


def test_collapsed_logo_uses_physical_pixels_for_200_percent_dpi() -> None:
    application = QApplication.instance() or QApplication([])
    overlay = StatsOverlay(
        logo_path=ROOT / "assets" / "ui" / "e7auto-icon-256.png"
    )
    try:
        scaled = overlay._collapsed_icon._logo_for_dpr(64, 2.0)
        first_cache_key = scaled.cacheKey()

        assert (scaled.width(), scaled.height()) == (128, 128)
        assert scaled.devicePixelRatio() == 2.0
        assert scaled.deviceIndependentSize() == QSize(64, 64)
        assert overlay._collapsed_icon._logo_for_dpr(64, 2.0).cacheKey() == (
            first_cache_key
        )
    finally:
        overlay.close()
        application.processEvents()


@pytest.mark.parametrize("configuration", ["configure", "configure_penguins", "configure_chaos"])
def test_each_overlay_configuration_restores_the_full_panel(configuration: str) -> None:
    application = QApplication.instance() or QApplication([])
    overlay = StatsOverlay(
        logo_path=ROOT / "assets" / "ui" / "e7auto-icon-256.png"
    )
    config = make_config()
    try:
        configure = getattr(overlay, configuration)
        configure(config)
        overlay.show()
        expanded_center = overlay.mapToGlobal(overlay.rect().center())
        overlay._collapse_overlay()
        application.processEvents()
        assert overlay._collapsed

        configure(config)
        application.processEvents()

        assert not overlay._collapsed
        assert overlay._panel.isVisible()
        assert not overlay._collapsed_icon.isVisible()
        assert overlay.size() == overlay._expanded_size
        assert overlay.mapToGlobal(overlay.rect().center()) == expanded_center
    finally:
        overlay.close()
        application.processEvents()


def test_stats_overlay_recomputes_fixed_size_when_configured_for_a_second_run() -> None:
    application = QApplication.instance() or QApplication([])
    overlay = StatsOverlay()
    config = make_config(include_friendship=True)
    targets = tuple(
        (target.target_id, target.display_name) for target in config.targets
    )

    try:
        overlay.configure(config)
        overlay.show()
        first_size = overlay.size()
        first_final = RuntimeSnapshot.initial("first-run", targets, 150).finalized(
            StopReason.MANUAL_STOP
        )
        overlay.update_snapshot(first_final)
        application.processEvents()

        overlay.configure(config)
        overlay.update_snapshot(RuntimeSnapshot.initial("second-run", targets, 15_000))
        application.processEvents()

        assert overlay.size() == first_size
        assert overlay._currency.text() == "已消耗天空石：0 / 15000"
        assert overlay._currency.sizeHint().width() <= overlay._currency.width()
        assert all(
            label.sizeHint().width() <= label.width()
            for label in overlay.findChildren(QLabel)
        )
    finally:
        overlay.close()
        application.processEvents()


def test_stats_overlay_uses_centered_symmetric_longest_line_layout() -> None:
    application = QApplication.instance() or QApplication([])
    overlay = StatsOverlay()
    config = make_config(include_friendship=True)
    overlay.configure(config)
    maximum = RuntimeSnapshot(
        run_id="centered-layout",
        state=RunState.REFRESHING,
        targets=tuple(
            TargetTally(target.target_id, target.display_name, 9_999_999)
            for target in config.targets
        ),
        refresh_spent=9_999_999,
        refresh_limit=9_999_999,
        refreshes_without_mandatory_target=9_999_999,
        overlay_status=OverlayActivityStatus.TRANSFERRING,
    )

    try:
        overlay.show()
        overlay.update_snapshot(maximum)
        application.processEvents()

        labels = overlay.findChildren(QLabel)
        assert "font-size: 18px" in overlay.styleSheet()
        assert overlay._currency.text() == "已消耗天空石：9999999 / 9999999"
        assert overlay._elapsed.text() == "已耗时：0时0分0秒"
        assert overlay._no_target.text() == "已经9999999次未出货"
        assert overlay._status.text() == "当前状态：转运ing..."
        assert not any("点击左上方停止按钮结束" in label.text() for label in overlay.findChildren(QLabel))
        assert all(
            label.alignment() & Qt.AlignmentFlag.AlignHCenter for label in labels
        )

        panel = overlay.findChild(QWidget, "panel")
        assert panel is not None and panel.layout() is not None
        panel_layout = panel.layout()
        assert panel_layout.itemAt(1).spacerItem() is not None
        assert panel_layout.itemAt(1).spacerItem().sizeHint().height() == overlay._SECTION_GAP_PX
        assert panel_layout.itemAt(4).spacerItem() is not None
        assert panel_layout.itemAt(4).spacerItem().sizeHint().height() == overlay._SECTION_GAP_PX
        margins = panel.layout().contentsMargins()
        assert (margins.left(), margins.right()) == (66, 66)
        assert overlay.width() == max(label.sizeHint().width() for label in labels) + 132

        for label in labels:
            text_width = label.fontMetrics().horizontalAdvance(label.text())
            remaining = label.width() - text_width
            assert remaining >= 0
            assert abs((remaining // 2) - (remaining - remaining // 2)) <= 1
    finally:
        overlay.close()
        application.processEvents()


def test_overlay_position_store_round_trips_and_rejects_invalid_data(tmp_path: Path) -> None:
    path = tmp_path / "state" / "overlay_position.json"
    store = OverlayPositionStore(path)

    assert store.load() is None
    store.save(SavedOverlayPosition(321, -45))
    assert store.load() == SavedOverlayPosition(321, -45)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "x": 321, "y": -45, "anchor": "center",
    }

    path.write_text('{"x": 321, "y": -45}', encoding="utf-8")
    assert store.load() == SavedOverlayPosition(321, -45, "top_left")

    path.write_text('{"x": true, "y": 2}', encoding="utf-8")
    assert store.load() is None
    path.write_text('{"x": 1, "y": 2, "anchor": "unknown"}', encoding="utf-8")
    assert store.load() is None


@pytest.mark.parametrize("anchor", ["center", "top_left"])
def test_overlay_uses_saved_position_then_falls_back_for_offscreen_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    anchor: str,
) -> None:
    application = QApplication.instance() or QApplication([])
    store = OverlayPositionStore(tmp_path / "overlay.json")
    overlay = StatsOverlay(store)
    config = make_config()
    overlay.configure(config)
    monkeypatch.setattr(overlay_module.win32gui, "GetWindowLong", lambda *_args: 0)
    monkeypatch.setattr(overlay_module.win32gui, "SetWindowLong", lambda *_args: None)
    try:
        if anchor == "top_left":
            (tmp_path / "overlay.json").write_text('{"x": 10, "y": 20}', encoding="utf-8")
            expected_center = QPoint(10, 20) + overlay.rect().center()
        else:
            store.save(SavedOverlayPosition(10, 20))
            expected_center = QPoint(10, 20)
        assert overlay._saved_position() == expected_center

        command = OverlayCommand(Rect(100, 200, 100, 80), threading.Event())
        overlay._apply_command(command)
        application.processEvents()
        assert command.result
        assert overlay.mapToGlobal(overlay.rect().center()) == expected_center
        if anchor == "top_left":
            assert overlay.pos() == QPoint(10, 20)
        overlay._save_position()
        assert store.load() == SavedOverlayPosition(expected_center.x(), expected_center.y())

        store.save(SavedOverlayPosition(100_000, 100_000))
        assert overlay._saved_position() is None
        overlay._apply_command(command)
        assert overlay.pos() == QPoint(100 + config.overlay_offset.x, 200 + config.overlay_offset.y)
    finally:
        overlay.close()
        application.processEvents()


def test_overlay_is_always_draggable_and_saves_position_after_move(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = QApplication.instance() or QApplication([])
    store = OverlayPositionStore(tmp_path / "overlay.json")
    overlay = StatsOverlay(store)
    restored = StatsOverlay(store)
    overlay.configure(make_config())
    styles = [overlay_module.win32con.WS_EX_TRANSPARENT]
    monkeypatch.setattr(overlay_module.win32gui, "GetWindowLong", lambda *_args: styles[-1])
    monkeypatch.setattr(
        overlay_module.win32gui,
        "SetWindowLong",
        lambda _hwnd, _index, style: styles.append(style),
    )
    try:
        command = OverlayCommand(Rect(100, 200, 100, 80), threading.Event())
        overlay._apply_command(command)
        assert command.result
        assert not overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        assert not any("点击左上方停止按钮结束" in label.text() for label in overlay.findChildren(QLabel))
        assert not styles[-1] & overlay_module.win32con.WS_EX_TRANSPARENT

        overlay.move(123, 234)
        application.processEvents()
        overlay._save_position()
        saved = store.load()
        assert saved is not None
        assert (saved.x, saved.y) == (
            overlay.mapToGlobal(overlay.rect().center()).x(),
            overlay.mapToGlobal(overlay.rect().center()).y(),
        )

        # A new, differently sized panel restores the saved center.
        restored.configure_penguins(make_config())
        assert restored.size() != overlay.size()
        restored._apply_command(command)
        application.processEvents()
        assert restored.mapToGlobal(restored.rect().center()) == QPoint(saved.x, saved.y)
    finally:
        overlay.close()
        restored.close()
        application.processEvents()
