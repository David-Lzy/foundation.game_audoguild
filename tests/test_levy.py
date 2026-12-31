"""Offline desktop replay. No account screenshots, real windows or mouse input."""
from __future__ import annotations

import argparse
from collections import deque
import json
from types import SimpleNamespace

import cv2
import numpy as np
from PIL import Image
import pytest

from foundation_assistant import tribute_cycle
from foundation_assistant.event_vision import EventView
from foundation_assistant.games import get_profile
from foundation_assistant.levy_cycle import RECALL_WINDOW, LevyRunner
from foundation_assistant.levy_vision import Joint, LevyView, seconds
from foundation_assistant.tribute_cycle import CycleError, CycleOptions, LevyOptions
from foundation_assistant.tribute_loop import GameDisconnected, ObservationTimeout, RetryBeforeInput, TributeLoop
from foundation_assistant.tribute_loop_vision import Frame


class Scene(Frame):
    """Recompose small recognition anchors and stub only the OCR text."""
    def __init__(self):
        super().__init__(Image.new("RGB", (1920, 1080)), get_profile().templates_dir)
        self.lines = {}

    def add(self, name, x, y, directory="tribute_loop/levy"):
        with Image.open(self.templates / directory / (name + ".png")) as template:
            pixels = cv2.cvtColor(np.asarray(template.convert("RGB")), cv2.COLOR_RGB2BGR)
        height, width = pixels.shape[:2]
        self.bgr[y:y+height, x:x+width] = pixels
        return self

    def line(self, box):
        return self.lines.get(box, "")

    def star_map(self, *, group=False, selected=True, star=False, busy=False):
        self.add("map_search", 1863, 720, "tribute_loop")
        self.add("map_avatar", 17, 25, "tribute_loop")
        self.add("fleet", 33, 419).add("gold", 1854, 649).add("nebula", 1860, 798)
        if group:
            self.add("group", 15, 217)
        else:
            self.add("single", 60, 217)
        self.add("first", 16, 251).add("flag", 1857, 575)
        if selected:
            self.bgr[246:249, 20:90] = (168, 254, 127)
        if busy:
            self.add("moving", 16, 251)
        if star:
            self.add("spark", 1868, 610)
        return self

    def target(self, level="等級30", cost="10"):
        self.add("vessel", 1049, 467)
        self.bgr[684:739, 962:1284] = (55, 64, 162)
        self.add("attack", 1094, 688)
        self.lines[(1046, 500, 1120, 529)] = level
        self.lines[(1121, 711, 1155, 739)] = cost
        return self

    def war(self, slots="1/16", timer="04:14", join_offset=0, *, fighting=False):
        self.add("war", 919, 9).add("mail_back_button", 555, 15, "")
        self.add("joint", 1174, 276).add("joint_icon", 1190, 179)
        if fighting:
            self.add("fighting", 596, 162)
        else:
            self.add("preparing", 620, 162)
            self.lines[(685, 159, 766, 192)] = timer
        self.bgr[310+join_offset:354+join_offset, 1153:1287] = (116, 223, 255)
        self.add("join", 1192, 318 + join_offset)
        self.lines[(1074, 250, 1126, 279)] = slots
        return self

    def dispatch(self, *, recall=False, timer="02:30", selected=True, count="1/2"):
        dy = -67 if recall else 0
        self.add("dispatch", 693, 946 + dy)
        if selected:
            self.bgr[938+dy:941+dy, 706:798] = (192, 251, 255)
            self.bgr[1037+dy:1040+dy, 706:798] = (192, 251, 255)
        if recall:
            self.add("recall_heading", 594, 667).add("recall_number", 685, 723)
            self.bgr[762:818, 583:921] = (116, 223, 255)
            self.add("recall_confirm", 722, 774)
            self.lines[(777, 720, 829, 754)] = count
        else:
            self.add("ap_icon", 1840, 22).add("rating", 579, 711).add("sail", 695, 769)
            self.bgr[831:889, 585:922] = (116, 223, 255)
            self.add("join_confirm", 724, 837)
            self.lines[(688, 796, 820, 831)] = timer
            self.lines[(754, 860, 786, 886)] = "30"
        return self

    def missing(self, message="目前星系找不到目標"):
        self.lines[(580, 313, 1340, 359)] = message
        return self


def test_map_and_star_require_both_the_right_surface_and_signal():
    f = Scene().star_map()
    view = LevyView(f)
    assert view.gold() == (1879, 673) and view.nebula() == (1878, 812)
    assert view.ready() and not view.star()
    f.add("spark", 1868, 532)  # unrelated sparkle above the flag
    assert not view.star()
    f.add("spark", 1868, 610)
    assert view.star() == (1876, 591)
    f.bgr[414:450, 20:90] = 0  # no Traditional Chinese fleet label
    assert not LevyView(f).ready()
    f.bgr[720:764, 1850:1915] = 0
    assert not LevyView(f).star()
    assert LevyView(Scene().star_map(group=True)).switch_single() == (79, 229)


def test_exact_target_level_cost_and_first_ship():
    f = Scene().star_map().target()
    assert LevyView(f).attack() == (1124, 713)
    assert not LevyView(f.target(level="等級130")).attack()
    assert not LevyView(f.target(cost="30")).attack()
    assert not LevyView(Scene().star_map(group=True).target()).attack()
    assert not LevyView(Scene().star_map(selected=False).target()).attack()
    busy = LevyView(Scene().star_map(busy=True).target())
    assert busy.first().deployed and not busy.attack()
    f.target()
    f.bgr[467:496, 1049:1194] = 0
    assert not LevyView(f).attack()


def test_joint_requires_eligibility_and_same_row():
    assert LevyView(Scene().war()).joints() == [Joint((1219, 333), 254)]
    for fields in (dict(slots="16/16"), dict(timer="00:02"), dict(timer="12:60"),
                   dict(join_offset=226), dict(slots="?/16")):
        assert not LevyView(Scene().war(**fields)).joints()
    f = Scene().war()
    f.bgr[276:301, 1174:1300] = 0  # other rally with the same yellow button
    assert not LevyView(f).joints()
    assert seconds("00:00") == 0 and seconds("1:07") == 67 and seconds("10") is None


def test_ongoing_joint_requires_explicit_battle_status_not_just_an_absent_timer():
    f = Scene().war(fighting=True)
    assert LevyView(f).joints() == [Joint((1219, 333), None)]
    f.bgr[162:189, 596:684] = 0
    assert not LevyView(f).joints()
    assert not LevyView(Scene().war(timer="")).joints()
    for fields in (dict(slots="16/16"), dict(slots="?/16"), dict(join_offset=226)):
        assert not LevyView(Scene().war(fighting=True, **fields)).joints()
    f = Scene().war(fighting=True)
    f.bgr[276:301, 1174:1300] = 0  # unrelated battle with an enabled Join button
    assert not LevyView(f).joints()
    f = Scene().war(fighting=True)
    f.bgr[310:354, 1153:1192] = 120
    assert not LevyView(f).joints()


