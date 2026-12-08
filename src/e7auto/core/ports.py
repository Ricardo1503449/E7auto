from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from numpy.typing import NDArray
import numpy as np

from e7auto.core.types import Point, Rect, Size
from e7auto.core.observations import NetworkObservation, Observation

Frame = NDArray[np.uint8]


@dataclass(frozen=True, slots=True)
class CaptureTiming:
    """Source/receive timestamps share a platform clock, in 100 ns units."""
    source_ticks: int
    received_ticks: int
    wait_ms: float

    @property
    def source_age_ms(self) -> float:
        return (self.received_ticks - self.source_ticks) / 10_000


@dataclass(frozen=True, slots=True)
class CachedGameFrame:
    frame: Frame
    captured_at: str
    captured_monotonic: float
    timing: CaptureTiming | None = None


class CaptureError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class GameClient:
    client_id: str
    executable_path: str


@dataclass(frozen=True, slots=True)
class WindowRef:
    hwnd: int
    title: str
    process_name: str
    executable_path: str = ""
    process_id: int = 0
    client_id: str = ""


class WindowLookupError(RuntimeError):
    def __init__(self, matches: tuple[WindowRef, ...]):
        self.matches = matches
        super().__init__(f"Expected exactly one game window, found {len(matches)}")


@dataclass(frozen=True, slots=True)
class WindowState:
    exists: bool
    minimized: bool
    foreground: bool
    client_bounds: Rect
    outer_bounds: Rect | None = None


@dataclass(frozen=True, slots=True)
class WindowGeometry:
    """One measured window in physical screen pixels, including its full frame."""

    state: WindowState
    style: int
    ex_style: int
    window_dpi: int
    window_dpi_awareness: int
    thread_dpi_awareness: int

    @property
    def frame_margins(self) -> tuple[int, int, int, int]:
        client, outer = self.state.client_bounds, self.state.outer_bounds
        if (
            not self.state.exists or self.state.minimized or outer is None
            or min(client.width, client.height, outer.width, outer.height) <= 0
        ):
            raise ValueError(f"invalid window geometry: {self.state}")
        margins = (
            client.x - outer.x, client.y - outer.y,
            outer.right - client.right, outer.bottom - client.bottom,
        )
        if min(margins) < 0:
            raise ValueError(f"client lies outside complete window: {self.state}")
        return margins

    @property
    def stability_key(self) -> tuple[object, ...]:
        # Foreground changes do not invalidate background-window preparation.
        return (
            self.state.exists, self.state.minimized,
            self.state.client_bounds, self.state.outer_bounds,
            self.style, self.ex_style, self.window_dpi,
            self.window_dpi_awareness, self.thread_dpi_awareness,
        )


class WindowGeometryChanged(RuntimeError):
    """The window changed while sampling; discard this sample and measure again."""


@dataclass(frozen=True, slots=True)
class DisplayGeometry:
    monitor_id: int
    device_name: str
    monitor_bounds: Rect
    current_mode: Size | None
    dpi: int


class WindowService(Protocol):
    def locate_unique(self, clients: tuple[GameClient, ...], window_title: str) -> WindowRef: ...

    def restore_without_activation(self, window: WindowRef) -> None: ...

    def inspect_display(self, window: WindowRef, *, validate_mode: bool) -> DisplayGeometry: ...

    def measure_geometry(self, window: WindowRef) -> WindowGeometry: ...

    def set_outer_rect(self, window: WindowRef, rect: Rect, monitor_bounds: Rect) -> None: ...

    def inspect(self, window: WindowRef) -> WindowState: ...


class CaptureService(Protocol):
    def capture_client(self, window: WindowRef, bounds: Rect) -> Frame: ...

    def close(self) -> None: ...


class InputService(Protocol):
    def click(self, window: WindowRef, point: Point) -> None: ...

    def scroll(self, window: WindowRef, point: Point, delta: int) -> None: ...

    def pointer_down(self, window: WindowRef, point: Point) -> None: ...

    def pointer_move(self, window: WindowRef, point: Point, *, allow_outside_client: bool = False) -> None: ...

    def pointer_up(self, window: WindowRef, point: Point) -> None: ...


class RuntimeEnvironment(Protocol):
    def is_elevated(self) -> bool: ...


class OverlayService(Protocol):
    def position(
        self,
        client_bounds: Rect,
        offset: Point | None = None,
    ) -> bool: ...

class Clock(Protocol):
    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class TextRunLogger(Protocol):
    def event(self, event: str, **fields: object) -> None: ...

    def save_stop_snapshot(
        self, cached: CachedGameFrame | None, *, stop_reason: str, stopped_monotonic: float,
    ) -> None: ...

    def close(self) -> None: ...


class NetworkVisionPort(Protocol):
    def observe(self, frame: object, *, include_retry: bool = True) -> NetworkObservation: ...


class StartupNavigationVisionPort(Protocol):
    def navigation_menu(self, frame: object) -> Observation | None: ...
    def navigation_tavern(self, frame: object) -> Observation | None: ...


class RuntimeVisionPort(StartupNavigationVisionPort, Protocol):
    pass
