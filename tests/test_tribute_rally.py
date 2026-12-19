"""Replay real Tribute templates and fake the clock, never the Windows desktop."""
from __future__ import annotations

import json

import pytest

from foundation_assistant.event_actions import EventActions
from foundation_assistant.tribute_cycle import CycleError, CycleLoop, CycleOptions, CycleRunner, LiveCycleGame, TributeOptions
from foundation_assistant.tribute_loop import RallyTargetNotFound, Stop
from foundation_assistant.tribute_loop_vision import offset
from foundation_assistant.tribute_rally import TributeView, TributeWatch
from test_event_actions import setup
from test_levy import Replay, Scene, cli, recall_path
from test_tribute_loop_locales import EnglishRunReplay


def worker(io, *, options=None, finish=lambda: False, emit=None):
    cfg = options or CycleOptions("Captain", total_rallies=1, strict_count=True, repair_after_rally=False)
    loop = CycleLoop(io, emit or io.emit, cfg, clock=lambda: io.now)
    actions = EventActions(loop, loop.emit, lambda: loop.stopping() or loop.finishing)
    watch = TributeWatch(loop, actions)
    game = LiveCycleGame(loop, loop.emit, actions, watch)
    runner = CycleRunner(game, cfg, emit=loop.emit, finish_requested=finish, clock=loop.clock)
    loop.stopping = lambda: bool(runner._reason())
    return loop, runner, watch


@pytest.mark.parametrize("completion", ["repair_icon", "victory_mail"])
def test_english_without_first_ship_evidence_keeps_both_legacy_paths(completion):
    io = EnglishRunReplay(completion, custom=True)
    events = []
    loop, runner, watch = worker(io, emit=lambda name, **data: events.append((name, data)))
    result = loop.execute(runner)
    assert not watch.tracked and not loop.unverified
    assert result.rallies == result.refills == 1 and result.ap == 273
    assert io.actions.count("yellow-rally") == 1
    assert dict(events)["round_confirmed"]["completion"] == completion


def search():
    scene = Scene().add("search_header", 921, 338, "tribute_loop")
    x, y = scene.search_header().center
    scene.bgr[y+45:y+102, x+22:x+182] = 240
    scene.add("tribute_tab", x+66, y+55, "tribute_loop")
    scene.lines[offset((x, y), (-28, 222, 28, 279))] = "3"
    return scene.add("search_button", x-39, y+503, "tribute_loop")


def card():
    scene = Scene().star_map().add("target_title", 880, 353, "tribute_loop")
    scene.add("target_rally", 928, 694, "tribute_loop")
    title = scene.match("target_title", (800, 300, 1100, 420))
    scene.lines[offset(title.center, (-44, 17, 68, 51))] = "等級3"
    return scene


def navigation(panel):
    page, target = search(), card()
    assert page.search_button(3) and target.target_rally(3) and panel.setup_rally()
    return [(Scene().star_map().map_search(), page), (page.search_button(3), target),
            (target.target_rally(3), panel)]


def with_points(io, points, **options):
    loop, runner, watch = worker(io, **options)
    readings = iter(points)
    loop.read_action_points = lambda: (next(readings), 300)
    return loop, runner, watch


def active_options(*, retry_forever=False, **options):
    return CycleOptions("Captain", total_rallies=1, strict_count=True, repair_after_rally=False,
                        retry_forever=retry_forever, tribute=TributeOptions(**options))


@pytest.mark.parametrize("selected", [True, False])
def test_tribute_first_only_selects_if_needed_and_counts_after_ap(selected):
    panel = setup(selected=selected)
    steps = navigation(panel)
    if not selected:
        steps.append((TributeView(panel).dispatch_ship(), setup()))
    steps.extend([((755, 858), Scene().star_map(busy=True)), ("idle", Scene().star_map())])
    io = Replay(Scene().star_map(), *steps)
    loop, runner, _ = with_points(io, [300, 300, 270, 270], options=active_options(first_ship=True))
    result = loop.execute(runner)
    assert result.rallies == 1 and result.ap == 270 and not io.steps and not loop.unverified
    assert io.events.count("round_submitted") == io.events.count("tribute_departed") == 1
    assert io.events.index("tribute_check_ap") < io.events.index("round_confirmed")
    assert io.clicks.count((755, 858)) == 1
    assert next(r for r in io.records if r["event"] == "round_confirmed")["completion"] == "flagship_return"