def test_confirm_only_selected_first_slot_and_nonempty_teleport_quota():
    assert LevyView(Scene().dispatch()).join_confirm() == (755, 861)
    f = Scene().dispatch()
    f.lines[(754, 860, 786, 886)] = "50"
    assert not LevyView(f).join_confirm()
    f = Scene().dispatch(recall=True)
    f.bgr[:, 844:936] = f.bgr[:, 706:798]
    assert not LevyView(f).recall_confirm()
    assert not LevyView(Scene().dispatch(selected=False)).join_confirm()
    assert not LevyView(Scene().dispatch()).recall_confirm()
    for fields in (dict(count="0/2"), dict(count="?/2"), dict(selected=False)):
        assert not LevyView(Scene().dispatch(recall=True, **fields)).recall_confirm()
    for count, expected in (("0/2", 0), ("1/2", 1), ("2/2", 2), ("?/2", None), ("1/3", None)):
        assert LevyView(Scene().dispatch(recall=True, count=count)).recall_remaining() == expected
    assert not LevyView(Scene().dispatch(recall=True)).recall_confirm(expected=2)
    assert LevyView(Scene().dispatch(recall=True)).recall_confirm() == (753, 792)


def test_recall_only_from_positive_evidence():
    f = Scene().star_map()
    assert not LevyView(f).missing_target()
    assert not LevyView(f.missing("找不到玩家")).missing_target()
    assert LevyView(f.missing()).missing_target()
    f.bgr[309:365, 565:1355] = 255
    assert not LevyView(f).missing_target()
    assert not LevyView(Scene().add("base", 1852, 856)).station()
    assert not LevyView(Scene().add("choose", 560, 230)).planet()
    assert not LevyView(Scene().add("recall", 880, 564)).recall_menu()


def test_displaced_toast_must_be_centered_and_high_confidence():
    f = Scene().star_map()
    hit = SimpleNamespace(text="附近未搜尋到至高教徵繳艦", confidence=0.99,
                          box=[(258, 30), (530, 30), (530, 60), (258, 60)])
    f.reader = SimpleNamespace(read=lambda _area: [hit])
    assert LevyView(f).missing_target()
    hit.confidence = 0.45
    assert not LevyView(f).missing_target()
    hit.confidence = 0.99
    hit.box = [(15, 30), (287, 30), (287, 60), (15, 60)]
    assert not LevyView(f).missing_target()


def cli(*flags):
    parser = argparse.ArgumentParser()
    tribute_cycle.add_parser(parser.add_subparsers())
    args = parser.parse_args(["tribute-cycle", *flags])
    return args.func(args)


def test_plan_and_cli_options_serialize_without_old_task_or_inputs(monkeypatch, capsys):
    monkeypatch.setattr(tribute_cycle, "_live", lambda *_: pytest.fail("unexpected input"))
    cfg = CycleOptions("", levy=LevyOptions(priority=False, auto_refill=False, auto_recall=True),
                       total_rallies=2, strict_count=True)
    assert "--level" not in cfg.arguments() and "--batch-size" not in cfg.arguments()
    assert cli(*cfg.arguments()) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["activity"] == "levy" and plan["level"] == 30 and plan["flagship"] == 1
    assert plan["size"] == [1920, 1080] and plan["total_rallies"] == 2
    assert plan["auto_recall"] and not plan["priority"] and not plan["auto_refill"]
    assert "recall_limit" not in plan and "--recall-limit" not in cfg.arguments()
    for flags in [("--levy", "--no-joint", "--joint-only"), ("--levy", "--recall-limit", "3"),
                  ("--levy", "--level", "3"), ("--no-joint", "--captain", "Name"),
                  ("--levy", "--joint-only", "--auto-recall"), ("--captain", "Name", "--auto-recall"), ()]:
        with pytest.raises(SystemExit, match="2"):
            cli(*flags)


class Replay:
    """Click by click replay, using the actual TributeLoop two-frame input guard."""
    def __init__(self, initial, *steps, points=(98, 88, 88), **options):
        self.current, self.steps, self.now = initial, deque(steps), 0.0
        self.events, self.clicks, self.records = [], [], []
        self.escapes = 0
        self.finish = False
        self.loop = TributeLoop(self, clock=lambda: self.now)
        readings = iter(points)
        self.loop.read_action_points = lambda: (next(readings), 300)
        cfg = CycleOptions("", **({"total_rallies": 1, "strict_count": True, "levy": LevyOptions(),
                                  "repair_after_rally": False} | options))
        self.runner = LevyRunner(self.loop, cfg, self.emit, lambda: self.finish)

    def emit(self, key, **entry):
        self.events.append(key)
        self.records.append({"event": key, **entry})

    def frame(self):
        if isinstance(self.current, Exception):
            raise self.current
        return self.current

    def pause(self, duration):
        self.now += duration
        assert self.now < 500, "unexpected loop"
        if self.steps and self.steps[0][0] == "idle":
            _, self.current = self.steps.popleft()

    def click(self, point):
        expected, self.current = self.steps.popleft()
        assert point == expected
        self.clicks.append(point)

    def escape(self):
        expected, self.current = self.steps.popleft()
        assert expected == "esc"
        self.escapes += 1


def returned():
    return ("idle", Scene().star_map())


def test_solo_independent_first_only():
    game = Replay(Scene().star_map(group=True),
                  ((79, 229), Scene().star_map(selected=False)),
                  ((56, 274), Scene().star_map()),
                  ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned())
    result = game.runner.run()
    assert (result.solo, result.joint, result.ap) == (1, 0, 88)
    assert game.events.count("round_confirmed") == 1 and not game.steps


def test_star_preempts_even_an_open_target_and_first_ship_is_reselected():
    game = Replay(Scene().star_map(),
                  ((1879, 673), Scene().star_map(star=True).target()),
                  ((1876, 591), Scene().war()),
                  ((1219, 333), Scene().dispatch(selected=False)),
                  ((748, 989), Scene().dispatch()),
                  ((755, 861), Scene().star_map(busy=True)), returned(), points=(98, 68, 68))
    result = game.runner.run()
    assert result.joint == 1 and result.solo == 0 and not game.steps
    assert "levy_preempt" in game.events and (1124, 713) not in game.clicks


@pytest.mark.parametrize("loading_frames", [2, 3])
@pytest.mark.parametrize("recall", [False, True])
def test_first_ship_auto_selected_during_dispatch_is_not_toggled(monkeypatch, loading_frames, recall):
    opening = Scene().dispatch(recall=recall, selected=False)
    ready = Scene().dispatch(recall=recall, timer="01:15")
    if recall:
        path = recall_path()[1:-1]  # _recall starts after the gold search reported no target.
        game = Replay(Scene().star_map(), *path, ((909, 584), opening),
                      ((753, 792), Scene().star_map()), levy=LevyOptions(auto_recall=True))
    else:
        game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war(timer="02:15")),
                      ((1219, 333), opening), ((755, 861), Scene().star_map(busy=True)),
                      returned(), points=(80, 50, 50))
    original = game.frame

    def delayed_outline():
        nonlocal loading_frames
        if game.current is opening:
            if loading_frames == 0:
                game.current = ready
            loading_frames -= 1
        return original()

    monkeypatch.setattr(game, "frame", delayed_outline)
    if recall:
        game.runner._recall()
        assert game.runner.recalls == 1 and game.clicks.count((753, 792)) == 1
    else:
        assert game.runner.run().joint == 1 and game.clicks.count((755, 861)) == 1
    assert (748, 922 if recall else 989) not in game.clicks and not game.steps


