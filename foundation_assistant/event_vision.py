"""Recognition for Disruption rally leadership and the first fleet, 1080p."""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import re

import cv2
import numpy as np

from .levy_vision import LevyView, JOINT_AP
from .tribute_loop_vision import Point, compact, offset


@dataclass(frozen=True)
class DiscoveryRow:
    origin: Point
    cards: tuple[int, ...]  # left edge of each fully visible card, in client pixels
    at_end: bool
    signature: bytes  # local comparison only; never log account names

    def swipe(self) -> tuple[Point, Point]:
        x, y = self.origin
        return (x + 489, y + 55), (x + 26, y + 55)


class EventView(LevyView):
    def activities(self) -> Point | None:
        if not self.ready():
            return None
        area = (1790, 70, 1920, 543)
        icon = self.find("events", area, 0.81)
        if icon:
            return icon.center
        # The event artwork rotates (e.g. crown → red skull). Only accept
        # one exact caption in the right-hand icon column, never a banner.
        label = self.f._label(area, "活動", "活动")
        if (not label or not 26 <= label.width <= 50 or not 14 <= label.height <= 32
                or abs(label.center[0] - 1879) > 12):
            return None
        return label.center[0], label.center[1] - 17

    def events_back(self) -> Point | None:
        back = self.find("galaxy_back", (0, 0, 710, 95), 0.82)
        if back and not self.map and (self.row_origin or self.flow_tab()
                                      or self.f._label((540, 0, 1380, 108), "活動", "活动")):
            return back.center
        return None

    def flow_tab(self) -> Point | None:
        box = (0, 0, 1920, 268)
        tab = self.find("flow_tab", box, 0.83)
        # Inactive tabs have the opposite foreground/background colours.
        if not tab:
            tab = self.f._label(box, "斷流行動", "断流行动")
        return tab.center if tab and not self.map else None

    @cached_property
    def row_origin(self) -> Point | None:
        header = self.find("found_fleets", (20, 64, 1900, 932), 0.81)
        if not header:
            return None
        coin = self.find("found_anchor", offset((header.x, header.y), (-156, -35, -15, 55)), 0.81)
        if not coin:
            return None
        x, y = coin.x - 2, coin.y + 70
        if 0 <= x <= 1400 and 60 <= y <= 930 and not self.map:
            return x, y
        return None

    def discoveries(self) -> DiscoveryRow | None:
        if not self.row_origin:
            return None
        x, y = self.row_origin
        # The 149px tiles have a pitch of 162px. Exclude clipped tiles on
        # both sides; the list may be between snap points during a drag.
        cards = set()
        for dx in range(0, 416, 64):
            hit = self.find("found_ship", (x+dx, y-4, min(x+dx+153, x+520), y+86), 0.86)
            if hit and x-2 <= hit.x-14 <= x+373 and abs(hit.y-y-3) <= 4:
                cards.add(hit.x-14)
        xs = tuple(sorted(cards))
        if not xs or any(abs(b-a-162) > 3 for a, b in zip(xs, xs[1:])):
            return None
        # A short list may fit without scrolling. In either case a second
        # swipe must leave the last visible cards unchanged.
        aligned = abs(xs[-1]+149-(x+520)) <= 3
        # A full three-card list can also have a short, empty trailing
        # margin. Never confuse a clipped fourth tile with that margin.
        tail = self.f.crop((xs[-1]+162, y+5, x+520, y+87))
        fits = (abs(xs[0]-x) <= 2 and tail.size > 0
                and np.max(tail.std(axis=(0, 1))) < 12)
        strip = self.f.crop((x, y+125, x+520, y+148))
        signature = (cv2.resize(strip, (104, 8))[:, :, 0] > 140).tobytes()
        return DiscoveryRow((x, y), xs, aligned or fits, signature)

    def lowest(self, expected: DiscoveryRow) -> tuple[int, Point] | None:
        row = self.discoveries()
        if row != expected or not row.at_end:
            return None
        y = row.origin[1]
        choices = []
        for x in row.cards:
            text = compact(self.f.line((x+80, y+69, x+148, y+93)))
            m = re.fullmatch(r"lv\.?([1-9]\d{0,2})", text)
            if not m:
                return None
            choices.append((int(m[1]), -x))
        level, neg_x = min(choices)
        return level, (45-neg_x, y+44)

    def lead_target(self, level: int) -> Point | None:
        title = self.find("lead_title", (80, 32, 1850, 839), 0.87)
        if not title:
            return None
        origin = (title.x, title.y)
        if compact(self.f.line(offset(origin, (-4, 34, 76, 62)))) not in {f"等級{level}", f"等级{level}"}:
            return None
        button = self.f.match("target_rally", offset(origin, (-14, 162, 158, 405)), 0.89)
        if button and self.f._colored_button(button.center, gold=False):
            price = compact(self.f.line(offset(button.center, (1, -1, 32, 27))))
            if price == str(JOINT_AP):
                return button.center
        return None

    def lead_setup(self) -> bool:
        # The panel can start over slot 2 or 3. Allow selecting slot 1
        # there, but the final button must always be over slot 1.
        title = self.f.match("setup_title", (508, 140, 1021, 293), 0.87)
        return bool(title and self.dispatch_ship() and self.f.match(
            "setup_rally", offset((title.x, title.y), (131, 598, 279, 693)), 0.89))

    def wrong_system(self) -> bool:
        return bool(self.find("wrong_system", (392, 152, 1528, 505), 0.78))

    def lead_confirm(self) -> Point | None:
        if not self.lead_setup() or self.wrong_system() or not self.selected_dispatch():
            return None
        button = self.f.match("setup_rally", (682, 812, 830, 907), 0.89)
        if button and self.f._colored_button(button.center, gold=True):
            if compact(self.f.line(offset(button.center, (-1, 0, 31, 27)))) == str(JOINT_AP):
                return button.center
        return None

    def open_lead_ap(self) -> int | None:
        """Read the HUD only on the still-open, first-slot 30 AP setup."""
        return self._dispatch_ap() if self.lead_confirm() else None

    def open_join_ap(self) -> int | None:
        """A pending Join needs the full first-slot confirmation, not the Esc-only detector."""
        if self.f.map_search() or self.f.match("setup_title", (508, 140, 1021, 293), 0.87):
            return None
        return self._dispatch_ap() if self.join_confirm() else None

    def _dispatch_ap(self) -> int | None:
        # The HUD centres the amount and icon together. With two digits the
        # 21 px icon starts at x=1840, just outside the old right boundary.
        if not self.find("ap_icon", (1800, 5, 1872, 68), 0.82):
            return None
        amount = compact(self.f.line((1848, 19, 1906, 50)))
        return int(amount) if re.fullmatch(r"[0-9]{1,4}", amount) else None

    def orbit_target(self, level: int) -> Point | None:
        badge = self.find("lead_badge", (520, 186, 1400, 808), 0.85)
        if not badge:
            return None
        if compact(self.f.line(offset((badge.x, badge.y), (0, 81, 63, 115)))) == str(level):
            return badge.center[0], badge.center[1]+35
        return None

    def empty_space(self, level: int, *, tribute: bool = False, anchor_hint: Point | None = None) -> Point | None:
        if not self.ready():
            return None
        anchor = None if tribute else self.orbit_target(level)
        if not anchor:
            button = (self.f.target_rally(level) if tribute else self.lead_target(level)) or anchor_hint
            if not button:
                return None
            anchor = button[0], button[1]-355
        for dx, dy in ((320, 175), (-320, 175), (340, 50), (-340, 50), (260, -100)):
            x, y = anchor[0]+dx, anchor[1]+dy
            if 235 <= x <= 1640 and 193 <= y <= 883:
                patch = self.f.crop((x-28, y-28, x+28, y+28))
                if np.max(patch.std(axis=(0, 1))) < 10 and patch.max() < 221:
                    return x, y
        return None

    @cached_property
    def home_surface(self) -> Point | None:
        """Locate the home planet even if the entire action row is offscreen."""
        mask = cv2.inRange(self.f.bgr, (70, 155, 224), (137, 202, 255))
        for contour in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, w, h = cv2.boundingRect(contour)
            if not (335 <= w <= 341 and 41 <= h <= 45 and 30 <= x <= 1540 and 130 <= y <= 1010):
                continue
            # Amber occupation bar below a navy title on a pale panel.
            title = self.f.crop((x + 155, y - 84, x + 275, y - 30))
            gap = self.f.crop((x + 10, y - 11, x + 320, y - 3))
            if (np.mean(cv2.inRange(title, (48, 32, 11), (78, 62, 40)) > 0) < 0.8
                    or np.mean(gap.min(axis=2) > 192) < 0.9):
                continue
            house = self.f.crop((x + 154, y - 124, x + 184, y - 95))
            if (np.mean(cv2.inRange(house, (0, 145, 65), (50, 244, 165)) > 0) < 0.64
                    or np.mean(cv2.inRange(house, (0, 29, 0), (58, 96, 67)) > 0) < 0.10):
                continue
            if compact(self.f.line((x + 16, y + 7, x + 81, y + 36))) not in {"佔領值", "占領值", "占领值"}:
                continue
            if not re.fullmatch(r"[0-9]{1,4}", compact(self.f.line((x + 250, y + 7, x + 288, y + 35)))):
                continue
            # This estimated centre is for panning only, never a click point.
            return x + 169, y + 156
        return None

    def home_pan(self) -> tuple[Point, Point] | None:
        planet = self.home_surface
        if not planet or planet[1] <= 510:
            return None
        distance = min(570, planet[1] - 420)
        for x, y in ((315, 788), (1590, 783), (450, 771), (1500, 741)):
            if abs(planet[0] - x) < 310:
                continue
            patch = self.f.crop((x - 24, y - 24, x + 24, y + 24))
            if np.max(patch.std(axis=(0, 1))) < 6 and patch.max() < 215:
                return (x, y), (x, y - distance)
        return None

    def jump(self) -> Point | None:
        button = self.find("jump", (116, 97, 1804, 966), 0.9)
        if not button or not self.ready():
            return None
        notice = self.find("jump_empty", offset(button.center, (-100, -93, 100, -21)), 0.82)
        sides = self.f.crop(offset(button.center, (-54, -15, -39, 16)))
        if notice and np.mean(sides.min(axis=2) > 195) > 0.85:
            return button.center
        return None

    def fleet_prompt(self) -> Point | None:
        if not self.find("deploy_prompt", (91, 390, 240, 487), 0.84):
            return None
        label = self.find("fleet", (16, 404, 106, 465))
        ship = self.first()
        return label.center if label and ship and ship.selected else None

    def deck_back(self) -> Point | None:
        heading = self.find("deck_title", (837, 0, 1085, 104))
        back = self.find("galaxy_back", (519, 0, 735, 98), 0.82)
        return back.center if heading and back else None

    def fill_fleet(self) -> Point | None:
        if not self.deck_back():
            return None
        first = self.find("deck_first", (690, 64, 822, 138), 0.9)
        if not first or np.median(self.f.crop(offset(first.center, (-30, -10, -12, 10)))) < 205:
            return None
        empty = self.find("deck_empty", (786, 780, 1143, 939), 0.88)
        fill = self.find("deck_fill", (959, 942, 1204, 1053), 0.9)
        if empty and fill and np.median(self.f.crop(offset(fill.center, (-83, -8, -61, 8)))) > 207:
            return fill.center
        return None