def test_busy_first_waits_and_refreshes_ap_without_using_the_other_ships():
    io = Replay(Scene().star_map(busy=True), ("idle", Scene().star_map(selected=False)),
                ((56, 274), Scene().star_map()))
    _, _, watch = with_points(io, [260], options=active_options(first_ship=True))
    assert watch.prepare(290) and watch.before == 260 and watch.tracked
    assert io.clicks == [(56, 274)] and "levy_busy" in io.events


@pytest.mark.parametrize("busy", [True, False])
def test_post_profile_flicker_keeps_the_same_order_and_rechecks_charge(busy):
    home = Scene().star_map()
    io = Replay(home, *navigation(setup()), ((755, 858), Scene().star_map(busy=True)), ("idle", home))
    loop, runner, _ = worker(io, options=active_options(first_ship=True))
    reads = []

    def profile():
        reads.append(io.now)
        if len(reads) == 2:
            # After a verified return the first post-profile frame has a
            # moving badge or a missing green selection border.
            io.current = Scene().star_map(busy=busy, selected=busy)
            io.steps.extend([("idle", home), ("idle", Scene().star_map(selected=False)), ("idle", home)])
        return (300 if len(reads) == 1 else 270), 300

    loop.read_action_points = profile
    result = loop.execute(runner)
    assert result.rallies == 1 and result.ap == 270 and not loop.unverified
    assert io.clicks.count((755, 858)) == 1 and not io.steps
    assert len(reads) == 4 and reads[2] - reads[1] >= 2
    assert io.events.count("tribute_verify_return") == 1 and "auto_retry" not in io.events


@pytest.mark.parametrize("state", ["busy", "unselected", "changed_ap", "recovered", "uncharged",
                                    "delayed", "interrupted", "late_debit"])
def test_post_return_conflict_only_resolves_a_verified_charge(state):
    io = Replay(Scene().star_map())
    # The observed 10-level run consumed 28 net AP over almost four minutes.
    retry = state in ("delayed", "interrupted", "late_debit", "uncharged")
    readings = {"uncharged": [260], "changed_ap": [232, 202], "late_debit": [232, 202]}.get(state, [232, 232])
    loop, _, watch = with_points(io, readings, options=active_options(retry_forever=retry),
                                 finish=lambda: state == "interrupted" and io.now >= 258)
    assert watch.prepare(260)
    loop.emit("round_submitted")
    assert watch.observe(Scene().star_map(busy=True), 0) is None
    io.now = 230
    home = Scene().star_map()
    assert watch.observe(home, 0) is None
    io.now = 231
    assert watch.observe(home, 0) == "flagship_return"
    io.current = Scene().star_map(selected=state == "busy", busy=state == "busy")
    if state in ("changed_ap", "recovered", "uncharged"):
        io.steps.append(("idle", home))
    if state in ("delayed", "interrupted", "late_debit"):
        obscured = Scene()
        io.frame = lambda: obscured if io.now < 262 else home
    if state in ("recovered", "delayed"):
        receipt = watch.settle("flagship_return")
        assert receipt.ap == 232 and receipt.source == "flagship_return"
        assert not io.clicks and io.events.count("ap_read") == 2
        assert io.events.count("auto_retry") == (2 if state == "delayed" else 0)
        assert io.events.count("round_submitted") == 1
        return
    with pytest.raises(CycleError) as err:
        watch.settle("flagship_return")
    assert err.value.code == ("tribute_ap_uncertain" if state in ("changed_ap", "late_debit") else "unverified_completion")
    assert loop.unverified and not io.clicks
    if state == "interrupted":
        assert io.now == 258 and io.events.count("auto_retry") == 2
    elif state == "late_debit":
        assert io.events.count("auto_retry") == 2
    else:
        assert io.now <= 244 and "auto_retry" not in io.events
    assert "round_confirmed" not in io.events and "round_no_charge" not in io.events