@pytest.mark.parametrize("state", ["partial", "multiple", "ignored", "expired", "list"])
def test_unverified_ship_selection_leaves_known_page_and_continues_solo(state):
    setup = Scene().dispatch()
    exit_steps = [("esc", Scene().star_map())]
    if state == "multiple":
        setup.bgr[:, 844:936] = setup.bgr[:, 706:798]
    elif state == "partial":
        setup.bgr[1037:1040, 706:798] = 0
    else:
        setup = Scene().dispatch(selected=False)
        if state == "expired":
            exit_steps = [((748, 989), Scene().star_map())]
        elif state == "list":
            exit_steps = [((748, 989), Scene().war()), ((607, 36), Scene().star_map())]
        else:
            exit_steps.insert(0, ((748, 989), setup))
    game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war()),
                  ((1219, 333), setup), *exit_steps, ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned())
    assert game.runner.run().solo == 1 and not game.steps
    assert game.events.count("levy_join_unavailable") == game.events.count("round_submitted") == 1
    assert (755, 861) not in game.clicks


@pytest.mark.parametrize("error", [ObservationTimeout, GameDisconnected])
def test_lost_dispatch_does_not_dismiss_unknown_page_or_replay_order(error):
    page = Scene() if error is ObservationTimeout else GameDisconnected("offline")
    game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war()),
                  ((1219, 333), Scene().dispatch(selected=False)), ((748, 989), page))
    with pytest.raises(error):
        game.runner.run()
    assert not game.steps and "round_submitted" not in game.events


@pytest.mark.parametrize("selected", [False, True])
def test_f9_while_join_panel_appears_never_selects_or_submits(selected):
    game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war()),
                  ((1219, 333), Scene().dispatch(selected=selected)), ("esc", Scene().star_map()),
                  points=(80, 80))
    game.runner.finish_requested = lambda: (1219, 333) in game.clicks
    assert game.runner.run().reason == "requested" and not game.steps
    assert "round_submitted" not in game.events


def test_too_late_does_not_submit_and_resumes_solo():
    game = Replay(Scene().star_map(star=True),
                  ((1876, 591), Scene().war(timer="01:45")),
                  ((1219, 333), Scene().dispatch(timer="02:00")),
                  ("esc", Scene().star_map(star=True)),
                  ((1879, 673), Scene().star_map(star=True).target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned())
    assert game.runner.run().solo == 1 and "levy_too_late" in game.events


def test_ongoing_joint_preempts_solo_without_inventing_a_countdown():
    game = Replay(Scene().star_map(star=True),
                  ((1876, 591), Scene().war(fighting=True)),
                  ((1219, 333), Scene().dispatch(timer="")),
                  ((755, 861), Scene().star_map(busy=True)), returned(), points=(98, 68, 68))
    game.runner.unreachable = [1, 150]
    result = game.runner.run()
    assert result.joint == 1 and result.solo == 0 and not game.steps
    assert "levy_battle_join" in game.events and "levy_no_joint" not in game.events
    assert game.events.count("round_submitted") == game.events.count("round_confirmed") == 1


def test_ongoing_joint_does_not_bypass_the_price_check():
    setup = Scene().dispatch()
    setup.lines[(754, 860, 786, 886)] = "50"
    game = Replay(Scene().star_map(star=True),
                  ((1876, 591), Scene().war(fighting=True)), ((1219, 333), setup))
    with pytest.raises(ObservationTimeout):
        game.runner.run()
    assert "levy_battle_join" in game.events and "round_submitted" not in game.events
    assert game.clicks == [(1876, 591), (1219, 333)]


@pytest.mark.parametrize("stage", ["selection", "travel", "confirm"])
def test_failed_join_escapes_once_then_runs_solo_instead_of_reopening_the_row(stage):
    panel = Scene().dispatch(timer="" if stage == "travel" else "00:46")
    if stage == "selection":
        panel.bgr[5:69, 1730:1904] = 0  # no AP icon; cannot select or submit
        assert not LevyView(panel).join_setup()
    elif stage == "confirm":
        panel.lines[(754, 860, 786, 886)] = "50"
    assert LevyView(panel).join_panel()
    after = Scene().star_map(star=True)
    game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war()),
                  ((1219, 333), panel), ("esc", Scene().war()), ((607, 36), after),
                  ((1879, 673), Scene().star_map(star=True).target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(), retry_forever=True)
    result = game.runner.run()
    assert (result.solo, result.joint) == (1, 0) and not game.steps
    assert game.escapes == game.events.count("levy_join_escape") == 1
    assert [e["stage"] for e in game.records if e["event"] == "levy_join_unavailable"] == [stage]
    assert game.clicks.count((1876, 591)) == 1 and (755, 861) not in game.clicks
    assert [e["activity"] for e in game.records if e["event"] == "round_submitted"] == ["solo"]


@pytest.mark.parametrize("missing", ["ap_icon", "dispatch", "sail", "rating", "both_labels"])
def test_exit_evidence_cannot_authorize_a_join(missing):
    panel = Scene().dispatch()
    if missing == "ap_icon":
        panel.bgr[5:69, 1730:1904] = 0
    if missing == "dispatch":
        panel.bgr[946:1033, 693:804] = 0
    if missing in ("sail", "both_labels"):
        panel.bgr[769:798, 695:801] = 0
    if missing in ("rating", "both_labels"):
        panel.bgr[711:739, 579:666] = 0
    if missing == "both_labels":
        assert not LevyView(panel).join_panel()
        panel.lines[(692, 763, 808, 796)] = "航行時間："
    view = LevyView(panel)
    assert view.join_panel() and not view.join_setup()
    assert view.join_confirm() is None and view.sail_seconds() is None


def test_too_far_assembly_does_not_hide_battle_in_another_row():
    both = Scene().war(timer="01:45")
    battle = Scene().war(fighting=True)
    both.bgr[380:606, :] = battle.bgr[154:380, :]
    both.lines[(1074, 476, 1126, 505)] = "1/16"
    game = Replay(Scene().star_map(star=True),
                  ((1876, 591), both), ((1219, 333), Scene().dispatch(timer="02:15")),
                  ("esc", Scene().star_map(star=True)),
                  ((1876, 591), both), ((1219, 559), Scene().dispatch()),
                  ((755, 861), Scene().star_map(busy=True)), returned(), points=(98, 68, 68))
    assert game.runner.run().joint == 1 and not game.steps
    assert game.events.count("levy_too_late") == game.events.count("levy_battle_join") == 1


