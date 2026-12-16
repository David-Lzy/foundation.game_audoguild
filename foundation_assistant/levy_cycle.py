"""One first-flagship job at a time. Navigation is not a submission."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Callable

from .levy_vision import JOINT_AP, SOLO_AP, LevyView
from .tribute_cycle import CAPACITY, CycleError, CycleOptions, CycleSummary, Event
from .tribute_loop import ObservationTimeout, TributeLoop
from .tribute_loop_vision import Frame, Point


@dataclass(frozen=True)
class LevySummary(CycleSummary):
    solo: int = 0
    joint: int = 0
    recalls: int = 0


class _PriorityChanged(Exception):
    """A new signal appeared before the red button was pressed."""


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
        self.unreachable: list[float] = []
        self.star_absent: float | None = None
        self.ap = self.solo = self.joint = self.repairs = self.refills = self.recalls = self.cleanup = 0
        self.after_recall = False
        self.finishing = ""

    def _reason(self) -> str:
        if self.options.total_rallies is not None and self.solo + self.joint >= self.options.total_rallies:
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

    def _close_setup(self) -> None:
        # This is outside the modal controls. Only dismiss the verified sailing
        # setup, never an unrelated popup or a purchase dialog.
        self.loop.step("收起航行选择", lambda f: (460, 470) if LevyView(f).join_setup() else None)
        self.loop.wait("返回星图", Frame.repair_view)

    def _select_dispatch(self, *, recall: bool) -> None:
        def valid(v: LevyView) -> bool:
            return v.recall_setup() if recall else v.join_setup()

        def choose(f: Frame) -> Point | None:
            v = LevyView(f)
            return v.dispatch_ship(recall=recall) if valid(v) and not v.selected_dispatch(recall=recall) else None

        if not LevyView(self.io.frame()).selected_dispatch(recall=recall):
            self.loop.step("选择第一艘旗舰", choose, timeout=4)
        self.loop.wait("选船页首舰金框", lambda f: True if (
            valid(v := LevyView(f)) and v.selected_dispatch(recall=recall)) else None, 5)

    def _try_joint(self) -> bool:
        """True means reevaluate the map, False permits the lower-priority job."""
        self.emit("levy_star")
        try:
            self.loop.step("带星集结旗", lambda f: v.star() if (v := LevyView(f)).ready() else None,
                           timeout=1.5, stabilize=True)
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
        except ObservationTimeout:
            self._back()
            self.retry_star = self.clock() + 3
            return True
        if expires is None:
            self.emit("levy_battle_join")
        try:
            self.loop.wait("联合集结航行页", lambda f: True if LevyView(f).join_setup() else None, 6)
        except ObservationTimeout:
            current = LevyView(self.io.frame())
            if current.war_back():
                self._back()
            elif not current.ready():
                raise
            self.emit("levy_join_unavailable")
            self.retry_star = self.clock() + 6
            return False
        self._select_dispatch(recall=False)
        latest_departure = None
        if expires is not None:
            travel = self.loop.wait("首舰航行时间", lambda f: LevyView(f).sail_seconds(), 4)
            latest_departure = expires - travel
            if self.clock() + 2 >= latest_departure:
                self._close_setup()
                self.emit("levy_too_late")
                self.unreachable.append(expires)
                self.retry_star = self.clock() + (0 if len(candidates) > 1 else 6)
                return len(candidates) > 1

        def timely() -> bool:
            return not self._reason() and (latest_departure is None or self.clock() + 1 < latest_departure)

        if not self.loop.step("首舰黄色集结 30 体力", lambda f: LevyView(f).join_confirm(),
                              before_click=timely, timeout=4):
            self._close_setup()
            return True
        self._settle("joint")
        return True

    def _recall(self) -> None:
        if self.finishing or self.after_recall or self.recalls >= self.cfg.recall_limit:
            raise CycleError("levy_missing")
        self.emit("levy_returning")
        self.loop.step("星云", lambda f: LevyView(f).nebula())
        self.loop.step("星图蓝色驻地（不是母港）", lambda f: LevyView(f).station(), stabilize=True)
        self.loop.step("驻地蓝色定位标记下的星球", lambda f: LevyView(f).surface(), timeout=16, stabilize=True)
        page = self.loop.wait("选择目标中的星球或驻地菜单", lambda f:
                              "menu" if (v := LevyView(f)).recall_menu() else "planet" if v.planet() else None)
        if page == "planet":
            self.loop.step("星球行（不选玩家）", lambda f: LevyView(f).planet())
        self.loop.step("驻地召回选船页", lambda f: LevyView(f).recall_menu())
        self.loop.wait("传送舰队选择", lambda f: True if LevyView(f).recall_setup() else None)
        self._select_dispatch(recall=True)
        if not self.loop.step("有剩余次数的单舰召回", lambda f: LevyView(f).recall_confirm(),
                              timeout=4, before_click=lambda: not self._reason()):
            raise CycleError("levy_recall_cancelled")
        self.recalls += 1
        self.after_recall = True
        self.unreachable.clear()
        self.emit("levy_recall_sent", recalls=self.recalls)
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
        self.emit("levy_search_retry", reason=reason, delay=delay, misses=self.search_misses)

    def _solo(self) -> None:
        def guard(f: Frame) -> LevyView:
            v = LevyView(f)
            if self._star_due(v):
                raise _PriorityChanged
            return v

        def opened(f: Frame) -> str | None:
            v = guard(f)
            if v.attack():
                return "target"
            if v.missing_target():
                return "missing"
            return None

        def running() -> bool:
            return bool(self.finishing) or not self._reason()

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
                    if not self.loop.step("首舰攻击 30 级征缴舰（10 体力）", lambda f: guard(f).attack(),
                                          before_click=running, stabilize=True, sample_interval=0.06, timeout=4):
                        return
        except _PriorityChanged:
            self.emit("levy_preempt")
            return
        except ObservationTimeout:
            self._retry_search(phase)
            return
        if result == "refill":
            self._refill(SOLO_AP)
        elif result == "missing":
            if not self._reason() and not self.after_recall and self.recalls < self.cfg.recall_limit:
                self._recall()
            else:
                self._retry_search("missing")
        else:
            self._settle("solo")

    def _idle_after_return(self) -> bool:
        # The gold wrench means a repair is available, not that ship 1 is
        # still out. It can also appear after a sortie without an AP charge.
        try:
            return self.loop.wait("复核首舰已返回空闲", lambda f: True if LevyView(f).ready() else None, 4)
        except ObservationTimeout:
            return False

    def _repair_returned(self) -> None:
        if self.options.repair_after_rally:
            view = self.loop.wait("维修前星图", Frame.repair_view)
            if view.button is not None and self.loop.repair_fleet():
                self.repairs += 1
                self.emit("repair_done", repairs=self.repairs)
            else:
                self.emit("repair_skipped", repairs=self.repairs)

    def _settle(self, kind: str) -> None:
        start = self.clock()
        self.emit("round_submitted", activity=kind, flagship=1, ap_before=self.ap)
        departed = False
        idle_since = None
        deadline = start + self.options.result_timeout
        while self.clock() < deadline:
            v = LevyView(self.io.frame())
            ship = v.first()
            # A previous repair icon, the second/third ship's timer or the same
            # starred rally persisting on the map says nothing about this order.
            if ship and ship.deployed:
                if not departed:
                    self.emit("levy_departed")
                departed = True
            if ship and ship.idle and departed:
                if idle_since is None:
                    idle_since = self.clock()
                elif self.clock() - idle_since >= 1:
                    break
            else:
                idle_since = None
            if not departed and self.clock() - start >= 16:
                raise CycleError("levy_not_departed")
            self.io.pause(0.4)
        else:
            raise CycleError("levy_unsettled")
        before_time = self.ap_checked
        after = self._points()
        cost = JOINT_AP if kind == "joint" else SOLO_AP
        # A ship can depart and return without a charge (e.g. a vanished
        # target). Distinguish this from a late debit and a pending order.
        if self.ap <= after <= self.ap + math.ceil((self.clock() - before_time) / 180):
            self.emit("levy_check_charge", ap=after)
            self.io.pause(3)
            if self._idle_after_return():
                first_read = after
                after = self._points()
                unspent = first_read <= after <= self.ap + math.ceil((self.clock() - before_time) / 180)
                if unspent and self._idle_after_return():
                    self.emit("round_no_charge", activity=kind, ap_before=self.ap, ap=after)
                    self.ap = after
                    self._repair_returned()
                    if self.finishing:
                        raise CycleError("cleanup_limit")
                    self.retry_solo = self.clock() + 3
                    if kind == "joint":
                        self.retry_star = self.clock() + 8
                    return
        # Allow passive recovery; reject an unrelated charge, refund or bad OCR.
        recovered = math.ceil((self.clock() - before_time) / 180)
        spent = self.ap - after
        if not max(1, cost - recovered) <= spent <= cost:
            raise CycleError("levy_ap_mismatch", f"AP: {self.ap} → {after} (cost {cost})")
        self.ap = after
        if kind == "joint":
            self.joint += 1
            self.unreachable.clear()
        else:
            self.solo += 1
        if self.finishing:
            self.cleanup += 1
        self.after_recall = False
        self.retry_star = 0
        self.retry_solo = 0
        self.search_misses = 0
        self.emit("round_confirmed", completion="levy_" + kind, rallies=self.solo + self.joint,
                  solo=self.solo, joint=self.joint)
        self._repair_returned()

    def run(self) -> LevySummary:
        self.started = self.clock()
        allowance = 0
        self.emit("levy_started")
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
                if self.ap < CAPACITY or (self.options.strict_count and
                                          self.solo + self.joint >= self.options.total_rallies):
                    break
                if not self.cfg.solo or self.cleanup >= allowance:
                    raise CycleError("cleanup_limit")
            self._ready()
            if not self.finishing and self._reason():
                continue
            # A joint-only wait can last for hours. Do not compare a new
            # charge to an AP reading from before a long spell of regeneration.
            if self.clock() - self.ap_checked >= 180:
                self.ap = self._points()
                continue
            if self._star_due(LevyView(self.io.frame())) and self._try_joint():
                continue
            if self.cfg.solo and self.clock() >= self.retry_solo and (self.finishing or not self._reason()):
                self._solo()
            else:
                self.io.pause(0.6)
        return LevySummary(reason=self.finishing, ap=self.ap, capacity=CAPACITY, rallies=self.solo + self.joint,
                           batches=0, refills=self.refills, cleanup=self.cleanup,
                           elapsed_seconds=round(self.clock() - self.started, 1), repairs=self.repairs,
                           solo=self.solo, joint=self.joint, recalls=self.recalls)
