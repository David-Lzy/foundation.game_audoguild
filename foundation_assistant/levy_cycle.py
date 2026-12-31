"""One first-flagship job at a time. Navigation is not a submission."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import math
from typing import Callable

from .event_actions import EventActions
from .event_vision import EventView
from .fleet_control import (
    RECALL_RECHECK, RECALL_WINDOW, charge_matches, close_station, leave_joint_setup, recall_from_galaxy, select_dispatch,
)
from .levy_vision import JOINT_AP, SOLO_AP, FirstShip, LevyView
from .tribute_cycle import CAPACITY, CycleError, CycleOptions, CycleSummary, Event, repair_event
from .tribute_loop import InputNotSent, ObservationTimeout, TributeLoop, UnstableControl
from .tribute_loop_vision import Frame, Point


RECALL_AFTER_TIMEOUTS = 3


@dataclass(frozen=True)
class LevySummary(CycleSummary):
    solo: int = 0
    joint: int = 0
    led: int = 0
    recalls: int = 0
    resynced: int = 0


@dataclass
class _PendingJoin:
    """Local to one submitted order, never carried over to another rally."""
    stage: str = ""
    since: float = 0.0
    exited: set[str] = field(default_factory=set)


class _PriorityChanged(Exception):
    """A new signal appeared before the red button was pressed."""


class _DifferentSystem(Exception):
    """Explicit same-system notice on a verified rally setup."""


class LevyRunner:
    def __init__(self, loop: TributeLoop, options: CycleOptions, emit: Event,
                 finish_requested: Callable[[], bool]):
        if options.levy is None:
            raise ValueError("Levy options required")
        self.loop, self.io, self.clock = loop, loop.io, loop.clock
        self.options, self.cfg = options, options.levy
        self.emit, self.finish_requested = emit, finish_requested
        self.started = self.retry_star = self.retry_solo = self.ap_checked = 0.0
        self.search_misses = 0
        self.target_timeouts = 0
        self.unreachable: list[float] = []
        self.star_absent: float | None = None
        self.ap = self.solo = self.joint = self.repairs = self.refills = self.recalls = self.cleanup = 0
        self.resynced = 0
        self.last_recall_at: float | None = None
        self.recall_ready_at = self.same_search_until = 0.0
        self.finishing = ""
        self.led = 0
        self.lead_times: deque[float] = deque()
        self.retry_lead = 0.0
        self.actions = EventActions(loop, emit, lambda: bool(self.finishing or self._reason()))

    def _at_limit(self) -> bool:
        # A possibly charged return is not a success, but must not cause
        # extra spending when the user explicitly chose a hard upper bound.
        used = self.solo + self.joint + self.led + (self.resynced if self.options.strict_count else 0)
        return self.options.total_rallies is not None and used >= self.options.total_rallies

    def _reason(self) -> str:
        if self._at_limit():
            return "count_limit"
        if self.finish_requested():
            return "requested"
        if self.options.hours is not None and self.clock() - self.started >= self.options.hours * 3600:
            return "time_limit"
        return ""

    def _points(self) -> int:
        ap, cap = self.loop.read_action_points()
        if cap != CAPACITY or not 0 <= ap <= 1000:
            raise CycleError("unknown_capacity", f"AP: {ap}/{cap}")
        self.ap_checked = self.clock()
        self.emit("ap_read", ap=ap, capacity=cap)
        return ap

    def _refill(self, needed: int) -> None:
        if self.finishing or self._reason():
            return
        if not self.cfg.auto_refill:
            raise CycleError("not_enough_ap", f"AP: {self.ap}/{CAPACITY}, need {needed}")
        self.emit("refill_started", ap=self.ap, capacity=CAPACITY)
        used = self.loop.refill(preview=False, only_if_below=needed, allow_use=lambda: not self._reason())
        self.ap = self._points()
        if used:
            self.refills += 1
            self.emit("refilled", ap=self.ap, capacity=CAPACITY, refills=self.refills)
        if not self._reason() and self.ap < (CAPACITY if used else needed):
            raise CycleError("refill_not_full")

    def _ready(self) -> None:
        mode = self.loop.wait("繁体中文星图上的独立或编队操作模式", lambda f: LevyView(f).mode())
        if mode == "group":
            self.loop.step("切换独立操作", lambda f: LevyView(f).switch_single())
            self.emit("levy_single")
        ship = self.loop.wait("独立模式的第一艘旗舰", lambda f: LevyView(f).first())
        if not ship.idle:
            self.emit("levy_busy")
            def idle(f: Frame) -> bool | None:
                if not self.finishing and self._reason():
                    return False
                ship = LevyView(f).first()
                return True if ship and ship.idle else None

            if not self.loop.wait("首舰空闲（不打断现有任务）", idle, self.options.result_timeout):
                return
            # The previous job may have settled while we were waiting. Its
            # charge must never be attributed to the next order.
            self.emit("levy_refresh_ap")
            self.ap = self._points()
        if not LevyView(self.io.frame()).ready():
            self.loop.step("选择空闲首舰", lambda f: s.center if (
                (s := LevyView(f).first()) and s.idle and not s.selected) else None)
        self.loop.wait("首舰独立选中", lambda f: True if LevyView(f).ready() else None)

    def _star_due(self, v: LevyView) -> bool:
        if not self.cfg.priority or self.finishing:
            return False
        if not v.star():
            if v.map:
                # HUD elements can briefly disappear while closing a panel.
                # A single missing animation frame must not reopen a stale row.
                if self.star_absent is None:
                    self.star_absent = self.clock()
            return False
        if self.star_absent is not None and self.clock() - self.star_absent >= 1:
            self.retry_star = 0
        self.star_absent = None
        return self.clock() >= self.retry_star

    def _back(self) -> None:
        self.loop.step("战争列表返回", lambda f: LevyView(f).war_back())
        self.loop.wait("返回星图", Frame.repair_view)

    def _skip_joint(self, stage: str) -> bool:
        # No confirm click reached the game. Let the scheduler recheck the
        # flagship and run lower-priority jobs instead of reopening this row.
        leave_joint_setup(self.loop, self.emit)
        self.retry_star = self.clock() + 8
        self.emit("levy_join_unavailable", stage=stage)
        return True

    def _select_dispatch(self, *, recall: bool, lead: bool = False) -> bool:
        def selection(v: EventView) -> bool | None:
            valid = v.recall_setup() if recall else v.lead_setup() if lead else v.join_setup()
            return v.selected_dispatch(recall=recall) if valid else None

        return select_dispatch(self.loop, selection, lambda: not self._reason(), recall=recall)

    def _try_joint(self) -> bool:
        """True means reevaluate the map, False permits the lower-priority job."""
        self.emit("levy_star")
        try:
            if not self.loop.step("带星集结旗", lambda f: v.star() if (v := LevyView(f)).ready() else None,
                                  before_click=lambda: not self._reason(), timeout=1.5, stabilize=True):
                return True
        except InputNotSent:
            # No click reached the game. Re-enter the scheduler to acquire
            # fresh map, fleet and flag evidence instead of reusing a point.
            if not self._reason():
                self.emit("levy_input_retry")
                self.io.pause(2)
            return True
        except ObservationTimeout:
            if not LevyView(self.io.frame()).ready():
                raise
            return False
        self.loop.wait("战争列表", lambda f: LevyView(f).war_back(), 8)
        # The heading is visible slightly before the server populates the rows.
        self.io.pause(0.35)
        try:
            candidates = self.loop.wait("可加入的联合征缴舰队", lambda f: LevyView(f).joints() or None, 1.2)
        except ObservationTimeout:
            self._back()
            self.retry_star = self.clock() + 8
            self.emit("levy_no_joint")
            return False
        # Do not keep choosing the longest timer if that fleet is too far.
        # Match by expiry so the same row can move as the list is reordered.
        now = self.clock()
        self.unreachable = [expiry for expiry in self.unreachable if expiry > now]
        candidates = [row for row in candidates if row.remaining is None or
                      not any(abs(now + row.remaining - end) < 2 for end in self.unreachable)]
        if not candidates:
            self._back()
            self.retry_star = self.clock() + 6
            return False
        if self.ap < JOINT_AP:
            self._back()
            self._refill(JOINT_AP)
            return True
        # Keep the longest reachable assembly first. A battle in progress is
        # also joinable, but it has no assembly deadline to compare against.
        chosen = max(candidates, key=lambda row: row.remaining or 0)
        expires = now + chosen.remaining if chosen.remaining is not None else None

        def same_joint(f: Frame) -> Point | None:
            for row in LevyView(f).joints():
                if math.dist(row.button, chosen.button) >= 6:
                    continue
                if expires is None and row.remaining is None:
                    return row.button
                if expires is not None and row.remaining is not None and abs(self.clock() + row.remaining - expires) < 3:
                    return row.button
            return None

        try:
            self.loop.step("同一行的联合征缴舰队和加入", same_joint, timeout=1.5, stabilize=True)
        except (ObservationTimeout, InputNotSent):
            self._back()
            self.retry_star = self.clock() + 3
            return True
        if expires is None:
            self.emit("levy_battle_join")
        try:
            self.loop.wait("联合集结航行页", lambda f: True if LevyView(f).join_setup() else None, 6)
            selected = self._select_dispatch(recall=False)
        except (ObservationTimeout, InputNotSent):
            return self._skip_joint("selection")
        if not selected:
            leave_joint_setup(self.loop, self.emit)
            return True
        latest_departure = None
        if expires is not None:
            try:
                travel = self.loop.wait("首舰航行时间", lambda f: LevyView(f).sail_seconds(), 4)
            except ObservationTimeout:
                if not self.options.retry_forever:
                    raise
                return self._skip_joint("travel")
            latest_departure = expires - travel
            if self.clock() + 2 >= latest_departure:
                leave_joint_setup(self.loop, self.emit)
                self.emit("levy_too_late")
                self.unreachable.append(expires)
                self.retry_star = self.clock() + (0 if len(candidates) > 1 else 6)
                return len(candidates) > 1

        def timely() -> bool:
            return not self._reason() and (latest_departure is None or self.clock() + 1 < latest_departure)

        try:
            sent = self.loop.step("首舰黄色集结 30 体力", lambda f: LevyView(f).join_confirm(),
                                  before_click=timely, timeout=4)
        except InputNotSent:
            self.retry_star = self.clock() + 3
            sent = False
        except (ObservationTimeout, UnstableControl):
            if not self.options.retry_forever:
                raise
            return self._skip_joint("confirm")
        if not sent:
            leave_joint_setup(self.loop, self.emit)
            return True
        self._settle("joint")
        return True

    def _lead_due(self) -> bool:
        if not self.cfg.lead_per_hour or self.finishing or self._reason():
            return False
        now = self.clock()
        while self.lead_times and now - self.lead_times[0] >= 3600:
            self.lead_times.popleft()
        return now >= self.retry_lead and len(self.lead_times) < self.cfg.lead_per_hour

    def _leave_lead(self) -> None:
        """Only navigation failed. Release the known screen, never a purchase dialog."""
        current = EventView(self.io.frame())
        if current.lead_setup():
            self.loop.step("退出主动集结设置", lambda f: (460, 470) if EventView(f).lead_setup() else None,
                           stabilize=True, timeout=4)
        elif current.events_back():
            self.loop.step("退出断流行动", lambda f: EventView(f).events_back(), timeout=4, stabilize=True)
        self.loop.wait("断流行动返回星图", Frame.repair_view, 6)
        self.retry_lead = self.clock() + 60
        self.emit("lead_unavailable")

    def _lead_button(self, f: Frame) -> Point | None:
        view = EventView(f)
        if view.lead_setup() and view.wrong_system():
            raise _DifferentSystem
        return view.lead_confirm()

    def _lead_once(self, level: int) -> bool:
        for attempt in range(2):
            if not self._lead_due():
                return False
            if attempt:
                # Never reuse the pre-jump red button or a stale card.
                view = EventView(self.io.frame())
                if not view.lead_target(level):
                    self.loop.step("抵达后重新定位同等级联合舰队", lambda f:
                                   v.orbit_target(level) if (v := EventView(f)).ready() else None,
                                   timeout=4, stabilize=True, sample_interval=0.06, before_click=self._lead_due)
            def target(f: Frame) -> Point | None:
                v = EventView(f)
                if self._star_due(v):
                    raise _PriorityChanged
                return v.lead_target(level) if v.ready() else None

            # During camera travel the card can move again even after two
            # matching frames. Only the red, non-submitting step is repeatable.
            for navigation in range(2):
                card = self.loop.wait("联合征缴舰队等级和红色集结 30", target, 9)
                if not self.loop.step("主动集结目标", target, timeout=5, stabilize=True, sample_interval=0.06,
                                      before_click=self._lead_due):
                    return False
                try:
                    self.loop.wait("主动集结选船页", lambda f: EventView(f).lead_setup() or None, 5)
                    break
                except ObservationTimeout:
                    if navigation or not target(self.io.frame()):
                        raise
            if not self._select_dispatch(recall=False, lead=True):
                return False
            reserved = False
            try:
                if not self.loop.step("首舰主动集结 30 体力", self._lead_button,
                                      stabilize=True, timeout=4, before_click=self._lead_due):
                    return False
            except _DifferentSystem:
                pass
            else:
                # Reserve the slot at the final input, not at settlement. An
                # uncertain result still consumes the hourly budget.
                self.lead_times.append(self.clock())
                reserved = True
                self.loop.unverified = True
                if not self.loop.rally_rejected_for_system():
                    return True
                # Explicit rejection, not an unknown payment. Keep the
                # reservation until AP has also been checked.
                self.loop.unverified = False
                self.ap_checked = -math.inf
            if attempt or not self.actions.jump(level, card, timeout=self.options.result_timeout):
                return False
            self.target_timeouts = 0  # Searches in the previous system no longer apply.
            # A toast can be returned only after pressing the gold button.
            # Recheck AP as well before releasing a rejected reservation.
            before = self.ap
            self.ap = self._points()
            if self.ap < before:
                raise CycleError("setup_retry_ap_changed")
            if reserved:
                self.lead_times.pop()
            if self.options.auto_deploy:
                self.actions.deploy()
        return False

    def _try_lead(self) -> bool:
        if self.ap < JOINT_AP:
            self._refill(JOINT_AP)
            return True
        self.emit("lead_search")
        try:
            level = self.actions.discover()
            sent = level is not None and self._lead_once(level)
        except _PriorityChanged:
            self.emit("levy_preempt")
            return True
        except (ObservationTimeout, InputNotSent):
            if self.loop.unverified:
                raise
            sent = False
        if not sent:
            if self.loop.unverified:
                raise CycleError("levy_unsettled")
            self._leave_lead()
            return True  # refresh the map, AP if necessary, and star priority
        self.emit("lead_quota", used=len(self.lead_times), limit=self.cfg.lead_per_hour)
        # The post-submit path is deliberately outside the navigation handler.
        self._settle("lead")
        self.loop.unverified = False
        return True

    def _defer_recall(self, delay: float, *, empty: bool) -> None:
        # Only gate the station route. Keep the scheduler, stars, fresh gold
        # searches and stop controls live for the whole cooldown.
        self.recall_ready_at = self.clock() + delay
        self.emit("levy_recall_wait" if empty else "levy_recall_unreadable", delay=math.ceil(delay))

    def _leave_recall(self, *, empty: bool = False) -> None:
        """Dismiss only a verified recall panel/menu, never a purchase dialog."""
        close_station(self.loop)
        if not self._reason():
            self._defer_recall(RECALL_WINDOW if empty else RECALL_RECHECK, empty=empty)
            self._ready()
            self._retry_search("missing")

    def _can_recall(self) -> bool:
        return (self.cfg.auto_recall and not self.finishing and not self._reason() and not self.loop.unverified
                and self.clock() >= max(self.recall_ready_at, self.same_search_until))

    def _target_timeout(self, count: int) -> None:
        """Only completed gold searches on a verified, empty map can trigger recall."""
        if self._can_recall():
            view = LevyView(self.io.frame())
            if self._star_due(view):
                self.emit("levy_preempt")
                return
            if view.ready() and view.gold() and not view.vessel_title:
                if count >= RECALL_AFTER_TIMEOUTS:
                    self._recall(timeouts=count)
                    return
                self.target_timeouts = count
        self._retry_search("target")

    def _recall(self, *, timeouts: int = 0) -> None:
        if not self._can_recall():
            self._retry_search("target" if timeouts else "missing")
            return

        def nebula(f: Frame) -> Point | None:
            view = LevyView(f)
            if self._star_due(view):
                raise _PriorityChanged
            if timeouts and (not view.gold() or view.vessel_title):
                # A late card invalidates the entire streak, even if it moves
                # away again while we are checking the nebula button.
                raise UnstableControl("召回前搜索画面已变化，重新搜寻。")
            return view.nebula()

        self.target_timeouts = 0
        if timeouts:
            self.emit("levy_timeout_recall", timeouts=timeouts)
        else:
            self.emit("levy_returning")
        try:
            if not self.loop.step("星云", nebula, before_click=self._can_recall, timeout=4):
                return
        except _PriorityChanged:
            self.emit("levy_preempt")
            return
        except (ObservationTimeout, InputNotSent, UnstableControl):
            self._retry_search("nebula")
            return
        remaining = recall_from_galaxy(self.loop, self.actions, lambda: not self._reason())
        if not remaining:
            self._leave_recall(empty=remaining == 0)
            return
        self.recalls += 1
        now = self.clock()
        previous, self.last_recall_at = self.last_recall_at, now
        # Do not burn both charges on identical misses after returning home.
        # A verified new sortie clears this guard, not the rolling quota.
        self.same_search_until = now + RECALL_WINDOW
        self.unreachable.clear()
        self.emit("levy_recall_sent", recalls=self.recalls)
        if previous is not None and now - previous < RECALL_WINDOW:
            self._defer_recall(previous + RECALL_WINDOW - now, empty=True)
        elif remaining == 1:
            # One charge was used outside this run; its expiry is unknown.
            self._defer_recall(RECALL_WINDOW, empty=True)
        self.loop.wait("召回后已返回星图", Frame.repair_view, 18)
        self._ready()

    def _retry_search(self, reason: str) -> None:
        """No attack was sent. Return to the scheduler, not a stale target."""
        if self.finishing:
            # F9 and the run limit must never start an unbounded cleanup loop.
            raise CycleError("levy_missing")
        if self._reason():
            return
        self.loop.wait("未提交出击，重新确认星图与空闲首舰",
                       lambda f: True if LevyView(f).ready() else None, 4)
        self.search_misses += 1
        delay = min(12, 2 ** min(self.search_misses, 4))
        self.retry_solo = self.clock() + delay
        extra = {}
        if self.target_timeouts:
            extra.update(timeouts=self.target_timeouts, threshold=RECALL_AFTER_TIMEOUTS)
        elif self.cfg.auto_recall and reason in ("missing", "target"):
            remaining = max(self.recall_ready_at, self.same_search_until) - self.clock()
            if remaining > 0:
                extra["recall_wait"] = math.ceil(remaining)
        self.emit("levy_search_retry", reason=reason, delay=delay, misses=self.search_misses, **extra)

    def _solo(self) -> None:
        # An interruption, a failed icon click or even a partial card breaks
        # consecutiveness. Only a clean target timeout carries the count on.
        previous_timeouts, self.target_timeouts = self.target_timeouts, 0
        saw_card = False
        clear_frames = 0

        def guard(f: Frame) -> LevyView:
            v = LevyView(f)
            if self._star_due(v):
                raise _PriorityChanged
            return v

        def opened(f: Frame) -> str | None:
            nonlocal saw_card
            v = guard(f)
            if v.attack():
                return "target"
            if self.cfg.auto_recall and v.map and v.vessel_title:
                saw_card = True
            if v.missing_target():
                return "missing"
            return None

        def running() -> bool:
            return bool(self.finishing) or not self._reason()

        def attack_button(f: Frame) -> Point | None:
            nonlocal clear_frames
            point = guard(f).attack()
            view = f.repair_view() if point is not None else None
            clear_frames = clear_frames + 1 if view is not None and view.button is None else 0
            return point

        # Retry only observation failures before the final click. Refills,
        # recalls and all post-submit checks stay outside this handler.
        phase = "icon"
        try:
            if self.ap < SOLO_AP:
                self.loop.wait("补充前核对金色征缴图标", lambda f: guard(f).gold(), 5)
                result = "refill"
            else:
                if not self.loop.step("右侧金色征缴活动", lambda f: v.gold() if (v := guard(f)).ready() else None,
                                      before_click=running, stabilize=True, timeout=5):
                    return
                phase = "target"
                result = self.loop.wait("30 级至高教征缴舰或明确的找不到提示", opened, 8)
                if result == "target":
                    # Panning can move the card between two valid detections.
                    # Keep sampling until *consecutive* verified positions agree.
                    phase = "unstable"
                    if not self.loop.step("首舰攻击 30 级征缴舰（10 体力）", attack_button,
                                          before_click=running, stabilize=True, sample_interval=0.06, timeout=4):
                        return
        except _PriorityChanged:
            self.emit("levy_preempt")
            return
        except (ObservationTimeout, InputNotSent) as exc:
            if phase != "target" or saw_card or not isinstance(exc, ObservationTimeout):
                self._retry_search(phase)
                return
            result = "timeout"
        if result == "timeout":
            self._target_timeout(previous_timeouts + 1)
        elif result == "refill":
            self._refill(SOLO_AP)
        elif result == "missing":
            self._recall()
        else:
            self._settle("solo", wrench_clear=clear_frames >= 2)

    def _idle_after_return(self, *, require_wrench: bool = False) -> bool:
        # The gold wrench means a repair is available, not that ship 1 is
        # still out. It can also appear after a sortie without an AP charge.
        def verified(f: Frame) -> bool | None:
            if not LevyView(f).ready():
                return None
            if require_wrench:
                view = f.repair_view()
                return bool(view is not None and view.button is not None)
            return True

        try:
            return self.loop.wait("复核首舰已返回空闲", verified, 4)
        except ObservationTimeout:
            return False

    def _repair_returned(self) -> None:
        if self.options.repair_after_rally:
            view = self.loop.wait("维修前星图", Frame.repair_view)
            repaired = self.loop.repair_fleet() if view.button is not None else False
            if repaired:
                self.repairs += 1
            self.emit(repair_event(repaired), repairs=self.repairs)

    def _check_charge(self, cost: int, *, short_return: bool = False) -> tuple[int, str]:
        """Verify a return without ever sending a new order."""
        before_time = self.ap_checked
        deadline = self.clock() + self.options.result_timeout
        previous = None
        previous_matched = False
        delay = 3
        while True:
            previous_time = self.ap_checked
            after = self._points()
            if (short_return or previous is not None) and not self._idle_after_return(require_wrench=short_return):
                break
            recovered = math.ceil((self.ap_checked - before_time) / 180)
            matches = charge_matches(self.ap, after, cost, recovered)
            if matches and not short_return:
                return after, "round_confirmed"  # Also covers a delayed debit.
            if previous is not None:
                # Account AP is shared across ships. Require consecutive
                # consistent samples, allowing only passive regeneration.
                regen = math.ceil((self.ap_checked - previous_time) / 180)
                if previous <= after <= previous + regen:
                    if short_return:
                        # An idle badge alone is not evidence of a sortie. The
                        # fresh wrench must persist through BOTH matching reads.
                        if previous_matched and matches:
                            return after, "round_confirmed"
                        raise CycleError("levy_not_departed", f"AP: {self.ap} → {previous} → {after} (cost {cost})")
                    if self.ap <= previous and after <= self.ap + recovered:
                        return after, "round_no_charge"
                    return after, "round_ap_resynced"
                if self.finishing or self._reason() or self.clock() + delay >= deadline:
                    break
            self.emit("levy_check_charge", ap_before=self.ap, ap=after, cost=cost, delay=delay)
            self.io.pause(delay)
            if not self._idle_after_return(require_wrench=short_return):
                break
            previous, previous_matched = after, matches
            delay = min(12, delay * 2)
        raise CycleError("levy_ap_mismatch", f"AP: {self.ap} → {after} (cost {cost})")

    def _uncharged_exit(self, ap: int | None) -> Point | None:
        if ap is None or not math.isfinite(self.ap_checked):
            return None
        recovered = math.ceil((self.clock() - self.ap_checked) / 180)
        return (460, 470) if self.ap <= ap <= self.ap + recovered else None

    def _dismiss_unaccepted_lead(self) -> None:
        """Dismiss a retained setup, never re-click the order or assume success."""
        def dismiss(f: Frame) -> Point | None:
            return self._uncharged_exit(EventView(f).open_lead_ap())

        self.emit("lead_verify_open", ap_before=self.ap)
        try:
            self.loop.step("未出发且未扣费的主动集结面板", dismiss, timeout=3,
                           stabilize=True, sample_interval=0.4)
            self.loop.wait("关闭集结设置后返回星图", Frame.repair_view, 8)
        except (ObservationTimeout, InputNotSent) as exc:
            raise CycleError("levy_not_departed", str(exc)) from exc
        self.io.pause(0.5)

    @staticmethod
    def _clear_idle(v: LevyView, ship: FirstShip | None) -> bool:
        if not (ship and ship.selected and ship.idle and v.gold()):
            return False
        repair = v.f.repair_view()
        return repair is not None and repair.button is None

    def _join_check(self, watch: _PendingJoin, v: EventView, ship: FirstShip | None, deadline: float) -> bool:
        """Keep observing this Join. True permits an AP check, never a new order."""
        def allowed() -> bool:
            return not self.finishing and not self._reason() and self.clock() < deadline

        if not allowed():
            raise CycleError("levy_not_departed")
        if v.map:
            stage = "idle" if self._clear_idle(v, ship) else "map"
        elif v.war_back():
            stage = "list"
        elif v.join_setup():
            stage = "setup"
        else:
            stage = "unknown"
        if stage != watch.stage:
            watch.stage, watch.since = stage, self.clock()
            self.emit("levy_wait_departure", stage=stage, remaining=max(0, math.ceil(deadline - watch.since)))
            return False
        if self.clock() - watch.since < 2:
            return False
        if stage == "idle":
            return True
        if stage not in {"list", "setup"} or stage in watch.exited:
            return False

        # An outstanding order must never use the weak pre-submit Esc path.
        # Only leave a verified list or a retained, uncharged first-slot form.
        def exit_point(f: Frame) -> Point | None:
            view = EventView(f)
            if stage == "list":
                return None if f.map_search() else view.war_back()
            return self._uncharged_exit(view.open_join_ap())

        try:
            if self.loop.step("复核联合集结返回入口", exit_point, stabilize=True,
                              timeout=1, sample_interval=0.4, before_click=allowed):
                watch.exited.add(stage)
                self.emit("levy_join_back", stage=stage)
        except (ObservationTimeout, InputNotSent):
            # The form may have vanished while sampling. Reacquire the HUD.
            watch.since = self.clock()
        return False

    def _verify_idle_miss(self, *, joint: bool = False) -> int | None:
        """Prove no charge, or return None if the original Join has just deployed."""
        before_time = self.ap_checked
        previous = self.ap
        self.emit("levy_verify_idle_miss")

        def idle(frame: Frame) -> bool | None:
            view = LevyView(frame)
            ship = view.first()
            if joint and not ship:
                # The profile close animation can hide the fleet for a few frames.
                return None
            if joint and ship and ship.deployed:
                # Profile reads changed ap_checked, but settlement must still
                # measure regeneration from the pre-order reading.
                self.ap_checked = before_time
                return False
            if not self._clear_idle(view, ship):
                raise CycleError("levy_not_departed")
            return True

        def check_map() -> bool:
            try:
                return self.loop.wait("复核空闲首舰和星图", idle, 3, interval=0.25)
            except ObservationTimeout as exc:
                raise CycleError("levy_not_departed", str(exc)) from exc

        # Sample the idle ship between reads, not just once after waiting.
        # A delayed debit, departure or new wrench invalidates this path.
        for attempt in range(3):
            if attempt:
                for _ in range(6):
                    self.io.pause(0.5)
                    if not check_map():
                        return None
            if not check_map():
                return None
            after = self._points()
            if not check_map():
                return None
            recovered = math.ceil((self.ap_checked - before_time) / 180)
            if not previous <= after <= self.ap + recovered:
                raise CycleError("levy_not_departed", f"AP: {self.ap} → {previous} → {after}")
            previous = after
        return previous

    def _settle(self, kind: str, *, wrench_clear: bool = False) -> None:
        self.target_timeouts = 0
        start = self.clock()
        self.emit("round_submitted", activity=kind, flagship=1, ap_before=self.ap)
        departed = False
        uncharged_ap = None
        pending_join = _PendingJoin() if kind == "joint" and self.options.retry_forever else None
        idle_since = None
        open_since = None
        panned = False
        departure_check = start + 16
        deadline = start + self.options.result_timeout
        overdue = False
        while True:
            now = self.clock()
            # A long march is not a failed submission. Keep the same pending
            # order, observe only, and never retry the dispatch on a timeout.
            if overdue and self._reason():
                raise CycleError("levy_unsettled")
            if now >= deadline:
                if pending_join and not departed:
                    raise CycleError("levy_not_departed", f"Joint: {pending_join.stage or 'unknown'} ({int(now - start)}s)")
                if not departed or not self.options.retry_forever or self.finishing or self._reason():
                    raise CycleError("levy_unsettled")
                overdue = True
                self.emit("levy_wait_return", activity=kind, elapsed=int(now - start))
                deadline = now + self.options.result_timeout
            v = EventView(self.io.frame())
            ship = v.first()
            # The planet panel can obscure the fleet column immediately after
            # joining. Uncover it once; never click Recall or repeat Join.
            if (pending_join and not panned and not ship
                    and not v.map and now - start >= 2 and self.actions.pan_home(v)):
                panned = True
                departure_check = self.clock() + 16
                idle_since = None
                pending_join.stage = ""
                continue
            if kind == "lead" and not departed and self.options.retry_forever and not ship and v.lead_setup():
                if open_since is None:
                    open_since = self.clock()
            else:
                open_since = None
            # A previous repair icon, the second/third ship's timer or the same
            # starred rally persisting on the map says nothing about this order.
            if ship and ship.deployed:
                if not departed:
                    self.emit("levy_departed")
                departed = True
            # A very short solo sortie can return between badge samples.
            # Never use this fallback for joint rallies or a pre-existing wrench.
            fresh = False
            if not departed and kind == "solo" and wrench_clear and ship and ship.selected and ship.idle:
                view = v.f.repair_view()
                fresh = view is not None and view.button is not None
            elapsed = self.clock() - start
            if ship and ship.idle and (departed or fresh):
                if idle_since is None:
                    idle_since = self.clock()
                elif self.clock() - idle_since >= 1 and (departed or elapsed >= 16):
                    break
            else:
                idle_since = None
            if not departed and self.clock() >= departure_check and not fresh:
                if pending_join:
                    check_idle = self._join_check(pending_join, v, ship, deadline)
                elif open_since is not None and self.clock() - open_since >= 2:
                    self._dismiss_unaccepted_lead()
                    check_idle = True
                elif kind == "solo" and wrench_clear and ship and ship.selected and ship.idle:
                    check_idle = True
                else:
                    raise CycleError("levy_not_departed")
                if check_idle:
                    uncharged_ap = self._verify_idle_miss(joint=kind == "joint")
                    if uncharged_ap is not None:
                        break
                    departed = True
                    self.emit("levy_departed")
            if overdue:
                self.io.pause(1)
            else:
                self.io.pause(0.1 if not departed and elapsed < 3 else 0.4)
        cost = SOLO_AP if kind == "solo" else JOINT_AP
        before = self.ap
        if uncharged_ap is not None:
            self.ap, outcome = uncharged_ap, "round_no_charge"
            if kind == "lead" and self.lead_times:
                # The setup persisted AND three independent profile reads
                # verified no debit. Release only this rejected reservation.
                self.lead_times.pop()
        else:
            if not departed:
                self.emit("levy_verify_short_return")
            self.ap, outcome = self._check_charge(cost, short_return=not departed)
        if outcome != "round_confirmed":
            if outcome == "round_ap_resynced":
                self.resynced += 1
            self.emit(outcome, activity=kind, ap_before=before, ap=self.ap, cost=cost, resynced=self.resynced)
            if kind == "lead" and outcome == "round_no_charge":
                # Gate only new leads, not the whole runner. Set this before
                # repair so recovery on the map cannot bypass the cooldown.
                minutes = self.cfg.lead_retry_minutes
                self.retry_lead = self.clock() + minutes * 60
                self.emit("lead_cooldown", minutes=minutes, solo=self.cfg.solo, priority=self.cfg.priority)
            elif kind == "lead":
                # A shared AP discrepancy isn't proof that the rally failed.
                self.retry_lead = self.clock() + 60
            if uncharged_ap is None:
                self._repair_returned()
            if self.finishing and self.ap >= CAPACITY:
                raise CycleError("cleanup_limit")
            if kind != "lead":
                self.retry_solo = self.clock() + 3
            if kind == "joint":
                self.retry_star = self.clock() + 8
            return
        if kind == "joint":
            self.joint += 1
            self.unreachable.clear()
        elif kind == "lead":
            self.led += 1
        else:
            self.solo += 1
        if self.finishing:
            self.cleanup += 1
        self.same_search_until = 0.0
        self.retry_star = 0
        self.retry_solo = 0
        self.search_misses = 0
        self.emit("round_confirmed", completion="levy_" + kind, rallies=self.solo + self.joint + self.led,
                  solo=self.solo, joint=self.joint, led=self.led)
        self._repair_returned()

    def run(self, *, resume: bool = False) -> LevySummary:
        if not resume:
            self.started = self.clock()
            self.emit("levy_started")
        allowance = 0
        self.ap = self._points()
        while True:
            if not self.finishing and (reason := self._reason()):
                self.finishing = reason
                self.retry_solo = 0
                self.emit("finishing", reason=reason)
                self.ap = self._points()
                # Bound cleanup attempts even with passive regeneration.
                allowance = max(0, math.ceil((self.ap - CAPACITY + 1) / (SOLO_AP - 3)))
            if self.finishing:
                if self.ap < CAPACITY or (self.options.strict_count and self._at_limit()):
                    break
                if not self.cfg.solo or self.cleanup >= allowance:
                    raise CycleError("cleanup_limit")
            self._ready()
            if self.finishing and self.ap < CAPACITY:
                break
            if not self.finishing and self._reason():
                continue
            # A joint-only wait can last for hours. Do not compare a new
            # charge to an AP reading from before a long spell of regeneration.
            if self.clock() - self.ap_checked >= 180:
                self.ap = self._points()
                continue
            if self.options.auto_deploy and not self.finishing and self.actions.deploy():
                continue
            if self._star_due(LevyView(self.io.frame())) and self._try_joint():
                continue
            if self._lead_due() and self._try_lead():
                continue
            if self.cfg.solo and self.clock() >= self.retry_solo and (self.finishing or not self._reason()):
                self._solo()
            else:
                self.io.pause(0.6)
        return LevySummary(reason=self.finishing, ap=self.ap, capacity=CAPACITY, rallies=self.solo + self.joint + self.led,
                           batches=0, refills=self.refills, cleanup=self.cleanup,
                           elapsed_seconds=round(self.clock() - self.started, 1), repairs=self.repairs,
                           solo=self.solo, joint=self.joint, led=self.led, recalls=self.recalls, resynced=self.resynced)