def test_star_but_no_eligible_row_does_not_block_solo_or_click_a_neighbour():
    game = Replay(Scene().star_map(star=True),
                  ((1876, 591), Scene().war(join_offset=226)),
                  ((607, 36), Scene().star_map(star=True)),
                  ((1879, 673), Scene().star_map(star=True).target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned())
    assert game.runner.run().solo == 1 and "levy_no_joint" in game.events
    assert game.clicks.count((1876, 591)) == 1


def test_refill_when_needed_once_uses_correct_threshold_and_stops_on_hard_limit():
    game = Replay(Scene().star_map(),
                  ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(), points=(8, 320, 310, 310))

    def refill(*, preview, only_if_below, allow_use):
        assert not preview and allow_use() and only_if_below == 10
        return True

    game.loop.refill = refill
    result = game.runner.run()
    assert result.refills == 1 and result.solo == 1 and result.ap == 310
    game = Replay(Scene().star_map(), points=(8,), levy=LevyOptions(auto_refill=False))
    with pytest.raises(CycleError, match="need 10"):
        game.runner.run()
    assert not game.clicks


def home_card(y=774):
    # Header, home icon and occupation bar. No recall button in the low view.
    scene = Scene()
    scene.bgr[y-94:y-13, 783:1155] = (63, 45, 24)
    scene.bgr[y-13:y, 783:1155] = (211, 219, 215)
    scene.bgr[y-124:y-95, 954:984] = (13, 195, 113)
    scene.bgr[y-120:y-110, 961:977] = (5, 52, 38)
    scene.bgr[y:y+43, 800:1138] = (96, 181, 245)
    scene.lines[(816, y+7, 881, y+36)] = "佔領值"
    scene.lines[(1050, y+7, 1088, y+35)] = "200"
    return scene


def test_home_pan_requires_low_verified_card_and_blank_space():
    assert EventView(home_card()).home_pan() == ((315, 788), (315, 278))
    assert EventView(home_card(256)).home_pan() is None
    other = home_card()
    other.bgr[650:679, 954:984] = 0
    assert EventView(other).home_pan() is None
    obscured = home_card()
    obscured.bgr[700:830] = 255
    assert EventView(obscured).home_pan() is None
    busy = home_card()
    for x in (315, 1590, 450, 1500):
        busy.bgr[705:850, x-30:x+30] = 255
    assert EventView(busy).home_surface and EventView(busy).home_pan() is None


@pytest.mark.parametrize("collapsed", [False, True])
def test_recall_pans_clipped_home_then_reacquires_menu(collapsed):
    path = recall_path(chooser=True)
    position, menu = path[-2]
    path[-2] = (position, home_card())
    if collapsed:
        path.insert(-1, ((959, 420), menu))
    game = Replay(Scene().star_map(), *path[1:], ((753, 792), Scene().star_map()),
                  levy=LevyOptions(auto_recall=True))
    gestures = []

    def drag(start, end):
        gestures.append((start, end))
        game.current = Scene().star_map().add("arrow", 932, 245) if collapsed else menu

    game.drag = drag
    game.runner._recall()
    assert gestures == [((315, 788), (315, 278))]
    assert game.events.count("levy_home_pan") == game.events.count("levy_recall_sent") == 1
    assert game.clicks[-2:] == [(909, 584), (753, 792)] and not game.steps


def test_hidden_joint_hud_pans_once_without_repeating_join():
    game = Replay(home_card(), points=(150,), retry_forever=True)
    gestures = []

    def drag(start, end):
        gestures.append((start, end))
        game.current = Scene().star_map(busy=True)
        game.steps.extend([("idle", game.current), returned()])

    game.drag = drag
    game.runner.ap = 179
    game.runner._settle("joint")
    assert len(gestures) == game.events.count("levy_departed") == game.runner.joint == 1
    assert not game.clicks and game.events.count("round_submitted") == 1


def recall_path(*, chooser=False, count="1/2", menu_empty=False):
    menu = Scene().add("recall", 880, 564).add("port", 789, 559).add("recall_label", 887, 628)
    if menu_empty:
        menu.lines[(889, 602, 929, 620)] = "0/2"
    planet = Scene().add("choose", 560, 230).add("planet", 575, 276)
    station = Scene().add("galaxy_back", 16, 14).add("base", 1852, 856).add("base_label", 1852, 903)
    path = [((1879, 673), Scene().star_map().missing()), ((1878, 812), station),
            ((1873, 877), Scene().star_map().add("arrow", 932, 590)),
            ((959, 765), planet if chooser else menu)]
    if chooser:
        path.append(((630, 289), menu))
    if not menu_empty:
        path.append(((909, 584), Scene().dispatch(recall=True, count=count)))
    return path


@pytest.mark.parametrize("chooser", (False, True))
def test_missing_target_branches_then_single_recall_and_resume(chooser):
    game = Replay(Scene().star_map(), *recall_path(chooser=chooser),
                  ((753, 792), Scene().star_map()),
                  ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(), levy=LevyOptions(auto_recall=True))
    result = game.runner.run()
    assert result.recalls == result.solo == 1 and not game.steps
    assert game.events.count("levy_recall_wait") == 1
    assert game.runner.recall_ready_at - game.runner.last_recall_at == pytest.approx(1200)


@pytest.mark.parametrize("menu_empty,count", [(True, "0/2"), (False, "0/2"), (False, "?/2")])
def test_no_usable_recall_returns_to_map_and_can_immediately_join_star(menu_empty, count):
    close = (390, 200) if menu_empty else (460, 470)
    game = Replay(Scene().star_map(), *recall_path(menu_empty=menu_empty, count=count),
                  (close, Scene().star_map(star=True)), ((1876, 591), Scene().war(fighting=True)),
                  ((1219, 333), Scene().dispatch()), ((755, 861), Scene().star_map(busy=True)), returned(),
                  levy=LevyOptions(auto_recall=True), points=(98, 68, 68))
    result = game.runner.run()
    assert result.recalls == 0 and result.joint == 1 and not game.steps
    assert (753, 792) not in game.clicks
    event = "levy_recall_wait" if count == "0/2" else "levy_recall_unreadable"
    assert next(r["delay"] for r in game.records if r["event"] == event) == (1200 if count == "0/2" else 60)


def test_quota_exhausted_during_confirmation_closes_panel_and_resumes_search():
    game = Replay(Scene().star_map(), *recall_path(),
                  ("idle", Scene().dispatch(recall=True, count="0/2")), ((460, 470), Scene().star_map()),
                  ((1879, 673), Scene().star_map().missing()), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(), levy=LevyOptions(auto_recall=True))
    result = game.runner.run()
    assert result.recalls == 0 and result.solo == 1 and not game.steps
    assert (753, 792) not in game.clicks and game.events.count("levy_recall_wait") == 1


def test_f9_in_recall_selection_never_confirms_or_waits_for_cooldown():
    game = Replay(Scene().star_map(), *recall_path(), ((460, 470), Scene().star_map()),
                  levy=LevyOptions(auto_recall=True), points=(90, 90))
    game.runner.finish_requested = lambda: (909, 584) in game.clicks
    result = game.runner.run()
    assert result.reason == "requested" and result.recalls == 0 and not game.steps
    assert game.now < 5 and (753, 792) not in game.clicks and "levy_recall_wait" not in game.events


def test_recall_twice_then_third_after_rolling_cooldown_in_same_run():
    def recall_and_fight():
        # Even if the UI still reads 2/2, enforce two uses per rolling window.
        return [*recall_path(count="2/2"), ((753, 792), Scene().star_map()),
                ((1879, 673), Scene().star_map().target()), ((1124, 713), Scene().star_map(busy=True)), returned()]

    game = Replay(Scene().star_map(), *recall_and_fight(), *recall_and_fight(),
                  ((1879, 673), Scene().star_map().missing()), *recall_and_fight(),
                  levy=LevyOptions(auto_recall=True), points=(98, 88, 78, 78, 68, 68), total_rallies=3)
    offset = 0
    game.runner.clock = lambda: game.now + offset

    def advance(key, **fields):
        nonlocal offset
        game.emit(key, **fields)
        if key == "levy_search_retry":
            assert game.clicks.count((753, 792)) == 2
            assert 1190 < game.runner.recall_ready_at - game.runner.clock() <= 1200
            offset += RECALL_WINDOW

    game.runner.emit = advance
    result = game.runner.run()
    assert result.recalls == result.solo == 3 and not game.steps
    assert game.events.count("levy_search_retry") == 1 and game.clicks.count((1878, 812)) == 3


def test_consecutive_misses_after_recall_do_not_burn_another_charge():
    game = Replay(Scene().star_map(), *recall_path(count="2/2"), ((753, 792), Scene().star_map()),
                  ((1879, 673), Scene().star_map().missing()), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(), levy=LevyOptions(auto_recall=True))
    result = game.runner.run()
    assert result.recalls == result.solo == 1 and not game.steps and not game.runner.same_search_until
    assert "levy_recall_wait" not in game.events and "levy_search_retry" in game.events


@pytest.mark.parametrize("timeout", (False, True))
def test_lost_target_searches_again_without_accidental_recall(timeout):
    missing = Scene().star_map() if timeout else Scene().star_map().missing()
    game = Replay(Scene().star_map(), ((1879, 673), missing),
                  ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  levy=LevyOptions(auto_recall=timeout))
    result = game.runner.run()
    assert result.solo == 1 and result.recalls == 0 and not game.steps
    assert game.events.count("levy_search_retry") == 1 and game.events.count("round_submitted") == 1


def test_three_empty_gold_searches_recall_once_then_solo_even_if_more_timeouts():
    # Reproduce repeated target timeouts without a recognized no-target toast.
    home = Scene().star_map()
    empty = [((1879, 673), home)] * 3
    game = Replay(home, *empty, *recall_path(chooser=True, count="2/2")[1:],
                  ((753, 792), home), *empty,
                  ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  levy=LevyOptions(auto_recall=True), points=(169, 159, 159))
    result = game.runner.run()
    assert (result.recalls, result.solo, result.ap) == (1, 1, 159) and not game.steps
    assert game.clicks[:4] == [(1879, 673)] * 3 + [(1878, 812)]
    assert game.clicks.count((753, 792)) == game.events.count("levy_timeout_recall") == 1
    assert "levy_returning" not in game.events and game.events.count("round_submitted") == 1
    retries = [row for row in game.records if row["event"] == "levy_search_retry"]
    assert [(r["timeouts"], r["threshold"]) for r in retries[:2]] == [(1, 3), (2, 3)]
    assert len(retries) == 5 and all(r["recall_wait"] > 0 for r in retries[2:])
    assert not game.runner.target_timeouts


@pytest.mark.parametrize("block", ["disabled", "cooldown", "partial_card", "input", "unstable"])
def test_only_eligible_target_timeouts_advance_recall_streak(monkeypatch, block):
    home = Scene().star_map()
    screen = Scene().star_map().target(cost="30") if block == "partial_card" else home
    game = Replay(home, ((1879, 673), screen), levy=LevyOptions(auto_recall=block != "disabled"))
    runner = game.runner
    runner.ap = 169
    runner.search_misses = 14  # The generic backoff is not the recall trigger.
    runner.target_timeouts = 2
    if block == "cooldown":
        runner.recall_ready_at = RECALL_WINDOW
    elif block == "input":
        reject_three_presses(monkeypatch, game, (1879, 673))
    elif block == "unstable":
        positions = iter([(1124, 713)])
        monkeypatch.setattr(LevyView, "attack", lambda _v: next(positions, None))
    runner._solo()
    assert not runner.target_timeouts and not runner.recalls
    assert game.clicks == ([] if block == "input" else [(1879, 673)])
    assert game.events == ["levy_search_retry"]
    assert game.records[0]["reason"] == {"input": "icon", "unstable": "unstable"}.get(block, "target")
    assert ("recall_wait" in game.records[0]) == (block == "cooldown")


def test_late_target_cancels_recall_even_if_card_vanishes_again():
    game = Replay(Scene().star_map().target(), returned(), levy=LevyOptions(auto_recall=True))
    game.runner.target_timeouts = 2
    game.runner._recall(timeouts=3)
    assert not game.clicks and not game.runner.recalls and not game.runner.target_timeouts
    assert game.events == ["levy_timeout_recall", "levy_search_retry"]


@pytest.mark.parametrize("interrupt", ["star", "finish"])
def test_star_or_finish_before_timeout_recall_never_opens_station(interrupt):
    steps = [((1879, 673), Scene().star_map())]
    if interrupt == "star":
        steps.extend([((1876, 591), Scene().war()), ((1219, 333), Scene().dispatch()),
                      ((755, 861), Scene().star_map(busy=True)), returned()])
    game = Replay(Scene().star_map(), *steps, levy=LevyOptions(auto_recall=True),
                  points=(90, 60, 60) if interrupt == "star" else (90, 90))
    game.runner.target_timeouts = 2

    def on_event(key, **data):
        game.emit(key, **data)
        if key == "levy_timeout_recall":
            game.finish = interrupt == "finish"
            game.current = Scene().star_map(star=not game.finish)

    game.runner.emit = on_event
    result = game.runner.run()
    assert not game.steps and result.recalls == 0 and (1878, 812) not in game.clicks
    assert game.events.count("levy_timeout_recall") == 1 and not game.runner.target_timeouts
    if interrupt == "star":
        assert result.joint == 1 and "levy_preempt" in game.events
    else:
        assert result.reason == "requested" and "round_submitted" not in game.events


def test_card_moves_between_frames_only_click_the_new_stable_button(monkeypatch):
    positions = iter([(1124, 713), (1124, 713), (1179, 702), None, (1192, 704), (1193, 705)])
    monkeypatch.setattr(LevyView, "attack", lambda _view: next(positions))
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1193, 705), Scene().star_map(busy=True)), returned())
    assert game.runner.run().solo == 1
    assert game.clicks == [(1879, 673), (1193, 705)]


