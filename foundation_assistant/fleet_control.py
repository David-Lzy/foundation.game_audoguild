"""Fleet controls shared by Tribute and Levy. Never infer a selection from a missing outline."""
from __future__ import annotations

from typing import Callable

from .event_actions import EventActions
from .event_vision import EventView
from .levy_vision import LevyView
from .tribute_loop import InputNotSent, ObservationTimeout, Stop, TributeLoop
from .tribute_loop_vision import Frame, Point


RECALL_WINDOW = 20 * 60
RECALL_RECHECK = 60


def charge_matches(before: int, after: int, cost: int, recovered: int) -> bool:
    """Allow passive regeneration but require an actual debit."""
    return max(1, cost - recovered) <= before - after <= cost


def leave_joint_setup(loop: TributeLoop, emit: Callable, *, allowed: Callable[[], bool] = lambda: True) -> None:
    """Return from an unsubmitted join, including clients that go back to the war list."""
    def destination(frame: Frame) -> str | None:
        if frame.repair_view() is not None:
            return "map"
        return "list" if LevyView(frame).war_back() else None

    if loop.unverified:
        raise Stop("出击尚未核实，不能退出联合集结页。")
    for sample in range(2):
        frame = loop.io.frame()
        page = destination(frame)
        if page:
            break  # It may have closed by itself during the second read.
        if not LevyView(frame).join_panel():
            raise ObservationTimeout("未确认联合集结航行页，不发送 Esc。")
        if not sample:
            loop.io.pause(0.2)
    else:
        if not allowed():
            raise ObservationTimeout("已请求收尾，取消恢复操作。")
        loop.io.escape()
        emit("levy_join_escape")
        page = loop.wait("Esc 后回到星图或战争列表", destination, 5)
    if page == "list":
        loop.step("退出联合集结列表", lambda f: LevyView(f).war_back(), stabilize=True,
                  timeout=3, before_click=allowed)
        loop.wait("退出联合集结后返回星图", Frame.repair_view, 6)


def select_dispatch(loop: TributeLoop, selection: Callable[[EventView], bool | None],
                    allowed: Callable[[], bool], *, recall: bool = False) -> bool:
    selected = None

    def locate(f: Frame) -> Point | None:
        nonlocal selected
        v = EventView(f)
        previous, selected = selected, selection(v)
        # The game can auto-select while the panel slides in. Restart the
        # position check on a change; a stable gold frame needs no click.
        if selected is None or selected != previous:
            return None
        return v.dispatch_ship(recall=recall)

    clicked = loop.step("选择第一艘旗舰", locate, timeout=4, stabilize=True,
                        sample_interval=0.15, before_click=lambda: selected is False and allowed())
    if not clicked:
        return selected is True and allowed()
    loop.wait("选船页首舰金框", lambda f: selection(EventView(f)) or None, 5)
    return allowed()


def close_station(loop: TributeLoop) -> None:
    view = LevyView(loop.io.frame())
    if view.recall_setup():
        loop.step("收起召回选船页", lambda f: (460, 470) if LevyView(f).recall_setup() else None)
        loop.wait("召回选船页已收起", lambda f: True if (
            (v := LevyView(f)).recall_menu() or (not v.recall_setup() and v.map)) else None)
    if LevyView(loop.io.frame()).recall_menu():
        loop.step("收起驻地菜单", lambda f: (390, 200) if LevyView(f).recall_menu() else None)
    loop.wait("未提交召回，返回星图", lambda f: True if (
        (v := LevyView(f)).map and not v.recall_menu() and not v.recall_setup()) else None)


def recall_from_galaxy(loop: TributeLoop, actions: EventActions, allowed: Callable[[], bool]) -> int | None:
    """After opening the galaxy: return pre-click quota on send, 0 if empty, None if unverified."""
    loop.step("星图蓝色驻地（不是母港）", lambda f: LevyView(f).station(), stabilize=True)
    # A pan invalidates every point, including the blue locator. Reacquire
    # the menu or the planet, never derive a recall click from drag distance.
    for attempt in range(2):
        if not loop.step("驻地蓝色定位标记下的星球", lambda f: LevyView(f).surface(), timeout=16,
                         stabilize=True, before_click=allowed):
            return None
        page = loop.wait("选择目标中的星球或驻地菜单", lambda f:
                         "planet" if (v := EventView(f)).planet() else
                         "home" if v.recall_menu() or v.home_surface else None)
        if page == "planet":
            loop.step("星球行（不选玩家）", lambda f: LevyView(f).planet())
        home = loop.wait("驻地信息卡或召回菜单", lambda f:
                         v if (v := EventView(f)).recall_menu() or v.home_surface else None)
        if attempt or not actions.pan_home(home):
            break
        # Some clients collapse the menu when the map is dragged.
        after = EventView(loop.io.frame())
        if after.recall_menu() or not after.surface():
            break
    menu = loop.wait("驻地召回菜单", lambda f: v if (v := LevyView(f)).recall_menu() else None)
    if menu.recall_menu_empty() or not allowed():
        return 0
    try:
        loop.step("驻地召回选船页", lambda f: LevyView(f).recall_menu(), stabilize=True)
        remaining = loop.wait("传送舰队选择和剩余次数", lambda f: LevyView(f).recall_remaining(), 6)
    except (ObservationTimeout, InputNotSent):
        remaining = None
    if not remaining or not allowed():
        return 0 if remaining == 0 else None

    def selection(v: EventView) -> bool | None:
        return v.selected_dispatch(recall=True) if v.recall_setup() else None

    try:
        sent = select_dispatch(loop, selection, allowed, recall=True) and loop.step(
            "有剩余次数的单舰召回", lambda f: LevyView(f).recall_confirm(remaining),
            timeout=4, stabilize=True, before_click=allowed)
    except (ObservationTimeout, InputNotSent):
        # No submission. A changed count or unverified button must not
        # lead to a charge.
        sent = False
    if not sent:
        return 0 if LevyView(loop.io.frame()).recall_remaining() == 0 else None
    return remaining
