"""Screen evidence for the Traditional Chinese levy event, at 1920×1080."""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import re

import numpy as np

from .tribute_loop_vision import Box, Frame, Point, compact, offset
from .vision.template import TemplateMatch


SOLO_AP = 10
JOINT_AP = 30
MISSING = re.compile(
    r"(?:目前|當前|当前|本|所在|該|该)?(?:星系|星區|星区|區域|区域|附近|範圍|范围)?(?:內|内|中)?"
    r"(?:找不到|未找到|未尋獲|未搜到|未搜尋到|未搜索到|搜尋不到|搜索不到|無法找到|无法找到|沒有找到|没有找到|沒有|没有|暫無|暂无)"
    r"(?:可(?:供)?(?:攻擊|攻击|挑戰|挑战)的?|符合(?:條件|条件)的|更多的?)?"
    r"(?:目標|目标|(?:至高教)?[徵征][繳缴][艦舰]船?)[。!.]?"
)


@dataclass(frozen=True)
class FirstShip:
    center: Point
    selected: bool
    idle: bool
    deployed: bool


@dataclass(frozen=True)
class Joint:
    button: Point
    # None means an explicitly recognized 戰鬥中 badge, never an OCR failure.
    remaining: int | None


def seconds(text: str) -> int | None:
    match = re.fullmatch(r"(\d{1,2}):([0-5]\d)", compact(text))
    return int(match[1]) * 60 + int(match[2]) if match else None