def test_vanished_card_restarts_from_gold_then_accepts_star_during_backoff(monkeypatch):
    card = Scene().star_map().target()
    game = Replay(Scene().star_map(), ((1879, 673), card),
                  ((1876, 591), Scene().war(fighting=True)), ((1219, 333), Scene().dispatch()),
                  ((755, 861), Scene().star_map(busy=True)), returned(), points=(98, 68, 68))
    positions = iter([(1124, 713), (1124, 713)])
    monkeypatch.setattr(LevyView, "attack", lambda _view: next(positions, None))
    def on_event(key, **data):
        game.events.append(key)
        if key == "levy_search_retry":
            assert data["reason"] == "unstable"
            game.current = Scene().star_map(star=True)
    game.runner.emit = on_event
    result = game.runner.run()
    assert result.joint == 1 and result.solo == 0 and not game.steps
    assert game.clicks.count((1879, 673)) == 1 and game.events.count("round_submitted") == 1


def test_repeated_misses_respect_stop_time_and_do_not_loop_recalls():
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().missing()),
                  ((1879, 673), Scene().star_map().missing()), hours=5/3600,
                  strict_count=False, total_rallies=None, points=(80, 80), levy=LevyOptions(auto_recall=True))
    game.runner.recall_ready_at = RECALL_WINDOW
    result = game.runner.run()
    assert result.reason == "time_limit" and result.rallies == result.recalls == 0
    assert game.events.count("levy_search_retry") == 2 and not game.steps


def test_no_retry_outside_verified_map_or_after_post_submit_timeout(monkeypatch):
    game = Replay(Scene().star_map(), ((1879, 673), Scene()))
    with pytest.raises(ObservationTimeout):
        game.runner.run()
    assert "levy_search_retry" not in game.events
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned())
    def uncertain(_kind, **_kwargs):
        raise ObservationTimeout("post-submit")
    monkeypatch.setattr(game.runner, "_settle", uncertain)
    with pytest.raises(ObservationTimeout, match="post-submit"):
        game.runner.run()
    assert "levy_search_retry" not in game.events and game.clicks.count((1124, 713)) == 1


