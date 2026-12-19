"""Evidence for a single Tribute order. Navigation can retry; an order cannot."""
from __future__ import annotations

import math
import re

from .event_actions import EventActions
from .event_vision import EventView
from .fleet_control import (
    RECALL_RECHECK, RECALL_WINDOW, charge_matches, close_station, recall_from_galaxy, select_dispatch,
)
from .tribute_cycle import AP_COST, CAPACITY, CycleError, CycleLoop, RallyReceipt
from .tribute_loop import ObservationTimeout, UnstableControl
from .tribute_loop_vision import Frame, Point, compact


NO_TRIBUTE = re.compile(
    r"(?:目前|當前|本|所在|該)?(?:星系|星區|附近|範圍)?(?:內|中)?"
    r"(?:找不到|未找到|未搜尋到|搜尋不到|沒有找到|沒有|暫無)(?:符合條件的)?(?:目標|貢品船)[。!.]?"
)


class TributeView(EventView):
    """Keep the Levy language gate intact. Tribute has English setup labels too."""

    def mode(self) -> str | None:
        if self.map and self.find("first_body", (28, 240, 104, 313), 0.79):
            return self.formation()
        return None

    def first_button(self, point: Point) -> bool:
        # setup_rally() already checks the Chinese template or English Rally + 30.
        # The panel follows the selected slot. A gold outline by itself is not enough.
        x, y = point
        return (675 <= x <= 830 and 810 <= y <= 910 and self.selected_dispatch() is True
                and self.f._colored_button(point, gold=True))

    def panel_ap(self) -> int | None:
        point = self.f.setup_rally()
        if not point or not self.first_button(point) or self.wrong_system():
            return None
        if not self.find("ap_icon", (1800, 5, 1872, 68), 0.82):
            return None
        value = compact(self.f.line((1848, 19, 1906, 50)))
        return int(value) if re.fullmatch(r"[0-9]{1,4}", value) else None