def test_group_switch_and_retry_still_visible_red_card_not_gold_submission():
    steps = navigation(setup())
    red = steps[-1][0]
    io = Replay(Scene().star_map(group=True), ((79, 229), Scene().star_map()), *steps[:2],
                (red, card()), steps[-1], ((755, 858), Scene().star_map(busy=True)),
                ("idle", Scene().star_map()))
    loop, runner, _ = with_points(io, [300, 271, 271], options=active_options(first_ship=True))
    result = loop.execute(runner)
    assert result.rallies == 1 and not io.steps and "tribute_red_retry" in io.events
    assert io.clicks.count(red) == 2 and io.clicks.count((755, 858)) == 1


def test_no_return_no_mail_no_permission_to_repeat_an_order():
    io = Replay(Scene().star_map())
    loop, _, watch = worker(io, options=active_options(mail=False))
    assert watch.prepare(300)
    loop.emit("round_submitted")
    io.now = 179
    with pytest.raises(Stop, match="结算超时"):
        loop.wait_battle_end("Captain", 3, 0, 185, repair_already_visible=False, watch=watch)
    assert loop.unverified and not io.clicks


def test_english_first_is_recognized_by_the_visual_switch_not_the_fleet_text():
    scene = Scene().star_map()
    scene.bgr[410:461, 18:105] = 0
    assert TributeView(scene).ready()
    english = EnglishRunReplay().setup()
    english.bgr[921:1050, 670:830] = setup().bgr[921:1050, 670:830]
    io = Replay(scene)
    _, _, watch = worker(io, options=active_options(first_ship=True))
    assert watch.prepare(300)
    io.current = english
    assert watch.select() and not io.clicks
    assert watch.confirm(english, english.setup_rally()) == (780, 849)
    assert not watch.confirm(english, (920, 849))


def test_no_charge_waits_and_researches_same_batch_without_another_potion():
    steps = [*navigation(setup()), ((755, 858), Scene().star_map(busy=True)), ("idle", Scene().star_map()),
             *navigation(setup()), ((755, 858), Scene().star_map(busy=True)), ("idle", Scene().star_map())]
    io = Replay(Scene().star_map(), *steps)
    loop, runner, _ = with_points(io, [300, 300, 301, 301, 302, 272, 272])
    result = loop.execute(runner)
    assert not io.steps and result.rallies == 1 and result.ap == 272
    assert io.events.count("round_submitted") == 2 and io.events.count("round_no_charge") == 1
    assert io.events.count("batch_started") == 1 and not result.refills
    assert io.now >= 300 and "tribute_cooldown" in io.events and "tribute_refresh_ap" in io.events


def retained():
    panel = setup()
    panel.lines[(1848, 19, 1906, 50)] = "300"
    return panel


@pytest.mark.parametrize("late", [False, True])
def test_stuck_panel_is_closed_only_for_proven_no_charge_and_never_resubmitted(late):
    io = Replay(Scene().star_map(), *navigation(setup()), ((755, 858), retained()), ((460, 470), Scene().star_map()))
    loop, runner, _ = with_points(io, [300, 300, 270 if late else 300, 300], options=active_options(retry_minutes=None))
    with pytest.raises(CycleError) as err:
        loop.execute(runner)
    assert err.value.code == ("tribute_ap_uncertain" if late else "tribute_not_formed")
    assert loop.unverified == late and not runner.rallies and not io.steps
    assert io.clicks.count((755, 858)) == 1 and io.events.count("round_no_charge") == int(not late)


@pytest.mark.parametrize("wait,stop,retry", [(True, False, True), (False, False, True),
                                             (True, True, True), (True, False, False)])
def test_wait_extension_requires_actual_departure_and_no_stop(wait, stop, retry):
    io = Replay(Scene().star_map())
    loop, _, watch = worker(io, options=active_options(wait_return=wait, retry_forever=retry),
                            finish=lambda: stop and io.now >= 60)
    assert watch.prepare(300)
    busy, home = Scene().star_map(busy=True), Scene().star_map()
    obscured = Scene()
    io.frame = lambda: busy if io.now < 60 else obscured if io.now < 62 else home
    io.now = 59

    def observe():
        return loop.wait_battle_end("Captain", 3, 0, 60, repair_already_visible=False, watch=watch, emit=loop.emit)

    if retry and wait and not stop:
        assert observe() == "flagship_return" and "tribute_wait_return" in io.events
    else:
        with pytest.raises(Stop, match="结算超时"):
            observe()
    assert not io.clicks