@pytest.mark.parametrize("reads", [(157, 157, 157), (157, 158, 158)])
def test_idle_solo_without_debit_rechecks_three_times_then_prioritizes_new_star(reads):
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(star=True)),
                  ((1876, 591), Scene().war(fighting=True)), ((1219, 333), Scene().dispatch()),
                  ((755, 861), Scene().star_map(busy=True)), returned(),
                  points=(157, *reads, reads[-1]-30, reads[-1]-30), repair_after_rally=True)
    result = game.runner.run()
    assert result.solo == 0 and result.joint == 1 and result.repairs == 0 and not game.steps
    assert game.events.count("round_no_charge") == game.events.count("levy_verify_idle_miss") == 1
    assert game.events[:game.events.index("round_no_charge")].count("ap_read") == 4
    assert game.events.count("round_submitted") == 2 and game.events.count("round_confirmed") == 1
    assert game.clicks.count((1124, 713)) == 1 and game.now >= 22


@pytest.mark.parametrize("change", ["debit", "excess", "late_departure", "wrench", "disconnect", "finish"])
def test_idle_miss_never_replays_on_changed_evidence_or_stop(change):
    reads = {"debit": (157, 157, 147), "excess": (157, 159, 159)}.get(change, (157, 157, 157))
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map()), points=(157, *reads, 157))

    def change_after_read(key, **data):
        game.emit(key, **data)
        if key == "ap_read" and game.events.count("ap_read") == 2:
            if change == "late_departure":
                game.current = Scene().star_map(busy=True)
            if change == "wrench":
                game.current = Scene().star_map().add("map_quick_repair", 122, 304, "tribute_loop")
            if change == "disconnect":
                game.current = GameDisconnected("offline")
            if change == "finish":
                game.finish = True

    game.runner.emit = change_after_read
    if change == "finish":
        assert game.runner.run().reason == "requested" and game.events.count("round_no_charge") == 1
    else:
        with pytest.raises(GameDisconnected if change == "disconnect" else CycleError):
            game.runner.run()
        assert "round_no_charge" not in game.events
    assert len(game.clicks) == 2 and "round_confirmed" not in game.events


def test_unverified_order_or_disconnect_does_not_resubmit():
    for after, error in [(Scene().star_map(), CycleError), (GameDisconnected("offline"), GameDisconnected)]:
        game = Replay(Scene().star_map(),
                      ((1879, 673), Scene().star_map().target()), ((1124, 713), after))
        with pytest.raises(error):
            game.runner.run()
        assert game.events.count("round_submitted") == 1 and "round_confirmed" not in game.events


@pytest.mark.parametrize("ap,second", [(51, 51), (51, 52), (52, 52)])
def test_missed_solo_badge_requires_new_wrench_stable_idle_and_two_matching_ap_reads(ap, second):
    returned_idle = Scene().star_map().add("map_quick_repair", 122, 304, "tribute_loop")
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), returned_idle), ((145, 327), Scene().star_map()),
                  ((1879, 673), Scene().star_map().target()), ((1124, 713), Scene().star_map(busy=True)),
                  returned(), points=(61, ap, second, second - 10, second - 10),
                  total_rallies=2, repair_after_rally=True)
    result = game.runner.run()
    assert (result.solo, result.repairs) == (2, 1) and not game.steps
    assert game.events.count("levy_verify_short_return") == game.events.count("levy_departed") == 1
    assert game.events.count("round_submitted") == game.events.count("round_confirmed") == 2
    assert game.events.index("levy_check_charge") < game.events.index("round_confirmed")
    assert game.now >= 19 and game.clicks.count((1124, 713)) == 2


@pytest.mark.parametrize("case", ["preexisting", "uncharged", "excess", "joint", "lost_wrench", "unselected"])
def test_no_short_return_credit_without_all_evidence(case):
    idle = Scene().star_map(selected=case != "unselected").add("map_quick_repair", 122, 304, "tribute_loop")
    target = Scene().star_map().target()
    if case == "preexisting":
        target.add("map_quick_repair", 122, 304, "tribute_loop")
    if case == "joint":
        game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war()),
                      ((1219, 333), Scene().dispatch()), ((755, 861), idle), points=(61,))
    else:
        ap = {"uncharged": 61, "excess": 31}.get(case, 51)
        game = Replay(Scene().star_map(), ((1879, 673), target), ((1124, 713), idle), points=(61, ap, ap))
    if case == "lost_wrench":
        def lose_wrench(key, **data):
            game.emit(key, **data)
            if key == "levy_check_charge":
                game.current = Scene().star_map()
        game.runner.emit = lose_wrench
    with pytest.raises(CycleError) as error:
        game.runner.run()
    assert error.value.code in {"levy_not_departed", "levy_ap_mismatch"}
    assert game.events.count("round_submitted") == 1 and "round_confirmed" not in game.events
    assert "repair_done" not in game.events and not game.steps


def pending_join(after, *steps, points=(170,), fighting=False, retry=True):
    # Use the worker's real pending-order latch as well as its click guards.
    game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war(fighting=fighting)),
                  ((1219, 333), Scene().dispatch()), ((755, 861), after), *steps,
                  points=points, result_timeout=60, retry_forever=retry)
    cfg = game.runner.options
    loop = tribute_cycle.CycleLoop(game, game.emit, cfg, clock=lambda: game.now)
    loop.read_action_points = game.loop.read_action_points
    game.loop = loop
    game.runner = LevyRunner(loop, cfg, loop.emit, lambda: game.finish)
    return game


@pytest.mark.parametrize("fighting,retained", [(False, False), (True, True)])
def test_pending_join_verified_no_charge_resumes_solo_without_replaying(fighting, retained):
    idle = Scene().star_map(star=True)
    panel = Scene().dispatch()
    panel.lines[(1848, 19, 1906, 50)] = "143"
    exit_steps = [((460, 470), Scene().war()), ((607, 36), idle)] if retained else []
    ap = 143 if retained else 170
    game = pending_join(panel if retained else idle, *exit_steps,
                        ((1879, 673), Scene().star_map(star=True).target()),
                        ((1124, 713), Scene().star_map(busy=True)), returned(),
                        points=(ap, ap, ap + 1, ap + 1, ap - 9, ap - 9), fighting=fighting)
    result = game.loop.execute(game.runner)
    assert (result.solo, result.joint, result.rallies) == (1, 0, 1)
    assert not game.steps and not game.escapes and not game.loop.unverified
    assert game.clicks.count((755, 861)) == 1 and game.now >= 24
    assert game.events.count("levy_join_back") == len(exit_steps)
    assert game.events.count("round_no_charge") == game.events.count("levy_verify_idle_miss") == 1
    assert game.events[:game.events.index("round_no_charge")].count("ap_read") == 4
    assert [e["activity"] for e in game.records if e["event"] == "round_submitted"] == ["joint", "solo"]
    assert "auto_retry" not in game.events


def test_pending_join_only_dismisses_the_verified_panel_once_and_rechecks_the_map():
    panel = Scene().dispatch()
    panel.lines[(1848, 19, 1906, 50)] = "170"
    game = pending_join(panel, ((460, 470), panel), points=(170, 170, 170, 170, 170))
    idle, blank = Scene().star_map(), Scene()
    pause = game.pause

    def animate(duration):
        pause(duration)
        if game.now > 24:
            game.current = idle

    def publish(key, **data):
        game.emit(key, **data)
        if key == "ap_read" and game.events.count("ap_read") == 2:
            game.current = blank  # The profile disappears just before the fleet column returns.
        if key == "round_no_charge":
            game.finish = True

    game.loop.publish = publish
    game.pause = animate
    result = game.loop.execute(game.runner)
    assert result.reason == "requested" and not result.rallies
    assert game.events.count("levy_join_back") == game.events.count("round_no_charge") == 1
    assert game.clicks == [(1876, 591), (1219, 333), (755, 861), (460, 470)] and not game.escapes