class LevyView:
    """All coordinates returned by this class are bound to one captured frame."""

    def __init__(self, frame: Frame):
        self.f = frame

    def find(self, name: str, box: Box, score: float = 0.86) -> TemplateMatch | None:
        return self.f.match("levy/" + name, box, score)

    @cached_property
    def map(self) -> bool:
        return self.f.repair_view() is not None

    def gold(self) -> Point | None:
        hit = self.find("gold", (1814, 532, 1916, 739))
        return hit.center if hit and self.map else None

    def star(self) -> Point | None:
        flag = self.find("flag", (1825, 408, 1918, 690), 0.84)
        if not flag or not self.map:
            return None
        # Anchor the four-point spark to the *bottom* of the flag. The timer,
        # red badge, and other gold icons are not a signal.
        area = offset(flag.center, (-13, 15, 20, 46))
        if self.find("spark", area, 0.80) or self.find("bright", area, 0.80):
            return flag.center
        return None

    def mode(self) -> str | None:
        # The event cards are calibrated for the Traditional Chinese game.
        # Stop before changing fleets or using AP items on any other client.
        if not self.map or not self.find("fleet", (16, 404, 106, 465)):
            return None
        return self.formation()

    def formation(self) -> str | None:
        """Language-independent switch icons; the caller verifies the map."""
        if self.find("single", (52, 193, 107, 255), 0.88):
            return "single"
        if self.find("group", (6, 193, 61, 255), 0.88):
            return "group"
        return None

    def switch_single(self) -> Point | None:
        group = self.find("group", (6, 193, 61, 255), 0.88)
        if self.mode() == "group" and group:
            return group.center[0] + 44, group.center[1]
        return None

    def first(self) -> FirstShip | None:
        if self.mode() != "single":
            return None
        # Do not use the selected row alone: a busy ship or another flagship
        # can be selected, and the other two rows can have their own timers.
        body = self.find("first_body", (28, 240, 104, 313), 0.79)
        if not body:
            return None
        center = body.center[0] - 10, body.center[1]
        border = self.f.crop(offset(center, (-32, -30, 32, -23)))
        b, g, r = np.moveaxis(border, -1, 0)
        green = (g > 218) & (r < 187) & (b > 145) & (b < 215)
        selected = bool(np.max(green.mean(axis=1)) > 0.80)
        badge = offset(center, (-46, -29, -16, 2))
        deployed = bool(self.find("moving", badge) or self.find("joined", badge))
        idle = bool(not deployed and self.find("first", offset(center, (-47, -29, 45, 30)), 0.89)
                    and self.find("idle_badge", badge, 0.81))
        return FirstShip(center, selected, idle, deployed)

    def ready(self) -> bool:
        ship = self.first()
        return bool(ship and ship.selected and ship.idle)

    @cached_property
    def vessel_title(self) -> TemplateMatch | None:
        # Even an unreadable level or price is evidence that a card opened.
        return self.find("vessel", (105, 115, 1834, 865), 0.86)

    def attack(self) -> Point | None:
        if not self.ready():
            return None
        # The card follows a moving ship. Match all its fields relative to
        # one title, not against arbitrary red buttons elsewhere in the map.
        title = self.vessel_title
        if not title:
            return None
        xy = title.center
        attack = self.find("attack", offset(xy, (-49, 193, 53, 273)), 0.83)
        if not attack or not self.f._colored_button(attack.center, gold=False):
            return None
        if compact(self.f.line(offset(xy, (-74, 19, 0, 48)))) not in {"等級30", "等级30"}:
            return None
        if compact(self.f.line(offset(attack.center, (-3, -2, 31, 26)))) != str(SOLO_AP):
            return None
        return attack.center

    def war_back(self) -> Point | None:
        if not self.find("war", (880, 0, 1040, 66)):
            return None
        back = self.f.match("mail_back_button", (525, 0, 700, 80), 0.87, shared=True)
        return back.center if back else None

    def joints(self) -> list[Joint]:
        if not self.war_back():
            return []
        found = []
        # Entries start at y=154 with a 226 px pitch. Only fully visible
        # cards are actionable; never mistake a neighbour's "Join" for ours.
        for top in (154, 380, 606):
            title = self.find("joint", (1155, top + 108, 1322, top + 165), 0.84)
            if not title:
                continue
            x, y = title.center
            if not self.find("joint_icon", (x-65, y-128, x+72, y-30), 0.84):
                continue
            button = self.find("join", (x-78, y+19, x+43, y+74), 0.87)
            if not button or not self._join_gold(button.center):
                continue
            slots = re.fullmatch(r"(\d{1,2})/(\d{1,2})", compact(self.f.line((1074, y-38, 1126, y-9))))
            if not slots or not 0 < int(slots[1]) < int(slots[2]):
                continue
            if self.find("preparing", (600, y-136, 697, y-88), 0.87):
                left = seconds(self.f.line((685, y-129, 766, y-96)))
                if left is not None and left > 3:
                    found.append(Joint(button.center, left))
            elif self.find("fighting", (585, y-136, 697, y-88), 0.88):
                # The red sword and 戰鬥中 replace both 集結中 and its timer.
                found.append(Joint(button.center, None))
        return found

    def _join_gold(self, point: Point) -> bool:
        # The list's Join control is narrower than the final rally button.
        for x in (-51, 43):
            b, g, r = np.median(self.f.crop(offset(point, (x, -5, x+9, 5))), axis=(0, 1))
            if not (r > 215 and r > g > 172 and g - b > 48):
                return False
        return True

    def dispatch_ship(self, *, recall: bool = False) -> Point | None:
        dy = -67 if recall else 0
        ship = self.find("dispatch", (676, 924+dy, 829, 1056+dy), 0.84)
        return ship.center if ship else None

    def selected_dispatch(self, *, recall: bool = False) -> bool | None:
        """False means a visible unselected ship; ambiguous borders are not clickable."""
        if not self.dispatch_ship(recall=recall):
            return None

        # Both edges must glow on slot 1 only, never on a neighbouring slot.
        def edges(dx: int) -> int:
            count = 0
            for box in ((706, 935, 798, 944), (706, 1033, 798, 1043)):
                patch = self.f.crop(offset((dx, -67 if recall else 0), box))
                b, g, r = np.moveaxis(patch, -1, 0)
                if np.max(((r > 241) & (g > 229) & (b > 160)).mean(axis=1)) >= 0.78:
                    count += 1
            return count

        first = edges(0)
        if not first:
            return False
        if first != 2 or any(edges(dx) for dx in (138, 276)):
            return None
        return True

    def join_setup(self) -> bool:
        return bool(self.find("ap_icon", (1730, 5, 1904, 69), 0.82)
                    and self.find("rating", (533, 674, 1140, 770))
                    and self.find("sail", (652, 754, 1215, 809))
                    and self.dispatch_ship())

    def join_panel(self) -> bool:
        """Exit evidence only. Never use it to select a ship or submit a rally."""
        if self.f.map_search() or self.f.match("setup_title", (508, 140, 1021, 293), 0.87):
            return False  # The map and the tall lead-rally settings are not this panel.
        if self.join_setup():
            return True
        # An expired sailing panel may no longer pass the dispatch checks.
        # Bind the short panel's labels to the gold button, not to the screen:
        # the panel can sit above any of the three slots.
        button = self.find("join_confirm", (670, 794, 1110, 930), 0.82)
        if not button or not self.f._colored_button(button.center, gold=True):
            return False
        p = button.center
        rating = self.find("rating", offset(p, (-193, -168, -69, -106)), 0.80) is not None
        sail = self.find("sail", offset(p, (-80, -110, 70, -48)), 0.80) is not None
        if not sail and not rating:
            sail = compact(self.f.line(offset(p, (-63, -98, 53, -65)))).rstrip(":") == "航行時間"
        if sail and rating:
            return True
        return (sail or rating) and self.dispatch_ship() is not None

    def sail_seconds(self) -> int | None:
        return seconds(self.f.line((688, 796, 820, 831))) if self.join_setup() else None

    def join_confirm(self) -> Point | None:
        if not self.join_setup() or not self.selected_dispatch():
            return None
        button = self.find("join_confirm", (688, 821, 821, 908), 0.89)
        if not button or not self.f._colored_button(button.center, gold=True):
            return None
        if compact(self.f.line(offset(button.center, (-1, -1, 31, 25)))) != str(JOINT_AP):
            return None
        return button.center

    def missing_target(self, pattern: re.Pattern[str] = MISSING) -> bool:
        """A toast after tapping the event icon, not a timeout or any random chat line."""
        if not self.map:
            return False
        # Centered toast, outside the chat and the alliance announcement strip.
        banner = self.f.crop((565, 309, 1355, 365))
        edges = np.hstack((banner[:, :54], banner[:, -54:]))
        if np.mean(edges.max(axis=2) < 92) >= 0.81:
            if pattern.fullmatch(compact(self.f.line((580, 313, 1340, 359)))):
                return True
        # New messages can push the previous toast up. Accept a displaced
        # line only if the complete phrase is centred on a dark strip.
        for _, hit in self.f._read_labels((565, 185, 1355, 415), lambda t: bool(pattern.fullmatch(t))):
            if abs(hit.center[0] - 960) > 42 or not 13 <= hit.height <= 49:
                continue
            area = self.f.crop((hit.x - 22, hit.y, hit.x + hit.width + 22, hit.y + hit.height))
            sides = np.hstack((area[:, :17], area[:, -17:]))
            if np.mean(sides.max(axis=2) < 92) >= 0.81:
                return True
        return False

    def nebula(self) -> Point | None:
        hit = self.find("nebula", (1815, 748, 1916, 874))
        return hit.center if hit and self.ready() else None

    def station(self) -> Point | None:
        # The green home port is a different destination and must never match.
        hit = self.find("base", (1820, 812, 1912, 956))
        if (hit and self.find("galaxy_back", (0, 0, 121, 82), 0.82)
                and self.find("base_label", offset(hit.center, (-31, 20, 29, 55)), 0.79)):
            return hit.center
        return None

    def surface(self) -> Point | None:
        # The station locator is above the planet, not the planet itself.
        # After an upward pan the marker is above the original search band.
        arrow = self.find("arrow", (844, 112, 1076, 910), 0.84)
        if self.map and arrow and abs(arrow.center[0]-960) < 54:
            return arrow.center[0], arrow.center[1]+146
        return None

    def planet(self) -> Point | None:
        heading = self.find("choose", (250, 90, 1630, 880), 0.82)
        if heading:
            # The icon (not a row number) distinguishes planets from player ships.
            icon = self.find("planet", offset((heading.x, heading.y), (2, 33, 78, 251)), 0.84)
            if icon:
                return icon.center[0] + 38, icon.center[1]
        return None

    def recall_menu(self) -> Point | None:
        hit = self.find("recall", (440, 280, 1540, 1025))
        if (hit and self.find("port", offset(hit.center, (-132, -34, -58, 42)), 0.82)
                and self.find("recall_label", offset(hit.center, (-34, 31, 36, 74)), 0.79)):
            return hit.center
        return None

    def recall_menu_empty(self) -> bool:
        # The small badge can rule out opening a disabled menu. It is never
        # sufficient to authorize a recall; check the larger counter below.
        icon = self.recall_menu()
        return bool(icon and compact(self.f.line(offset(icon, (-20, 18, 20, 36)))) == "0/2")

    def recall_setup(self) -> bool:
        return bool(self.find("recall_heading", (550, 637, 1200, 728), 0.83)
                    and self.find("recall_number", (660, 708, 1240, 765), 0.84)
                    and self.dispatch_ship(recall=True))

    def recall_remaining(self) -> int | None:
        if not self.recall_setup():
            return None
        remaining = compact(self.f.line((777, 720, 829, 754)))
        return int(remaining[0]) if re.fullmatch(r"[012]/2", remaining) else None

    def recall_confirm(self, expected: int | None = None) -> Point | None:
        remaining = self.recall_remaining()
        if not remaining or (expected is not None and remaining != expected):
            return None
        if not self.selected_dispatch(recall=True):
            return None
        # Only the single-ship gold button above the first slot. Never use the
        # white "Teleport all" button underneath or a currency offer.
        button = self.find("recall_confirm", (683, 750, 830, 835), 0.88)
        if button and self.f._colored_button(button.center, gold=True):
            return button.center
        return None