def test_cancellation_delay_interruptible_and_no_extra_gold_on_f9():
    io = Replay(Scene().star_map(), *navigation(setup()), ((755, 858), Scene().star_map(busy=True)),
                ("idle", Scene().star_map()))
    loop, runner, _ = with_points(io, [300, 300, 300, 300, 299], finish=lambda: io.now >= 25)
    result = loop.execute(runner)
    assert result.reason == "requested" and not result.rallies and io.now < 27
    assert io.clicks.count((755, 858)) == 1 and io.events.count("round_no_charge") == 1


def test_f9_on_setup_never_clicks_the_gold_button():
    io = Replay(Scene().star_map(), *navigation(setup()), ((460, 470), Scene().star_map()))
    loop, runner, _ = with_points(io, [300, 290], finish=lambda: len(io.clicks) >= 3)
    result = loop.execute(runner)
    assert result.reason == "requested" and not result.rallies
    assert (755, 858) not in io.clicks and not io.steps and "round_submitted" not in io.events


def test_strict_count_reserves_charge_mismatch_without_confirming_or_replaying():
    io = Replay(Scene().star_map(), *navigation(setup()), ((755, 858), Scene().star_map(busy=True)),
                ("idle", Scene().star_map()))
    loop, runner, _ = with_points(io, [300, 241, 241, 241])
    result = loop.execute(runner)
    assert result.rallies == 0 and runner.resynced == 1 and result.reason == "count_limit"
    assert io.events.count("round_ap_resynced") == 1 and io.clicks.count((755, 858)) == 1


def test_recall_only_after_three_explicit_notices_not_silent_misses():
    home = Scene().star_map()
    io = Replay(home, *recall_path(chooser=True, count="2/2")[1:], ((753, 792), home))
    _, _, watch = worker(io, options=active_options(recall=True))
    for message in ["", "請前往更高級星系", "找不到征缴舰", "目前星系找不到目標", "目前星系找不到目標"]:
        assert watch.prepare(300)
        watch.inspect_search(Scene().star_map().missing(message))
        watch.missed()
        assert not io.clicks
    assert watch.prepare(300)
    watch.inspect_search(Scene().star_map().missing())
    watch.missed()
    assert not io.steps and watch.recalls == 1
    assert io.clicks.count((753, 792)) == 1 and not watch._recall_allowed()


def test_an_appearing_target_resets_explicit_miss_streak():
    io = Replay(Scene().star_map())
    _, _, watch = worker(io, options=active_options(recall=True))
    for attempt in range(4):
        assert watch.prepare(300)
        watch.inspect_search(Scene().star_map().missing())
        if attempt == 2:
            watch.inspect_search(card())
        watch.missed()
    assert watch.misses == 1 and not io.clicks


@pytest.mark.parametrize("ap", [271, 269, 275])
def test_pre_submission_retry_allows_only_passive_regeneration(ap):
    io = Replay(Scene().star_map())
    loop, runner, _ = with_points(io, [270, ap])
    calls = []

    def not_found(*args, **kwargs):
        calls.append(io.now)
        io.pause(24)
        raise RallyTargetNotFound("no target")

    loop.start = not_found
    runner.game.read_action_points()
    with pytest.raises(CycleError) as err:
        runner.game.rally(runner.options)
    assert err.value.code == ("target_not_ready" if ap == 271 else "setup_retry_ap_changed")
    assert len(calls) == (2 if ap == 271 else 1) and not io.clicks


def test_tribute_recovery_options_reach_cli_plan(capsys):
    cfg = TributeOptions(False, True, None, False, False, False, True)
    args = CycleOptions("Captain", tribute=cfg).arguments()
    assert cli(*args) == 0
    assert json.loads(capsys.readouterr().out)["tribute"] == vars(cfg)
    with pytest.raises(SystemExit):
        cli("--levy", "--tribute-first")
    with pytest.raises(SystemExit):
        cli("--captain", "Captain", "--tribute-retry-minutes", "0")
