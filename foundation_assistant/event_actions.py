"""Verified navigation shared by the event runner and the Tribute worker."""
from __future__ import annotations

from typing import Callable

from .event_vision import EventView
from .tribute_loop import ObservationTimeout, RetryBeforeInput, TributeLoop
from .tribute_loop_vision import Frame, Point


class EventActions:
    def __init__(self, loop: TributeLoop, emit: Callable, stopping: Callable[[], bool]):
        self.loop, self.emit, self.stopping = loop, emit, stopping
        self.next_fill = self.next_jump = 0.0

    def pan_home(self, view: EventView) -> bool:
        """Only drag blank space beside a twice-verified low home planet."""
        gesture = view.home_pan()
        if not gesture or self.stopping():
            return False
        self.loop.io.pause(0.2)
        latest = EventView(self.loop.io.frame()).home_pan()
        if not latest or latest[0] != gesture[0] or abs(latest[1][1] - gesture[1][1]) > 6 or self.stopping():
            return False
        try:
            self.loop.io.drag(*latest)
        except RetryBeforeInput:
            return False
        self.emit("levy_home_pan")
        self.loop.io.pause(0.85)
        return True

    def deploy(self) -> bool:
        """Only use the prompted free, one-click action on the first fleet."""
        if self.stopping() or self.loop.clock() < self.next_fill:
            return False
        view = EventView(self.loop.io.frame())
        if not view.fleet_prompt() or not view.ready():
            return False

        def entrance(f: Frame) -> Point | None:
            v = EventView(f)
            return v.fleet_prompt() if v.ready() else None

        if not self.loop.step("上阵战舰提示旁的舰队", entrance, timeout=3, stabilize=True,
                              before_click=lambda: not self.stopping()):
            return False
        self.loop.wait("舰队页面和返回箭头", lambda f: EventView(f).deck_back(), 7)
        sent = False
        self.next_fill = self.loop.clock() + 60
        try:
            sent = self.loop.step("第 1 舰队的空位和一键上阵", lambda f: EventView(f).fill_fleet(),
                                  before_click=lambda: not self.stopping(), timeout=3, stabilize=True)
        except ObservationTimeout:
            pass  # no verified free slot; leave only the identified fleet screen
        if sent:
            self.loop.io.pause(0.7)
        self.loop.step("舰队返回", lambda f: EventView(f).deck_back(), timeout=6, stabilize=True)
        self.loop.wait("舰队返回星图", Frame.repair_view, 10)
        self.loop.io.pause(0.45)
        after = EventView(self.loop.io.frame())
        confirmed = bool(sent and after.ready() and not after.fleet_prompt())
        self.emit("fleet_filled" if confirmed else "fleet_unconfirmed")
        return True

    def discover(self) -> int | None:
        """Drag the cards left to scroll right. Never pick an arbitrary visible tile."""
        loop = self.loop
        if not loop.step("右侧活动", lambda f: EventView(f).activities(),
                         timeout=4, stabilize=True, before_click=lambda: not self.stopping()):
            return None
        page = loop.wait("断流行动标签或已发现舰队", lambda f:
                         "list" if (v := EventView(f)).row_origin else v.flow_tab(), 8)
        if page != "list" and not self.stopping():
            loop.step("断流行动", lambda f: EventView(f).flow_tab(), timeout=4, stabilize=True)
        row = loop.wait("已发现联合征缴舰队", lambda f: EventView(f).discoveries(), 7)
        still = 0
        for _ in range(48):
            if self.stopping():
                return None
            before = loop.wait("滑动前复核舰队列表", lambda f: EventView(f).discoveries(), 3)
            if before != row:
                row = before
                loop.io.pause(0.25)
                continue
            try:
                loop.io.drag(*row.swipe())
            except RetryBeforeInput:
                loop.io.pause(0.55)
                continue
            loop.io.pause(0.8)
            after = loop.wait("滑动后复核舰队列表", lambda f: EventView(f).discoveries(), 4)
            if after == row and row.at_end:
                break
            still = still + 1 if after == row else 0
            if still >= 3:
                return None
            row = after
        else:
            return None
        choice = loop.wait("最右端完整卡片的最低等级", lambda f: EventView(f).lowest(row), 4)
        level, point = choice
        if not loop.step("同一张最低等级舰队卡", lambda f: point if EventView(f).lowest(row) == choice else None,
                         stabilize=True, timeout=3, before_click=lambda: not self.stopping()):
            return None
        self.emit("lead_target", level=level)
        return level

    def jump(self, level: int, target: Point, *, tribute: bool = False, timeout: int = 480) -> bool:
        """Called only on the explicit same-system error, never just for a slow departure."""
        loop = self.loop
        if self.stopping() or loop.clock() < self.next_jump:
            return False
        self.emit("jump_required")
        setup = lambda f: EventView(f).lead_setup() if not tribute else f.setup_rally() is not None
        if setup(loop.io.frame()):
            loop.step("退出已识别的集结设置", lambda f: (460, 470) if setup(f) else None,
                      timeout=4, stabilize=True)
        loop.wait("跃迁前确认独立首舰和星图", lambda f: EventView(f).ready() or None, 7)
        if self.stopping() or loop.clock() < self.next_jump:
            return False

        def nearby(f: Frame) -> Point | None:
            return EventView(f).empty_space(level, tribute=tribute, anchor_hint=target)

        if not loop.step("目标旁空白太空", nearby, timeout=4, stabilize=True, sample_interval=0.06,
                         before_click=lambda: not self.stopping()):
            return False
        if not loop.step("星系中没有舰队和白色跃迁", lambda f: EventView(f).jump(), timeout=5,
                         stabilize=True, before_click=lambda: not self.stopping()):
            return False
        self.next_jump = loop.clock() + 60
        previous = loop.unverified
        loop.unverified = True
        self.emit("jump_sent")
        moving = False
        idle_at = None

        def arrived(f: Frame) -> bool | None:
            nonlocal moving, idle_at
            if self.stopping():
                return False
            ship = EventView(f).first()
            if not moving and ship and ship.selected and ship.deployed:
                moving = True
                self.emit("jump_departed")
            if not (moving and ship and ship.selected and ship.idle):
                idle_at = None
            elif idle_at is None:
                idle_at = loop.clock()
            elif loop.clock() - idle_at >= 1:
                return True
            return None

        if not loop.wait("首舰跃迁出发并抵达", arrived, timeout, interval=0.5):
            return False
        loop.unverified = previous
        self.emit("jump_arrived")
        return True