def test_pending_join_exit_requires_the_price_and_ap_not_just_the_sailing_panel():
    panel = Scene().dispatch()
    assert EventView(panel).open_join_ap() is None
    panel.lines[(1848, 19, 1906, 50)] = "143"
    assert EventView(panel).open_join_ap() == 143
    panel.lines[(754, 860, 786, 886)] = "50"
    assert EventView(panel).join_panel() and EventView(panel).open_join_ap() is None


@pytest.mark.parametrize("during_read", [False, True])
def test_pending_join_late_departure_still_settles_the_original_order(during_read):
    game = pending_join(Scene().star_map() if during_read else Scene(),
                        points=(170, 170, 140, 140) if during_read else (170, 140, 140))
    busy, idle = Scene().star_map(busy=True), Scene().star_map()
    pause = game.pause

    def late_departure(duration):
        pause(duration)
        if "levy_departed" in game.events:
            game.current = idle
        elif "levy_wait_departure" in game.events and (not during_read or game.events.count("ap_read") == 2):
            assert game.loop.unverified
            game.current = busy

    game.pause = late_departure
    result = game.loop.execute(game.runner)
    assert (result.joint, result.ap) == (1, 140)
    assert game.events.count("levy_departed") == game.events.count("round_confirmed") == 1
    assert game.events.count("levy_verify_idle_miss") == int(during_read)
    assert "round_no_charge" not in game.events and not game.loop.unverified
    assert game.clicks == [(1876, 591), (1219, 333), (755, 861)] and not game.escapes


@pytest.mark.parametrize("case", ["disabled", "finish", "unknown", "weak", "charged", "wrench", "debit"])
def test_pending_join_never_clears_an_uncertain_order(case):
    page = Scene().star_map()
    if case == "unknown":
        page = Scene()
    elif case in {"weak", "charged", "finish"}:
        page = Scene().dispatch(selected=case != "weak")
        page.lines[(1848, 19, 1906, 50)] = "140" if case == "charged" else "170"
        assert LevyView(page).join_panel()
    elif case == "wrench":
        page.add("map_quick_repair", 122, 304, "tribute_loop")
    game = pending_join(page, points=(170, 170, 170, 140) if case == "debit" else (170,),
                        retry=case != "disabled")
    if case == "finish":
        game.runner.finish_requested = lambda: "levy_wait_departure" in game.events
    with pytest.raises(CycleError) as exc:
        game.loop.execute(game.runner)
    assert exc.value.code == "levy_not_departed" and game.loop.unverified
    assert game.events.count("round_submitted") == 1 and not game.escapes
    assert not {"round_confirmed", "round_no_charge", "auto_retry"}.intersection(game.events)
    assert game.clicks == [(1876, 591), (1219, 333), (755, 861)]
    assert ("levy_wait_departure" in game.events) == (case != "disabled")
    assert (game.now >= 60) == (case in {"unknown", "weak", "charged", "wrench"})


def test_joint_can_return_after_480_seconds_without_a_second_submission():
    game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war()),
                  ((1219, 333), Scene().dispatch()), ((755, 861), Scene().star_map(busy=True)),
                  points=(226, 199, 199), result_timeout=480, retry_forever=True)
    original_pause = game.pause
    idle = Scene().star_map()

    def delay_return(seconds):
        if "levy_departed" in game.events and game.now < 480:
            game.now += 480
        if game.now > 485:
            game.current = idle
        original_pause(seconds)

    game.pause = delay_return
    result = game.runner.run()
    assert (result.joint, result.ap) == (1, 199)
    assert game.events.count("levy_wait_return") == game.events.count("round_submitted") == 1
    assert game.events.count("levy_departed") == game.events.count("round_confirmed") == 1
    assert game.clicks == [(1876, 591), (1219, 333), (755, 861)]


@pytest.mark.parametrize("stop", ["disabled", "time", "finish", "disconnect"])
def test_extended_observation_never_replays_or_overrides_a_stop(stop):
    game = Replay(Scene().star_map(busy=True), points=(), result_timeout=60,
                  retry_forever=stop != "disabled", hours=62 / 3600 if stop == "time" else None,
                  total_rallies=None, strict_count=False)
    original_pause = game.pause

    def advance(seconds):
        if game.now < 60:
            game.now = 60
        elif stop == "finish":
            game.finish = True
        elif stop == "disconnect":
            game.current = GameDisconnected("offline")
        original_pause(seconds)

    game.pause = advance
    with pytest.raises(GameDisconnected if stop == "disconnect" else CycleError) as error:
        game.runner._settle("joint")
    if stop != "disconnect":
        assert error.value.code == "levy_unsettled"
    assert not game.clicks and "round_confirmed" not in game.events
    assert game.events.count("levy_wait_return") == int(stop != "disabled")
    assert game.events.count("round_submitted") == 1


def test_unstable_ap_never_dispatches_another_order():
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  points=(98, 95, 70, 42, 78, 49, 71, 30, 55), result_timeout=60)
    with pytest.raises(CycleError) as error:
        game.runner.run()
    assert error.value.code == "levy_ap_mismatch"
    assert game.events.count("round_submitted") == 1 and "round_confirmed" not in game.events
    assert "round_ap_resynced" not in game.events


def test_unconfirmed_repair_after_joint_preserves_charge_and_continues_solo():
    idle = Scene().star_map().add("map_quick_repair", 122, 304, "tribute_loop")
    feedback = Scene().star_map().add("map_quick_repair", 122, 304, "tribute_loop")
    feedback.quick_repair_toast = lambda: True
    game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war()),
                  ((1219, 333), Scene().dispatch()), ((755, 861), Scene().star_map(busy=True)),
                  ("idle", idle), ((145, 327), feedback), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(), total_rallies=2,
                  points=(114, 85, 75, 75), repair_after_rally=True)
    result = game.runner.run()
    assert (result.joint, result.solo, result.repairs, result.ap) == (1, 1, 0, 75) and not game.steps
    assert game.events.count("round_confirmed") == 2 and game.events.count("repair_unconfirmed") == 1
    assert game.clicks.count((145, 327)) == game.clicks.count((755, 861)) == 1


def test_waiting_for_busy_flagship_refreshes_ap_before_the_next_joint():
    game = Replay(Scene().star_map(busy=True), ("idle", Scene().star_map(star=True)),
                  ((1876, 591), Scene().war()), ((1219, 333), Scene().dispatch()),
                  ((755, 861), Scene().star_map(busy=True)), returned(),
                  points=(193, 163, 134, 134))
    result = game.runner.run()
    submission, = [r for r in game.records if r["event"] == "round_submitted"]
    assert submission["ap_before"] == 163 and result.joint == 1
    assert game.events.index("levy_busy") < game.events.index("levy_refresh_ap") < game.events.index("levy_star")
    assert result.resynced == 0 and not game.steps