class TributeWatch:
    def __init__(self, loop: CycleLoop, actions: EventActions):
        self.loop, self.actions = loop, actions
        self.io, self.emit, self.clock = loop.io, loop.emit, loop.clock
        self.cfg = loop.options.tribute
        self.fixed = self.cfg.first_ship or loop.options.tribute_jump or self.cfg.recall
        self.ap_at = self.clock()
        self.retry_at = self.recall_at = self.same_search_until = 0.0
        self.last_recall = -math.inf
        self.recalls = self.misses = 0

    def allowed(self) -> bool:
        # Cleanup is a separate, explicitly bounded run, not an unlimited retry.
        return self.loop.finishing or not self.loop.stopping()

    def _read(self) -> int:
        ap, cap = self.loop.read_action_points()
        if cap != CAPACITY or not 0 <= ap <= 1000:
            raise CycleError("unknown_capacity", f"AP: {ap}/{cap}")
        self.emit("ap_read", ap=ap, capacity=cap)
        return ap

    def prepare(self, ap: int) -> bool:
        """Check the previous order before navigating. Never interrupt a busy ship."""
        self.tracked = self.departed = self.busy = False
        self.idle_since = self.panel_since = None
        self.previous_misses, self.misses = self.misses, 0
        self.notice = self.partial = False
        self.before = ap
        refresh = bool(self.retry_at)
        if self.retry_at and self.loop.finishing:
            raise CycleError("tribute_not_formed")
        if self.retry_at > self.clock():
            self.emit("tribute_cooldown", minutes=self.cfg.retry_minutes)
        while self.clock() < self.retry_at:
            if not self.allowed():
                return False
            self.io.pause(min(1, self.retry_at - self.clock()))
        self.retry_at = 0
        if not self.allowed():
            return False

        if self.fixed and TributeView(self.io.frame()).mode() == "group":
            if not self.loop.step("切换独立操作", lambda f: TributeView(f).switch_single(),
                                  stabilize=True, before_click=self.allowed):
                return False
            self.emit("levy_single")
        if self.cfg.check_idle or self.fixed:
            ship = TributeView(self.io.frame()).first()
            if self.fixed or (ship and ship.selected):
                if not ship or not ship.idle:
                    self.emit("levy_busy")

                    def idle(f: Frame) -> bool | None:
                        if not self.allowed():
                            return False
                        current = TributeView(f).first()
                        return True if current and current.idle else None

                    if not self.loop.wait("空闲首舰", idle, self.loop.options.result_timeout):
                        return False
                    refresh = True
                if self.fixed and not TributeView(self.io.frame()).ready():
                    self.loop.step("选择空闲首舰", lambda f: s.center if (
                        (s := TributeView(f).first()) and s.idle and not s.selected) else None,
                        stabilize=True, before_click=self.allowed)
                self.loop.wait("确认选中空闲首舰", lambda f: TributeView(f).ready() or None, 5)
                self.tracked = True
        if not self.allowed():
            return False
        if refresh or self.clock() - self.ap_at >= 180:
            self.emit("tribute_refresh_ap")
            self.before = self._read()
            self.ap_at = self.clock()
        if self.before < AP_COST:
            raise CycleError("not_enough_ap")
        return self.allowed()

    def select(self) -> bool:
        if not self.fixed:
            return self.allowed()
        return select_dispatch(self.loop, lambda v: v.selected_dispatch() if v.f.setup_rally() else None,
                               self.allowed)

    def cancel_navigation(self) -> None:
        """F9 during setup: dismiss only a known, not-yet-submitted form."""
        if not self.loop.unverified and self.io.frame().setup_rally():
            self.loop.step("收起未提交的贡品船集结", lambda f: (460, 470) if f.setup_rally() else None,
                           stabilize=True, timeout=3)
            self.loop.wait("确认已返回星图", Frame.repair_view, 8)

    def confirm(self, frame: Frame, point: Point | None) -> Point | None:
        if not point:
            return None
        verified = TributeView(frame).first_button(point)
        if self.fixed and not verified:
            return None
        # Without a fixed-slot request, preserve the game's own choice. Never
        # attribute the first ship's movements to a different selected slot.
        self.tracked = self.tracked and verified
        return point

    def observe(self, frame: Frame, sent: float) -> str | None:
        if not self.tracked:
            return None
        view = TributeView(frame)
        ship = view.first()
        now = self.clock()
        self.busy = bool(ship and ship.selected and ship.deployed)
        if self.busy and not self.departed:
            self.departed = True
            self.emit("tribute_departed")
        if self.departed and ship and ship.selected and ship.idle:
            if self.idle_since is None:
                self.idle_since = now
            elif now - self.idle_since >= 1:
                return "flagship_return"
        else:
            self.idle_since = None

        # A slow animation, disappeared button or idle badge alone is NOT
        # proof of a rejection. The same identifiable setup must remain open.
        if not self.departed and not view.map and now - sent >= 12 and frame.setup_rally():
            if self.panel_since is None:
                self.panel_since = now
            elif now - sent >= 16 and now - self.panel_since >= 2:
                self._close_unaccepted()
                return "retained_setup"
        else:
            self.panel_since = None
        return None

    def can_wait_for_return(self) -> bool:
        # An obscured sidebar at the exact timeout is not a failed order.
        # Only observe this trip; observe() still requires a stable idle ship.
        return (self.departed and self.cfg.wait_return and self.loop.options.retry_forever
                and not self.loop.finishing and not self.loop.stopping())

    def _close_unaccepted(self) -> None:
        def safe(f: Frame) -> Point | None:
            value = TributeView(f).panel_ap()
            if value is not None and self.before <= value <= self.before + self.regen_allowance():
                return (460, 470)
            return None

        self.emit("lead_verify_open", ap_before=self.before)
        self.loop.step("核对首舰及未扣费的贡品船集结设置", safe, stabilize=True, timeout=3)
        self.loop.wait("回到星图", Frame.repair_view, 8)

    def regen_allowance(self) -> int:
        return math.ceil((self.clock() - self.ap_at) / 180)

    def _check_idle(self, *, clear: bool, charged_return: bool = False) -> bool:
        """Return whether the sidebar contradicted a verified, charged return."""
        unstable = False
        stable_since = None

        def idle(frame: Frame) -> bool | None:
            nonlocal unstable, stable_since
            ship = TributeView(frame).first()
            if not ship:
                stable_since = None
                return None  # A profile close animation can still cover the sidebar.
            if clear and frame.repair_view().button is not None:
                raise CycleError("unverified_completion")
            conflict = ship.deployed or not ship.selected
            if conflict:
                if not charged_return:
                    raise CycleError("unverified_completion")
                if not unstable:
                    self.emit("tribute_verify_return", selected=ship.selected, deployed=ship.deployed)
                unstable = True
            if conflict or not ship.idle:
                stable_since = None
                return None
            if not unstable:
                return True
            if stable_since is None:
                stable_since = self.clock()
            return True if self.clock() - stable_since >= 1 else None

        while True:
            try:
                self.loop.wait("复核独立首舰已空闲", idle, timeout=12 if charged_return else 3)
                return unstable
            except ObservationTimeout as problem:
                if not charged_return:
                    raise
                if not self.can_wait_for_return() or not self.loop.retry_pause(problem):
                    raise CycleError("unverified_completion", "首舰状态持续不明，未重发集结。") from None
                # Keep the pending order. Never navigate or issue input here.
                # Require fresh stable observations and another AP check.
                unstable = True
                stable_since = None

    def settle(self, source: str) -> RallyReceipt:
        """Do not clear the outstanding order or count it until AP is reconciled."""
        retained = source == "retained_setup"
        previous = None
        previous_at = self.clock()
        for read in range(4):
            if retained:
                self._check_idle(clear=True)
            ap = self._read()
            recovered = self.regen_allowance()
            charged = not retained and charge_matches(self.before, ap, AP_COST, recovered)
            # Never turn a stale highlight into a cancellation or a second order.
            # Only a witnessed departure, stable return AND matching debit allow
            # the read-only grace period. A contradictory frame costs another AP check.
            returned = charged and self.departed and source == "flagship_return"
            observed_at = self.clock()
            if self.tracked and self._check_idle(clear=retained, charged_return=returned):
                verified = self._read()
                allowance = math.ceil((self.clock() - observed_at) / 180)
                if (not ap <= verified <= ap + allowance
                        or not charge_matches(self.before, verified, AP_COST, self.regen_allowance())):
                    raise CycleError("tribute_ap_uncertain", f"AP: {self.before} → {ap} → {verified}")
                self._check_idle(clear=False, charged_return=True)
                ap = verified
            if charged:
                self.same_search_until = 0
                return RallyReceipt(source, ap)
            # An enabled cancellation retry always needs positive proof of
            # no debit. Disabling AP reconciliation cannot waive that proof.
            possible_cancel = (retained or self.departed) and self.before <= ap <= self.before + recovered
            if not self.cfg.ap_recheck and not possible_cancel:
                break
            if retained and not (self.before <= ap <= self.before + recovered):
                break  # Late charge on a dismissed setup: never send again.
            if previous is not None:
                stable = previous <= ap <= previous + math.ceil((self.clock() - previous_at) / 180)
                if retained and not stable:
                    break
                if stable and self.tracked:
                    if (retained or self.departed) and self.before <= previous and ap <= self.before + recovered:
                        if read >= 2:
                            minutes = self.cfg.retry_minutes
                            if minutes is not None and not self.loop.finishing:
                                self.retry_at = self.clock() + minutes * 60
                            return RallyReceipt("round_no_charge", ap)
                    elif self.departed and previous < self.before:
                        return RallyReceipt("round_ap_resynced", ap)
            if read == 3:
                break
            delay = 3 if retained else 3 * (2 ** read)
            self.emit("tribute_check_ap", ap_before=self.before, ap=ap, delay=delay)
            previous, previous_at = ap, self.clock()
            for _ in range(delay * 2):
                self.io.pause(0.5)
                if self.tracked:
                    self._check_idle(clear=retained)
        raise CycleError("tribute_ap_uncertain", f"AP: {self.before} → {ap}")

    def _recall_allowed(self) -> bool:
        return (self.cfg.recall and not self.loop.unverified and not self.loop.finishing
                and not self.loop.stopping() and self.clock() >= max(self.recall_at, self.same_search_until))

    def inspect_search(self, frame: Frame) -> None:
        if not self._recall_allowed() or self.partial:
            return
        view = EventView(frame)
        if frame.match("target_title", (100, 80, 1820, 910), 0.86):
            self.partial = True
        elif not self.notice and view.ready() and view.missing_target(NO_TRIBUTE):
            self.notice = True

    def missed(self) -> None:
        """Higher-system requirements and silent timeouts never spend a teleport."""
        if not self._recall_allowed() or not self.notice or self.partial:
            return

        def empty(frame: Frame) -> Point | None:
            if frame.search_header() or frame.match("target_title", (100, 80, 1820, 910), 0.86):
                return None
            return EventView(frame).nebula()

        if not empty(self.io.frame()):
            return
        self.misses = self.previous_misses + 1
        self.emit("tribute_miss", misses=self.misses)
        if self.misses < 3:
            return
        self.misses = 0

        def recheck(frame: Frame) -> Point:
            point = empty(frame)
            if not point:
                raise UnstableControl("贡品船目标或星图已变化，取消本次召回。")
            return point

        if not self.loop.step("星云", recheck, timeout=2, before_click=self._recall_allowed):
            return
        remaining = recall_from_galaxy(self.loop, self.actions, self._recall_allowed)
        now = self.clock()
        if not remaining:
            self.recall_at = now + (RECALL_WINDOW if remaining == 0 else RECALL_RECHECK)
            close_station(self.loop)
            self.emit("levy_recall_wait" if remaining == 0 else "levy_recall_unreadable",
                      delay=math.ceil(self.recall_at - now))
            return
        self.recalls += 1
        self.same_search_until = now + RECALL_WINDOW
        if now - self.last_recall < RECALL_WINDOW:
            self.recall_at = self.last_recall + RECALL_WINDOW
        elif remaining == 1:
            self.recall_at = now + RECALL_WINDOW
        self.last_recall = now
        self.emit("levy_recall_sent", recalls=self.recalls)
        self.loop.wait("召回后返回星图", Frame.repair_view, 18)
