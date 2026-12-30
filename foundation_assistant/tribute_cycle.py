"""Timed, counted, or continuous AP refill / Tribute Vessel batches."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import time
from typing import TYPE_CHECKING, Callable, Protocol

import win32api
import win32con
import win32event
import win32gui

from foundation_assistant.games import GameProfile, get_profile
from foundation_assistant.tribute_loop import (
    AP_COST, DEFAULT_HUNT_RETRY_MINUTES, Desktop, GameDisconnected, RallySetupNotOpened, RallyTargetNotFound,
    InputNotSent, ObservationTimeout, RetryBeforeInput, Stop, TributeLoop, UnstableControl,
    WrongSystem, prepare_window, single_instance,
)
from .event_actions import EventActions
from .event_vision import EventView
from .fleet_control import leave_joint_setup
from foundation_assistant.tribute_loop_vision import Frame, Point, TextReader
from foundation_assistant.vision.screenshot import capture_window
from foundation_assistant.win.launch import launch_game
from foundation_assistant.win.window import GameWindow, find_game_window

if TYPE_CHECKING:
    from .tribute_rally import TributeWatch


CAPACITY = 300
DEFAULT_BATCH = 8
DEFAULT_TIMEOUT = 480
DEFAULT_LEAD_RETRY_MINUTES = 30
DEFAULT_TRIBUTE_RETRY_MINUTES = 5
DEFAULT_RETRY_FOREVER = False
MIN_RESULT_TIMEOUT = 60
MAX_BATCH = CAPACITY // AP_COST
MAX_TOTAL_RALLIES = 10_000
MAX_HUNT_RETRY_MINUTES = 30
MAX_LEADS_PER_HOUR = 60
MAX_LEAD_RETRY_MINUTES = 24 * 60
FOCUS_TIMEOUT = 30
FOCUS_RETRY_DELAY = 0.55
FOCUS_SETTLE = 0.16
FOCUS_IDLE_MS = 450
INPUT_HELD_KEYS = (win32con.VK_LBUTTON, win32con.VK_RBUTTON, win32con.VK_MBUTTON,
                   win32con.VK_SHIFT, win32con.VK_CONTROL, win32con.VK_MENU, 0x5B, 0x5C)
Event = Callable[..., None]
AP = tuple[int, int]


class CycleError(Stop):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


def repair_event(result: bool | None) -> str:
    if result is None:
        return "repair_unconfirmed"
    return "repair_done" if result else "repair_skipped"


@dataclass(frozen=True)
class LevyOptions:
    solo: bool = True
    priority: bool = True
    auto_refill: bool = True
    auto_recall: bool = False
    lead_per_hour: int = 0
    lead_retry_minutes: int = DEFAULT_LEAD_RETRY_MINUTES

    def __post_init__(self) -> None:
        if type(self.lead_per_hour) is not int or not 0 <= self.lead_per_hour <= MAX_LEADS_PER_HOUR:
            raise CycleError("invalid_lead_limit")
        if type(self.lead_retry_minutes) is not int or not 1 <= self.lead_retry_minutes <= MAX_LEAD_RETRY_MINUTES:
            raise CycleError("invalid_lead_retry_minutes")
        if not (self.solo or self.priority or self.lead_per_hour):
            raise CycleError("levy_no_task")
        if type(self.auto_recall) is not bool or (self.auto_recall and not self.solo):
            raise CycleError("levy_bad_recall")


@dataclass(frozen=True)
class TributeOptions:
    check_idle: bool = True
    first_ship: bool = False
    retry_minutes: int | None = DEFAULT_TRIBUTE_RETRY_MINUTES
    wait_return: bool = True
    ap_recheck: bool = True
    mail: bool = True
    recall: bool = False

    def __post_init__(self) -> None:
        minutes = self.retry_minutes
        if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 1440):
            raise CycleError("invalid_tribute_retry")

    def arguments(self) -> list[str]:
        flags = []
        if not self.check_idle:
            flags.append("--no-tribute-idle")
        if self.first_ship:
            flags.append("--tribute-first")
        if self.retry_minutes is None:
            flags.append("--no-tribute-retry")
        elif self.retry_minutes != DEFAULT_TRIBUTE_RETRY_MINUTES:
            flags.extend(("--tribute-retry-minutes", str(self.retry_minutes)))
        if not self.wait_return:
            flags.append("--no-tribute-wait-return")
        if not self.ap_recheck:
            flags.append("--no-tribute-ap-recheck")
        if not self.mail:
            flags.append("--no-tribute-mail")
        if self.recall:
            flags.append("--tribute-recall")
        return flags


@dataclass(frozen=True)
class CycleOptions:
    captain: str
    level: int = 3
    batch_size: int = DEFAULT_BATCH
    hours: float | None = None
    result_timeout: int = DEFAULT_TIMEOUT
    launch_path: Path | None = None
    repair_after_rally: bool = True
    total_rallies: int | None = None
    strict_count: bool = False
    hunt_retry_minutes: int | None = DEFAULT_HUNT_RETRY_MINUTES
    levy: LevyOptions | None = None
    retry_forever: bool = DEFAULT_RETRY_FOREVER
    auto_deploy: bool = True
    tribute_jump: bool = False
    tribute: TributeOptions = TributeOptions()

    def __post_init__(self) -> None:
        nickname = self.captain.strip()
        if self.levy is None and (not (1 <= len(nickname) <= 26 and any(char.isalnum() for char in nickname))
                                  or nickname.startswith(("[", "【"))):
            raise CycleError("invalid_captain")
        object.__setattr__(self, "captain", nickname)
        if not 1 <= self.level <= 99:
            raise CycleError("invalid_level")
        if not 1 <= self.batch_size <= MAX_BATCH:
            raise CycleError("invalid_batch")
        if self.hours is not None and (not math.isfinite(self.hours) or not 0 < self.hours <= 720):
            raise CycleError("invalid_hours")
        if self.total_rallies is not None and (type(self.total_rallies) is not int or not 1 <= self.total_rallies <= MAX_TOTAL_RALLIES):
            raise CycleError("invalid_total_rallies")
        if self.hours is not None and self.total_rallies is not None:
            raise CycleError("conflicting_stop_modes")
        if self.strict_count and self.total_rallies is None:
            raise CycleError("strict_count_requires_total")
        if not MIN_RESULT_TIMEOUT <= self.result_timeout <= 1800:
            raise CycleError("invalid_timeout")
        if self.hunt_retry_minutes is not None and (
            type(self.hunt_retry_minutes) is not int or not 1 <= self.hunt_retry_minutes <= MAX_HUNT_RETRY_MINUTES
        ):
            raise CycleError("invalid_hunt_retry_minutes")
        if self.launch_path is not None:
            path = self.launch_path.expanduser()
            if not path.is_absolute() or path.suffix.casefold() != ".exe" or not path.is_file():
                raise CycleError("invalid_launcher")
            object.__setattr__(self, "launch_path", path)

    def arguments(self) -> list[str]:
        args = ["--result-timeout", str(self.result_timeout)]
        if self.retry_forever:
            args.append("--retry-forever")
        if not self.auto_deploy:
            args.append("--no-auto-deploy")
        if self.levy is not None:
            args.append("--levy")
            if self.levy.lead_per_hour:
                args.extend(("--lead-per-hour", str(self.levy.lead_per_hour),
                             "--lead-retry-minutes", str(self.levy.lead_retry_minutes)))
            if self.levy.auto_recall:
                args.append("--auto-recall")
            if not self.levy.priority:
                args.append("--no-joint")
            if not self.levy.solo:
                args.append("--no-solo" if self.levy.lead_per_hour else "--joint-only")
            if not self.levy.auto_refill:
                args.append("--no-auto-refill")
        else:
            args.extend(self.tribute.arguments())
            if self.tribute_jump:
                args.append("--tribute-jump")
            args.extend((f"--captain={self.captain}", "--level", str(self.level), "--batch-size", str(self.batch_size)))
            if self.hunt_retry_minutes is None:
                args.append("--no-hunt-retry")
            elif self.hunt_retry_minutes != DEFAULT_HUNT_RETRY_MINUTES:
                args.extend(("--hunt-retry-minutes", str(self.hunt_retry_minutes)))
        if self.hours is not None:
            args.extend(("--hours", str(self.hours)))
        if self.total_rallies is not None:
            args.extend(("--total-rallies", str(self.total_rallies)))
        if self.strict_count:
            args.append("--strict-count")
        if self.launch_path is not None:
            args.extend(("--launch-path", str(self.launch_path)))
        if not self.repair_after_rally:
            args.append("--no-repair-after-rally")
        return args


@dataclass(frozen=True)
class RallyReceipt:
    source: str
    ap: int


class CycleGame(Protocol):
    def read_action_points(self) -> AP: ...
    def refill(self, allow_use: Callable[[], bool]) -> bool: ...
    def rally(self, options: CycleOptions) -> str | RallyReceipt: ...
    def repair(self) -> bool | None: ...


@dataclass(frozen=True)
class CycleSummary:
    reason: str
    ap: int
    capacity: int
    rallies: int
    batches: int
    refills: int
    cleanup: int
    elapsed_seconds: float
    repairs: int = 0


class CycleRunner:
    def __init__(self, game: CycleGame, options: CycleOptions, *, emit: Event,
                 finish_requested: Callable[[], bool], clock: Callable[[], float] = time.monotonic) -> None:
        self.game, self.options, self.emit = game, options, emit
        self.finish_requested, self.clock = finish_requested, clock
        self.started = 0.0
        self.rallies = self.batches = self.refills = self.cleanup = self.repairs = 0
        self.resynced = 0

    def _counted(self) -> int:
        return self.rallies + (self.resynced if self.options.strict_count else 0)

    def _reason(self) -> str | None:
        if self.options.total_rallies is not None and self._counted() >= self.options.total_rallies:
            return "count_limit"
        if self.finish_requested():
            return "requested"
        if self.options.hours is not None and self.clock() - self.started >= self.options.hours * 3600:
            return "time_limit"
        return None

    def _points(self) -> int:
        points, cap = self.game.read_action_points()
        if cap != CAPACITY or not 0 <= points <= 1000:
            raise CycleError("unknown_capacity", f"AP: {points}/{cap}")
        self.emit("ap_read", ap=points, capacity=cap)
        return points

    def _rally(self, ap: int, *, number: int, cleanup: bool = False, batch_size: int | None = None) -> int:
        if ap < AP_COST:
            raise CycleError("not_enough_ap", f"AP: {ap}/{CAPACITY}")
        self.emit("cleanup_round" if cleanup else "round_started", batch=self.batches + 1, number=number,
                  size=batch_size or self.options.batch_size, level=self.options.level, ap=ap, capacity=CAPACITY)
        result = self.game.rally(self.options)
        if isinstance(result, RallyReceipt):
            source, afterward = result.source, result.ap
            if source == "not_sent" and self._reason() and not cleanup:
                return afterward
            if source in {"round_no_charge", "round_ap_resynced"}:
                if source == "round_ap_resynced":
                    self.resynced += 1
                self.emit(source, ap=afterward, ap_before=ap, cost=AP_COST, resynced=self.resynced)
                if cleanup or (source == "round_no_charge" and self.options.tribute.retry_minutes is None):
                    raise CycleError("tribute_not_formed" if source == "round_no_charge" else "cleanup_limit")
                return afterward
        else:
            source = result
            afterward = self._points()
            if afterward >= ap:
                raise CycleError("no_ap_decrease", f"AP: {ap} → {afterward}/{CAPACITY}")
        if source not in {"repair_icon", "victory_mail", "flagship_return"}:
            raise CycleError("unverified_completion")
        self.rallies += 1
        if cleanup:
            self.cleanup += 1
        self.emit("round_confirmed", rallies=self.rallies, completion=source)
        if self.options.repair_after_rally:
            repaired = self.game.repair()
            if repaired:
                self.repairs += 1
            self.emit(repair_event(repaired), repairs=self.repairs)
        return afterward

    def _finish(self, reason: str) -> CycleSummary:
        if reason == "count_limit":
            self.emit("count_reached", target=self.options.total_rallies)
        self.emit("finishing", reason=reason)
        ap = self._points()
        # A batch refill can go above 300. Continue only until the live readback
        # is below the cap, not until a new batch completes. Abort if the AP
        # does not fall or a match runs beyond a bounded finishing allowance.
        allowance = max(0, math.ceil((ap - CAPACITY + 1) / 20))
        limit = self.options.total_rallies if self.options.strict_count else None
        while ap >= CAPACITY and self.cleanup < allowance and (limit is None or self._counted() < limit):
            ap = self._rally(ap, number=self.cleanup + 1, cleanup=True)
        if ap >= CAPACITY and (limit is None or self._counted() < limit):
            raise CycleError("cleanup_limit", f"AP: {ap}/{CAPACITY}")
        return CycleSummary(reason, ap, CAPACITY, self.rallies, self.batches, self.refills,
                            self.cleanup, round(self.clock() - self.started, 1), self.repairs)

    def run(self, *, resume: bool = False) -> CycleSummary:
        if not resume:
            self.started = self.clock()
        ap = self._points()
        while True:
            if reason := self._reason():
                return self._finish(reason)
            size = self.options.batch_size
            # A navigation failure may occur even in the post-battle UI.
            # Derive batch progress from confirmed sorties, not worker starts.
            self.batches, done = divmod(self.rallies, size)
            batch = self.batches + 1
            if self.options.total_rallies is not None:
                size = min(size, done + self.options.total_rallies - self._counted())
            self.emit("batch_started", batch=batch, size=size)
            if not done and ap < CAPACITY:
                self.emit("refill_started", ap=ap, capacity=CAPACITY)
                used = self.game.refill(lambda: self._reason() is None)
                if used:
                    self.refills += 1
                ap = self._points()
                if used:
                    self.emit("refilled", ap=ap, capacity=CAPACITY, refills=self.refills)
                if reason := self._reason():
                    return self._finish(reason)
                if ap < CAPACITY:
                    raise CycleError("refill_not_full", f"AP: {ap}/{CAPACITY}")
            elif not done:
                self.emit("refill_skipped", ap=ap, capacity=CAPACITY)
            # A verified cancellation is not a completed slot. Do not restart
            # the batch (or use another potion) while waiting to retry it.
            while done < size:
                if reason := self._reason():
                    return self._finish(reason)
                before = self.rallies
                ap = self._rally(ap, number=done + 1, batch_size=size)
                done += self.rallies - before
            if size == self.options.batch_size:
                self.batches += 1
                self.emit("batch_done", batches=self.batches, rallies=self.rallies, ap=ap, capacity=CAPACITY)


class CycleDesktop(Desktop):
    """Recover focus for observation, but never reuse a point across focus loss."""

    def __init__(self, profile: GameProfile, window: GameWindow, reader: TextReader, owner=None,
                 *, emit: Event = lambda *_a, **_kw: None) -> None:
        self.owner = owner
        self.emit = emit
        self.finish_requested = False
        self._pressed = False
        self._observed_input: tuple[int, Point] | None = None
        super().__init__(profile, window, reader)

    def _start_window(self) -> None:
        self.check()

    def _controls(self) -> None:
        if win32api.GetAsyncKeyState(win32con.VK_F8) & 0x8000:
            raise Stop("收到 F8 急停。")
        if self.owner is not None and win32event.WaitForSingleObject(self.owner, 0) != win32event.WAIT_TIMEOUT:
            raise CycleError("owner_closed")
        if not self.finish_requested and win32api.GetAsyncKeyState(win32con.VK_F9) & 0x8000:
            self.finish_requested = True
            self.emit("finish_requested")

    def _foreground(self) -> bool:
        return win32gui.GetForegroundWindow() == self.window.hwnd and not win32gui.IsIconic(self.window.hwnd)

    def _guard_window(self) -> None:
        self._controls()
        current = find_game_window(self.profile.window_title, self.profile.window_class)
        if (current.hwnd, current.process_id) != (self.window.hwnd, self.window.process_id):
            raise Stop("游戏窗口或进程已变化，已停止。")
        # A minimized window can report a special screen position. Validate
        # the exact prepared rect once it is restored, before any captures.
        if not win32gui.IsIconic(current.hwnd) and current.client_rect != self.window.client_rect:
            raise Stop("游戏窗口位置或尺寸已变化，已停止。")

    @staticmethod
    def _held() -> bool:
        return any(win32api.GetAsyncKeyState(key) & 0x8000 for key in INPUT_HELD_KEYS)

    def _idle(self) -> bool:
        delta = (win32api.GetTickCount() - win32api.GetLastInputInfo()) & 0xFFFF_FFFF
        return FOCUS_IDLE_MS <= delta < 0x8000_0000 and not self._held()

    @staticmethod
    def _input_stamp() -> tuple[int, Point]:
        return win32api.GetLastInputInfo(), win32api.GetCursorPos()

    def _pause_recovery(self, duration: float) -> None:
        deadline = time.monotonic() + duration
        while (remaining := deadline - time.monotonic()) > 0:
            self._controls()
            time.sleep(min(0.1, remaining))

    def _restore_foreground(self) -> None:
        self.emit("focus_restoring")
        deadline = time.monotonic() + FOCUS_TIMEOUT
        attempts = 0
        while time.monotonic() < deadline:
            self._guard_window()
            if not self._foreground() and self._idle():
                self._controls()
                self.window.activate()
                attempts += 1
            if self._foreground():
                self._pause_recovery(FOCUS_SETTLE)
                if self._foreground():
                    self._guard_window()
                    self.emit("focus_restored", attempts=attempts)
                    return
            self._pause_recovery(FOCUS_RETRY_DELAY)
        raise CycleError("focus_recovery_failed", f"{attempts} foreground attempts")

    def check(self) -> None:
        self._guard_window()
        if not self._foreground():
            self._observed_input = None
            if self._pressed:
                raise CycleError("input_interrupted", "Foreground switched after mouse-down; the gesture was not replayed.")
            self._restore_foreground()

    def frame(self) -> Frame:
        self._observed_input = None
        for _ in range(3):
            self.check()
            stamp = self._input_stamp()
            image = capture_window(self.window)
            self._guard_window()
            if self._foreground():
                frame = self._checked_frame(image)
                self._observed_input = stamp if stamp == self._input_stamp() else None
                return frame
            # Never return a desktop image captured across a focus change.
        raise CycleError("focus_recovery_failed", "Foreground changed during three captures.")

    def _before_escape(self) -> None:
        # Do not reactivate the game to send a key based on a stale screenshot.
        stamp, self._observed_input = self._observed_input, None
        self._guard_window()
        if (self._pressed or self._held() or win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000
                or stamp != self._input_stamp() or not self._foreground()):
            raise RetryBeforeInput("Input or focus changed before Esc.")

    def _before_press(self, point: Point) -> Point:
        self._guard_window()
        if not self._foreground() or self._held():
            self._observed_input = None
            raise RetryBeforeInput("Foreground or a held key changed before mouse-down.")
        try:
            return self._screen_point(point)
        except Stop:
            if not self._foreground():
                self._observed_input = None
                raise RetryBeforeInput("Foreground changed while verifying the target point.") from None
            raise

    def _mouse_start(self, point: Point) -> None:
        location = self._before_press(point)
        if self._observed_input is None or self._observed_input != self._input_stamp():
            raise RetryBeforeInput("User input changed since the screenshot.")
        self._observed_input = None
        self.input.move(*location)
        self._pause_recovery(0.04)
        target = self._before_press(point)
        if math.dist(win32api.GetCursorPos(), target) > 3 or not self._foreground() or self._held():
            raise RetryBeforeInput("Cursor moved before mouse-down.")
        self._pressed = True
        self.input.mouse_down()

    def click(self, point: Point) -> None:
        try:
            super().click(point)
        finally:
            self._pressed = False

    def drag(self, start: Point, end: Point) -> None:
        try:
            super().drag(start, end)
        finally:
            self._pressed = False


class CycleLoop(TributeLoop):
    """Recover navigation in place, never start a second worker or replay an order."""

    def __init__(self, io, emit: Event, options: CycleOptions, *, clock=time.monotonic):
        super().__init__(io, clock=clock, log=lambda message: emit("detail", detail=message))
        self.publish, self.options = emit, options
        self.stopping: Callable[[], bool] = lambda: False
        self.finishing = False
        self.failures = 0

    def emit(self, event: str, **data) -> None:
        if event == "round_submitted":
            self.unverified = True
        if event in {"round_confirmed", "round_no_charge", "round_ap_resynced"}:
            self.unverified = False
            self.failures = 0
        if event == "finishing":
            self.finishing = True
        self.publish(event, **data)

    @staticmethod
    def _back(frame: Frame) -> Point | None:
        view = EventView(frame)
        if pane := frame.refill():
            return pane[1]
        if frame.profile() is not None:
            return frame.profile_close()
        if view.recall_setup() or view.lead_setup() or frame.search_header() or frame.setup_rally():
            return (460, 470)
        if view.station() and (back := view.find("galaxy_back", (0, 0, 121, 82), 0.82)):
            return back.center
        return view.deck_back() or view.war_back() or view.events_back() or frame.mail_back()

    @staticmethod
    def _transient(exc: Exception) -> bool:
        return (isinstance(exc, (ObservationTimeout, InputNotSent, UnstableControl, RetryBeforeInput,
                                 RallyTargetNotFound, RallySetupNotOpened))
                or isinstance(exc, CycleError) and exc.code in {"focus_recovery_failed", "target_not_ready"})

    def retry_pause(self, problem: Exception) -> bool:
        """Back off without losing the current order or delaying a requested stop."""
        if not self.options.retry_forever or self.finishing or self.stopping():
            return False
        delay = min(15, 2 ** min(4, self.failures + 1))
        self.failures += 1
        # Preserve the failed check in the log, not just "ObservationTimeout".
        diagnostic = {"observation": str(problem)} if isinstance(problem, ObservationTimeout) else {}
        self.emit("auto_retry", delay=delay, cause=type(problem).__name__, attempt=self.failures, **diagnostic)
        for _ in range(delay):
            self.io.pause(1)
            if self.stopping():
                return False
        return True

    def recover(self, problem: Exception, *, reading_only: bool = False) -> None:
        if (not self.options.retry_forever or not self._transient(problem) or self.finishing
                or (self.unverified and not reading_only)):
            raise problem
        while True:
            try:
                if not self.retry_pause(problem):
                    break
                for _ in range(4):
                    if self.stopping():
                        break
                    frame = self.io.frame()
                    if frame.repair_view() is not None:
                        self.emit("retry_resumed")
                        return
                    if self.options.levy and EventView(frame).join_panel():
                        if self.unverified:
                            break
                        leave_joint_setup(self, self.emit, allowed=lambda: not self.stopping())
                        self.emit("retry_resumed")
                        return
                    if not self._back(frame):
                        break  # Unknown screen: poll without dismissing it.
                    self.step("识别页面安全返回", self._back, timeout=2, stabilize=True,
                              before_click=lambda: not self.stopping())
                    self.io.pause(0.6)
            except (Stop, RetryBeforeInput) as exc:
                if not self._transient(exc):
                    raise
                problem = exc
        raise problem

    def read_action_points(self) -> AP:
        # Even during settlement it is safe to retry *just the read*. Never
        # unwind an uncertain charge into an outer dispatch retry.
        while True:
            try:
                return super().read_action_points()
            except (Stop, RetryBeforeInput) as problem:
                self.recover(problem, reading_only=True)

    @staticmethod
    def _refill_close(frame: Frame) -> Point | None:
        pane = frame.refill()
        if pane and pane[0] and pane[0][1] == CAPACITY and pane[2] is not None:
            return pane[1]
        return None

    def execute(self, runner) -> CycleSummary:
        runner.started = self.clock()
        self.stopping = lambda: bool(runner._reason())
        resume = False
        while True:
            try:
                if not resume:
                    # Never submit or spend from an old panel on startup.
                    first = self.io.frame()
                    if self.options.levy and self.options.retry_forever and EventView(first).join_panel():
                        leave_joint_setup(self, self.emit, allowed=lambda: not self.stopping())
                        first = self.io.frame()
                    if self._refill_close(first):
                        self.step("启动前关闭补体力面板", self._refill_close, stabilize=True)
                        first = self.wait("补体力面板已关闭", lambda f: f if f.profile() or f.map_search() else None)
                    if first.profile() is not None:
                        self.step("启动前关闭已识别的个人资料页", Frame.profile_close, timeout=25)
                    self.wait("已登录的星图（游戏文字须为繁体中文或 English）", Frame.map_search, 25)
                return runner.run(resume=resume)
            except (Stop, RetryBeforeInput) as exc:
                self.recover(exc)
                resume = True


class LiveCycleGame:
    def __init__(self, loop: TributeLoop, emit: Event, actions: EventActions | None = None,
                 watch: TributeWatch | None = None) -> None:
        self.loop, self.emit = loop, emit
        self.actions, self.watch = actions, watch
        self.last_ap: AP | None = None

    def read_action_points(self) -> AP:
        self.last_ap = self.loop.read_action_points()
        if self.watch:
            self.watch.ap_at = self.loop.clock()
        return self.last_ap

    def refill(self, allow_use: Callable[[], bool]) -> bool:
        return self.loop.refill(preview=False, allow_use=allow_use)

    def rally(self, options: CycleOptions) -> str | RallyReceipt:
        watch = self.watch
        for attempt in range(2):
            if watch:
                if self.last_ap is None:
                    raise CycleError("unknown_capacity")
                if not watch.prepare(self.last_ap[0]):
                    return RallyReceipt("not_sent", watch.before)
                self.last_ap = (watch.before, CAPACITY)
            if self.actions and options.auto_deploy:
                self.actions.deploy()
            before = self.loop.wait("提交前的星图维修提示基线", Frame.repair_view)
            try:
                kwargs = {"watch": watch} if watch else {}
                if options.tribute_jump and self.actions:
                    kwargs["check_jump"] = True
                sent = self.loop.start(options.level, preview=False, **kwargs)
            except WrongSystem as exc:
                expected = self.last_ap
                if attempt or not self.actions or not expected or not options.tribute_jump:
                    raise
                if not self.actions.jump(options.level, exc.point, tribute=True, timeout=options.result_timeout):
                    raise
                observed = self.read_action_points()
                if observed[1] != expected[1] or observed[0] < expected[0]:
                    raise CycleError("setup_retry_ap_changed", f"AP: {expected} → {observed}") from None
                self.loop.unverified = False
                continue
            except (RallySetupNotOpened, RallyTargetNotFound) as exc:
                target_missing = isinstance(exc, RallyTargetNotFound)
                expected = self.last_ap
                if expected is None:
                    raise
                if attempt and not (watch and target_missing and watch.notice):
                    if target_missing:
                        raise CycleError("target_not_ready", str(exc)) from None
                    raise
                # A search can overlap the game's passive +1 AP tick. Capture
                # the elapsed allowance before refreshing the read timestamp.
                regen = watch.regen_allowance() if watch else 0
                observed = self.read_action_points()
                if observed[1] != expected[1] or not 0 <= observed[0] - expected[0] <= regen:
                    raise CycleError("setup_retry_ap_changed", f"AP: {expected} → {observed}") from None
                if watch and target_missing:
                    watch.missed()
                if attempt:
                    raise CycleError("target_not_ready", str(exc)) from None
                self.emit("target_retry" if target_missing else "setup_retry", ap=observed[0], capacity=observed[1])
                continue
            if sent is None:
                if watch and not watch.allowed():
                    watch.cancel_navigation()
                    return RallyReceipt("not_sent", watch.before)
                raise CycleError("not_submitted")
            self.emit("round_submitted", repair_already_visible=before.button is not None)
            source = self.loop.wait_battle_end(options.captain, options.level, sent, options.result_timeout,
                                               repair_already_visible=before.button is not None, watch=watch,
                                               hunt_retry_minutes=options.hunt_retry_minutes, emit=self.emit)
            if not watch:
                return source
            receipt = watch.settle(source)
            self.last_ap = receipt.ap, CAPACITY
            watch.ap_at = self.loop.clock()
            return receipt
        raise AssertionError("unreachable")

    def repair(self) -> bool | None:
        return self.loop.repair_fleet()


@contextmanager
def _owner_process(pid: int | None):
    handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid) if pid is not None else None
    try:
        yield handle
    finally:
        if handle is not None:
            handle.Close()


def _live(options: CycleOptions, profile_name: str, emit: Event, owner_pid: int | None) -> CycleSummary:
    profile = get_profile(profile_name)
    with _owner_process(owner_pid) as owner, single_instance():
        if options.launch_path is not None:
            result = launch_game(window_title=profile.window_title, window_class=profile.window_class,
                                 path=str(options.launch_path), wait_seconds=90)
            if result.get("status") != "ok":
                raise CycleError("launch_failed", str(result.get("error", "")))
        window = prepare_window(profile)
        emit("window_ready")
        desktop = CycleDesktop(profile, window, TextReader(), owner=owner, emit=emit)
        loop = CycleLoop(desktop, emit, options)
        if options.levy is not None:
            from .levy_cycle import LevyRunner

            runner = LevyRunner(loop, options, loop.emit, lambda: desktop.finish_requested)
        else:
            from .tribute_rally import TributeWatch

            actions = EventActions(loop, loop.emit, lambda: loop.stopping() or loop.finishing)
            game = LiveCycleGame(loop, loop.emit, actions, TributeWatch(loop, actions))
            runner = CycleRunner(game, options, emit=loop.emit,
                                 finish_requested=lambda: desktop.finish_requested)
        return loop.execute(runner)


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("tribute-cycle", help="Run repeated AP refill and Tribute Vessel batches.")
    parser.add_argument("--captain", default="", help="Exact nickname without the alliance tag (required for Tribute).")
    parser.add_argument("--levy", action="store_true", help="First flagship: level 30 levy ships and priority joint rallies.")
    parser.add_argument("--no-joint", action="store_true", help="Levy: do not join other players' rallies.")
    parser.add_argument("--no-solo", action="store_true", help="Levy: disable level 30 solo attacks.")
    parser.add_argument("--lead-per-hour", type=int, default=0,
                        help="Levy: initiate rallies on the lowest Disruption fleet, 1–60 per rolling hour (0 off).")
    parser.add_argument("--lead-retry-minutes", type=int,
                        help="Minutes before leading again after a verified no-charge rally (1–1440, default: 30).")
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument("--retry-forever", action="store_true",
                          help="Keep retrying recoverable errors without replaying pending orders (default: off).")
    recovery.add_argument("--no-retry-forever", dest="retry_forever", action="store_false",
                          help="Disable indefinite recovery (default).")
    parser.set_defaults(retry_forever=DEFAULT_RETRY_FOREVER)
    parser.add_argument("--no-auto-deploy", dest="auto_deploy", action="store_false",
                        help="Do not use one-click deployment when fleet 1 is missing ships.")
    parser.add_argument("--tribute-jump", action="store_true", help="Tribute: jump on an explicit wrong-system message.")
    parser.add_argument("--tribute-first", action="store_true", help="Require independent ship 1 for Tribute.")
    parser.add_argument("--no-tribute-idle", dest="tribute_idle", action="store_false",
                        help="Disable optional idle checks; fixed ship 1 still requires an idle ship.")
    retry = parser.add_mutually_exclusive_group()
    retry.add_argument("--tribute-retry-minutes", type=int, default=DEFAULT_TRIBUTE_RETRY_MINUTES,
                       help="Delay after a verified no-charge cancellation (1–1440 minutes, default 5).")
    retry.add_argument("--no-tribute-retry", dest="tribute_retry_minutes", action="store_const", const=None)
    parser.add_argument("--no-tribute-wait-return", dest="tribute_wait_return", action="store_false",
                        help="Do not extend a Tribute timeout while ship 1 is still deployed.")
    parser.add_argument("--no-tribute-ap-recheck", dest="tribute_ap_recheck", action="store_false",
                        help="Stop on unexpected Tribute AP instead of rechecking.")
    parser.add_argument("--no-tribute-mail", dest="tribute_mail", action="store_false",
                        help="Disable the Hunt mail fallback for Tribute.")
    parser.add_argument("--tribute-recall", action="store_true",
                        help="Recall ship 1 after three verified no-target searches (Traditional Chinese).")
    parser.add_argument("--joint-only", action="store_true", help="Levy: wait for joint rallies; no solo attacks.")
    parser.add_argument("--no-auto-refill", action="store_true", help="Levy: stop rather than use an AP potion.")
    parser.add_argument("--auto-recall", action="store_true",
                        help="Levy: recall ship 1 on a no-target notice or 3 consecutive search timeouts (2 per 20 min).")
    parser.add_argument("--level", type=int, help="Tribute level (default: 3); levy ships must be level 30.")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH)
    stop_mode = parser.add_mutually_exclusive_group()
    stop_mode.add_argument("--hours", type=float, help="Finish after this many hours.")
    stop_mode.add_argument("--total-rallies", type=int, help="Start finishing after this many verified rallies.")
    parser.add_argument("--strict-count", action="store_true", help="With --total-rallies, never exceed the count, even during AP cleanup.")
    parser.add_argument("--result-timeout", type=int, default=DEFAULT_TIMEOUT)
    hunt = parser.add_mutually_exclusive_group()
    hunt.add_argument("--hunt-retry-minutes", type=int, default=DEFAULT_HUNT_RETRY_MINUTES,
                      help="Recheck a temporarily unreadable Hunt list after this many minutes (default: 5).")
    hunt.add_argument("--no-hunt-retry", action="store_const", const=None, dest="hunt_retry_minutes",
                      help="After an unreadable Hunt list, only watch for the repair icon for that rally.")
    parser.add_argument("--repair-after-rally", action=argparse.BooleanOptionalAction, default=True,
                        help="Click one recognized quick-repair control after each completed rally (default on).")
    parser.add_argument("--launch-path", type=Path, help="Optional game launcher executable if the game is closed.")
    parser.add_argument("--execute", action="store_true", help="Use in-game action points and the first potion row.")
    parser.add_argument("--event-log", type=Path, help="New JSONL event file; not overwritten.")
    parser.add_argument("--owner-pid", type=int, help=argparse.SUPPRESS)
    parser.set_defaults(func=command, tribute_cycle_parser=parser)


def command(args: argparse.Namespace) -> int:
    if not args.levy and (args.no_joint or args.joint_only or args.no_auto_refill or args.auto_recall
                          or args.lead_per_hour or args.no_solo):
        args.tribute_cycle_parser.error("Event options require --levy.")
    if args.levy and args.tribute_jump:
        args.tribute_cycle_parser.error("--tribute-jump is for Tribute only.")
    if args.lead_retry_minutes is not None and not args.lead_per_hour:
        args.tribute_cycle_parser.error("--lead-retry-minutes requires --levy and --lead-per-hour.")
    if args.joint_only and (args.lead_per_hour or args.no_joint):
        args.tribute_cycle_parser.error("--joint-only cannot be combined with leading or disabling joint rallies.")
    if args.levy and args.level not in (None, 30):
        args.tribute_cycle_parser.error("The levy event only supports level 30.")
    try:
        tribute = TributeOptions(args.tribute_idle, args.tribute_first, args.tribute_retry_minutes,
                                 args.tribute_wait_return, args.tribute_ap_recheck, args.tribute_mail, args.tribute_recall)
        if args.levy and tribute != TributeOptions():
            args.tribute_cycle_parser.error("Tribute recovery options cannot be used with --levy.")
        levy = (LevyOptions(not (args.joint_only or args.no_solo), not args.no_joint,
                            not args.no_auto_refill, args.auto_recall, args.lead_per_hour,
                            lead_retry_minutes=(DEFAULT_LEAD_RETRY_MINUTES if args.lead_retry_minutes is None
                                                else args.lead_retry_minutes))
                if args.levy else None)
        level = args.level if args.level is not None else (30 if levy else 3)
        cfg = CycleOptions(args.captain, level, args.batch_size, args.hours, args.result_timeout,
                           args.launch_path, args.repair_after_rally, args.total_rallies, args.strict_count,
                           hunt_retry_minutes=args.hunt_retry_minutes, levy=levy, retry_forever=args.retry_forever,
                            auto_deploy=args.auto_deploy, tribute_jump=args.tribute_jump, tribute=tribute)
    except CycleError as exc:
        args.tribute_cycle_parser.error(exc.code)
    if not args.execute:
        plan = {"mode": "plan", "size": [1920, 1080], "action_point_cap": CAPACITY,
                "retry_forever": cfg.retry_forever, "auto_deploy": cfg.auto_deploy,
                "level": cfg.level, "batch_size": cfg.batch_size, "hours": cfg.hours,
                "repair_after_rally": cfg.repair_after_rally, "hunt_retry_minutes": cfg.hunt_retry_minutes,
                "final_ap_below": None if cfg.strict_count else CAPACITY}
        if levy is not None:
            plan.pop("batch_size")
            plan.pop("hunt_retry_minutes")
            plan.update(activity="levy", level=30, flagship=1, **vars(levy))
        else:
            plan.update(tribute_jump=cfg.tribute_jump, tribute=vars(cfg.tribute))
        if cfg.total_rallies is not None:
            plan.update(total_rallies=cfg.total_rallies, strict_count=cfg.strict_count)
        print(json.dumps(plan, ensure_ascii=False))
        return 0

    with (args.event_log.open("x", encoding="utf-8", buffering=1) if args.event_log else nullcontext()) as stream:
        def emit(event: str, **fields: object) -> None:
            record = {"event": event, "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), **fields}
            print(json.dumps(record, ensure_ascii=False), file=stream, flush=True)

        emit("preparing", retry_forever=cfg.retry_forever)
        try:
            summary = _live(cfg, args.profile, emit, args.owner_pid)
        except KeyboardInterrupt:
            emit("stopped", code="interrupted", detail="Ctrl+C")
            return 2
        except (CycleError, GameDisconnected) as exc:
            emit("stopped", code=exc.code, detail=str(exc))
            return 2
        except Exception as exc:
            emit("stopped", code="runtime_stop", detail=str(exc))
            return 2
        if summary.ap >= summary.capacity:
            emit("stopped", code="count_limit_full_ap", **vars(summary))
            return 2
        emit("finished", **vars(summary))
    return 0