@pytest.mark.parametrize("reads", [(134, 134), (134, 135), (134, 110, 110)])
def test_unexpected_joint_debit_rechecks_repairs_and_searches_afresh(reads):
    idle = Scene().star_map().add("map_quick_repair", 120, 300, "tribute_loop")
    game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war()),
                  ((1219, 333), Scene().dispatch()), ((755, 861), Scene().star_map(busy=True)),
                  ("idle", idle), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  points=(193, *reads, reads[-1] - 10, reads[-1] - 10), strict_count=False, repair_after_rally=True)
    game.loop.repair_fleet = lambda: True
    result = game.runner.run()
    assert (result.solo, result.joint, result.resynced, result.repairs) == (1, 0, 1, 1)
    assert game.clicks.count((755, 861)) == 1 and not game.steps
    assert game.events.count("round_ap_resynced") == 1 and "round_no_charge" not in game.events
    assert game.events.count("levy_check_charge") == len(reads) - 1
    assert [r["ap_before"] for r in game.records if r["event"] == "round_submitted"] == [193, reads[-1]]
    assert game.events.index("round_ap_resynced") < game.events.index("repair_done") < game.events.index("round_confirmed")


def test_bad_first_ap_sample_then_valid_debit_counts_once():
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(), points=(98, 56, 88, 88))
    result = game.runner.run()
    assert result.solo == 1 and result.resynced == 0
    assert game.events.count("levy_check_charge") == game.events.count("round_submitted") == 1


@pytest.mark.parametrize("limit", ["strict", "time", "finish"])
def test_ap_resync_respects_limits_without_refill_or_unearned_credit(limit):
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  points=(98, 4, 4, 4), strict_count=limit == "strict",
                  total_rallies=1 if limit == "strict" else None, hours=4/3600 if limit == "time" else None)
    if limit == "finish":
        def finish_on_check(key, **data):
            game.emit(key, **data)
            if key == "levy_check_charge":
                game.finish = True
        game.runner.emit = finish_on_check
    result = game.runner.run()
    assert result.reason == {"strict": "count_limit", "time": "time_limit", "finish": "requested"}[limit]
    assert result.rallies == result.refills == 0 and result.resynced == 1
    assert len(game.clicks) == 2


def test_disconnect_during_charge_recheck_is_not_swallowed(monkeypatch):
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(), points=(98, 41))
    def disconnect(**kwargs):
        raise GameDisconnected("offline")
    monkeypatch.setattr(game.runner, "_idle_after_return", disconnect)
    with pytest.raises(GameDisconnected):
        game.runner.run()
    assert game.events.count("round_submitted") == 1 and "round_ap_resynced" not in game.events


def reject_three_presses(monkeypatch, game, blocked):
    click = game.click
    attempts = []

    def interrupted(point):
        if point == blocked and len(attempts) < 3:
            attempts.append(point)
            raise RetryBeforeInput("no mouse-down")
        click(point)

    monkeypatch.setattr(game, "click", interrupted)
    return attempts


def test_three_rejected_flag_presses_return_to_map_then_join_once(monkeypatch):
    game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war()),
                  ((1219, 333), Scene().dispatch()), ((755, 861), Scene().star_map(busy=True)),
                  returned(), points=(193, 163, 163))
    attempts = reject_three_presses(monkeypatch, game, (1876, 591))
    assert game.runner.run().joint == 1
    assert attempts == [(1876, 591)] * 3 and game.events.count("levy_input_retry") == 1
    assert game.clicks.count((1876, 591)) == game.events.count("round_submitted") == 1


@pytest.mark.parametrize("stage", ["join", "ship", "confirm", "attack"])
def test_rejected_input_drops_the_old_target_and_only_sends_one_new_order(monkeypatch, stage):
    if stage == "attack":
        blocked = (1124, 713)
        navigation = [((1879, 673), Scene().star_map().target())]
    else:
        navigation = [((1876, 591), Scene().war())]
        if stage == "join":
            blocked = (1219, 333)
            navigation.append(((607, 36), Scene().star_map()))
        else:
            blocked = (748, 989) if stage == "ship" else (755, 861)
            navigation.extend([((1219, 333), Scene().dispatch(selected=stage != "ship")),
                               ("esc", Scene().star_map())])
    game = Replay(Scene().star_map(star=stage != "attack"), *navigation,
                  ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned())
    attempts = reject_three_presses(monkeypatch, game, blocked)
    assert game.runner.run().solo == 1 and len(attempts) == 3 and not game.steps
    assert game.escapes == (1 if stage in {"ship", "confirm"} else 0)
    assert game.events.count("round_submitted") == 1 and (755, 861) not in game.clicks


def test_mid_gesture_stop_is_not_retried_as_a_pre_press_rejection(monkeypatch):
    game = Replay(Scene().star_map(star=True))
    def mid_press(_):
        raise CycleError("input_interrupted")
    monkeypatch.setattr(game, "click", mid_press)
    with pytest.raises(CycleError, match="input_interrupted"):
        game.runner.run()
    assert game.events.count("levy_star") == 1 and "levy_input_retry" not in game.events


def test_verified_empty_return_triggers_new_search_without_counting_or_replaying():
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  points=(301, 301, 301, 291, 291))
    result = game.runner.run()
    assert result.solo == 1 and game.events.count("round_submitted") == 2 and not game.steps
    assert game.events.count("round_no_charge") == 1 and result.ap == 291
    assert game.events.count("round_confirmed") == 1


def test_late_debit_counted_once_without_retry():
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(), points=(98, 98, 88, 88))
    assert game.runner.run().solo == 1
    assert "levy_check_charge" in game.events and "round_no_charge" not in game.events
    assert game.clicks.count((1124, 713)) == 1


def test_unchanged_ap_but_uncertain_ship_does_not_trigger_another_sortie(monkeypatch):
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(), points=(98, 98))
    monkeypatch.setattr(game.runner, "_idle_after_return", lambda **kwargs: False)
    with pytest.raises(CycleError) as exc:
        game.runner.run()
    assert exc.value.code == "levy_ap_mismatch" and "round_no_charge" not in game.events


def test_uncharged_joint_with_regeneration_and_wrench_repairs_then_keeps_going():
    idle = Scene().star_map().add("map_quick_repair", 120, 300, "tribute_loop")
    assert idle.repair_view().button is not None
    game = Replay(Scene().star_map(star=True), ((1876, 591), Scene().war()),
                  ((1219, 333), Scene().dispatch()), ((755, 861), Scene().star_map(busy=True)),
                  ("idle", idle), ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  points=(185, 186, 186, 176, 176), repair_after_rally=True)
    game.loop.repair_fleet = lambda: True
    result = game.runner.run()
    assert (result.solo, result.joint, result.repairs) == (1, 0, 1)
    assert game.events.count("round_no_charge") == 1 and not game.steps


def test_stop_does_not_refill_or_leave_a_pending_order():
    game = Replay(Scene().star_map(star=True), points=(7, 7))
    game.finish = True
    assert game.runner.run().reason == "requested" and not game.clicks
    game = Replay(Scene().star_map(), points=(88, 88), total_rallies=None, strict_count=False,
                  hours=0.0005, levy=LevyOptions(solo=False))
    assert game.runner.run().reason == "time_limit" and not game.clicks


def test_cleanup_never_refills_recalls_or_chases_star():
    game = Replay(Scene().star_map(star=True),
                  ((1879, 673), Scene().star_map(star=True).target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  strict_count=False, points=(304, 304, 294))
    game.finish = True
    result = game.runner.run()
    assert result.cleanup == 1 and result.ap == 294 and result.joint == result.refills == 0
    game = Replay(Scene().star_map(), ((1879, 673), Scene().star_map().missing()),
                  strict_count=False, points=(304, 304), levy=LevyOptions(auto_recall=True))
    game.finish = True
    with pytest.raises(CycleError, match="levy_missing"):
        game.runner.run()
    assert game.clicks == [(1879, 673)]
