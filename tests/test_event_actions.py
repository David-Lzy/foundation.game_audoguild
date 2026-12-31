"""Offline click replays for discovery, travel, fleet assistance and resumption."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from foundation_assistant.event_vision import EventView
from foundation_assistant.fleet_control import leave_joint_setup
from foundation_assistant.tribute_cycle import (
    CycleError, CycleLoop, CycleOptions, CycleRunner, LevyOptions, LiveCycleGame,
)
from foundation_assistant.tribute_loop import GameDisconnected, ObservationTimeout, Stop, TributeLoop, WrongSystem
from test_levy import Replay, Scene, cli, returned


def listing(*, end, levels=("170", "120", "120")):
    x, y = 800, 470
    scene = Scene().add("found_anchor", x+2, y-70).add("found_fleets", x+112, y-58)
    for i, level in enumerate(levels):
        left = x + 162*i + (47 if end else 0)
        scene.add("found_ship", left+14, y+3)
        scene.lines[(left+80, y+69, left+148, y+93)] = "Lv" + level
    if not end:
        scene.bgr[y:y+88, x+486:x+519] = 244
    return scene


def card(level=120, cost=30):
    scene = Scene().star_map().add("lead_title", 891, 393)
    scene.lines[(887, 427, 967, 455)] = f"等級{level}"
    scene.bgr[690:746, 800:1120] = (55, 64, 162)
    scene.add("target_rally", 928, 694, "tribute_loop")
    scene.lines[(961, 717, 992, 745)] = str(cost)
    return scene


def setup(*, wrong=False, selected=True, cost=30):
    scene = Scene().dispatch(selected=selected)
    scene.add("setup_title", 551, 214, "tribute_loop")
    scene.add("setup_rally", 719, 835, "tribute_loop")
    scene.lines[(754, 858, 786, 885)] = str(cost)
    if wrong:
        scene.add("wrong_system", 736, 317)
    return scene


def jump_page():
    scene = Scene().star_map().add("jump", 1260, 609).add("jump_empty", 1236, 557)
    scene.bgr[611:642, 1241:1256] = 235
    return scene


def deck():
    scene = Scene().add("deck_title", 924, 14).add("galaxy_back", 571, 16)
    scene.add("deck_first", 722, 83).add("deck_empty", 1075, 872).add("deck_fill", 1027, 977)
    scene.bgr[985:1007, 990:1017] = 235
    return scene


def test_only_full_stable_right_edge_and_verified_price():
    left = EventView(listing(end=False))
    assert not left.discoveries().at_end and not left.lowest(left.discoveries())
    short = listing(end=False)
    short.bgr[470:558, 1286:1319] = 0
    view = EventView(short)
    assert view.lowest(view.discoveries()) == (120, (1169, 514))
    right = EventView(listing(end=True))
    row = right.discoveries()
    assert row.at_end and right.lowest(row) == (120, (1216, 514))
    assert not EventView(listing(end=True, levels=("?", "120", "170"))).lowest(row)
    assert EventView(listing(end=True, levels=("190", "120", "170"))).lowest(row) == (120, (1054, 514))
    assert EventView(card()).lead_target(120) == (960, 718)
    assert not EventView(card()).lead_target(170)
    assert not EventView(card(cost=50)).lead_target(120)
    assert not EventView(setup(wrong=True)).lead_confirm()
    assert not EventView(setup(selected=False)).lead_confirm()
    assert not EventView(setup(cost=50)).lead_confirm()
    assert EventView(setup()).lead_confirm() == (755, 858)
    assert EventView(jump_page()).jump() == (1295, 626)
    assert EventView(Scene().star_map().add("jump", 1260, 609)).jump() is None


@pytest.mark.parametrize("jump", ["no", "before", "after", "delayed"])
def test_full_lead_replay_with_or_without_wrong_system(jump):
    steps = []
    if jump != "no":
        if jump == "after":
            steps.append(((755, 858), setup(wrong=True)))
        if jump == "delayed":
            # Actual button-down animation: title and slot remain visible,
            # then the button returns before the rejection text fades in.
            pressed = setup()
            pressed.bgr[832:890, 710:810] = 0
            assert not EventView(pressed).lead_setup()
            steps.extend([((755, 858), pressed), ("idle", setup()), ("idle", setup(wrong=True))])
        orbit = Scene().star_map().add("lead_badge", 932, 447)
        orbit.lines[(932, 528, 995, 562)] = "120"
        steps.extend([((460, 470), orbit), ((1279, 670), jump_page()),
                      ((1295, 626), Scene().star_map(busy=True)), ("idle", orbit),
                      ((959, 495), card()), ((960, 718), setup())])
    game = Replay(Scene().star_map().add("events", 1854, 179),
                  ((1879, 204), Scene().add("flow_tab", 600, 80)),
                  ((657, 96), listing(end=False)), ((1216, 514), card()),
                  ((960, 718), setup(wrong=jump == "before")), *steps,
                  ((755, 858), Scene().star_map(busy=True)), returned(),
                  points=(80, 50, 50) if jump == "no" else (80, 80, 50, 50),
                  levy=LevyOptions(lead_per_hour=1))
    drags = []

    def swipe(start, end):
        drags.append((start, end))
        game.current = listing(end=True)

    game.drag = swipe
    result = game.runner.run()
    assert drags == [((1289, 525), (826, 525))] * 2
    assert not game.steps and (result.led, result.joint, result.solo, result.ap) == (1, 0, 0, 50)
    assert game.events.count("jump_arrived") == int(jump != "no")
    assert game.events.count("round_submitted") == len(game.runner.lead_times) == 1
    assert "lead_cooldown" not in game.events
    assert game.clicks.count((755, 858)) == (2 if jump in ("after", "delayed") else 1)
    travel = [e for e in game.events if e.startswith("jump_") or e == "round_submitted"]
    expected = [] if jump == "no" else ["jump_required", "jump_sent", "jump_departed", "jump_arrived"]
    assert travel == expected + ["round_submitted"]


def test_lead_tracks_slow_drift_but_rejects_fast_pan(monkeypatch):
    # The red target card follows a moving ship, unlike the gold setup.
    game = Replay(Scene().star_map(), ((962, 718), setup()),
                  ((755, 858), Scene().star_map(busy=True)), levy=LevyOptions(lead_per_hour=2))
    speed = 400
    def drifting_target(self, level):
        x = 960 + round(game.now * speed)
        return (x, 718) if x < 1700 else None

    monkeypatch.setattr(EventView, "lead_target", drifting_target)
    with pytest.raises(ObservationTimeout):
        game.runner._lead_once(140)
    assert not game.clicks and not game.runner.lead_times
    speed = 40
    game.now = 0
    assert game.runner._lead_once(140)
    assert game.clicks == [(962, 718), (755, 858)]
    assert len(game.runner.lead_times) == 1


def test_camera_moves_after_red_navigation_rechecks_card_not_gold():
    game = Replay(card(), ((960, 718), card()), ((960, 718), setup()),
                  ((755, 858), Scene().star_map(busy=True)), levy=LevyOptions(lead_per_hour=1))
    assert game.runner._lead_once(120)
    assert not game.steps and game.clicks == [(960, 718), (960, 718), (755, 858)]
    assert len(game.runner.lead_times) == 1


@pytest.mark.parametrize("next_view", [Scene, lambda: card(level=170), lambda: card(cost=50)])
def test_red_navigation_does_not_retry_on_an_unknown_or_changed_target(next_view):
    game = Replay(card(), ((960, 718), next_view()), levy=LevyOptions(lead_per_hour=1))
    with pytest.raises(ObservationTimeout):
        game.runner._lead_once(120)
    assert game.clicks == [(960, 718)] and not game.runner.lead_times


def test_lead_hourly_budget_expires_in_rolling_order_and_does_not_block_solo():
    game = Replay(Scene().star_map().add("events", 1854, 179),
                  ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  levy=LevyOptions(lead_per_hour=2))
    game.runner.lead_times.extend((-10, 0))
    game.now = 3589
    assert not game.runner._lead_due()
    game.now = 3590
    assert game.runner._lead_due()
    assert list(game.runner.lead_times) == [0]
    game.now = 0
    game.runner.lead_times.append(0)
    assert game.runner.run().solo == 1 and "lead_search" not in game.events


def test_star_before_active_lead():
    game = Replay(Scene().star_map(star=True).add("events", 1854, 179),
                  ((1876, 591), Scene().war()), ((1219, 333), Scene().dispatch()),
                  ((755, 861), Scene().star_map(busy=True)), returned(),
                  levy=LevyOptions(lead_per_hour=3), points=(97, 67, 67))
    assert game.runner.run().joint == 1 and "lead_search" not in game.events


def test_failed_lead_solos_during_custom_cooldown_then_attempts_a_fresh_lead():
    home = Scene().star_map().add("events", 1854, 179)
    lead = [((1879, 204), listing(end=True)), ((1216, 514), card()), ((960, 718), setup()),
            ((755, 858), Scene().star_map(busy=True)), ("idle", home)]
    game = Replay(home, *lead, ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), ("idle", home), *lead,
                  levy=LevyOptions(lead_per_hour=2, lead_retry_minutes=2), total_rallies=2,
                  points=(110, 111, 111, 101, 71, 71))
    game.drag = lambda *_: None  # The list is already at its right edge.
    runner = game.runner

    def advance_after_solo(event, **fields):
        game.emit(event, **fields)
        if event == "lead_cooldown":
            assert fields["minutes"] == 2 and runner.retry_lead == game.now + 120
        if event == "round_confirmed" and fields["completion"] == "levy_solo":
            assert game.now < runner.retry_lead
            game.now = runner.retry_lead - 0.01
            assert not runner._lead_due()
            game.now = runner.retry_lead
            assert runner._lead_due()

    runner.emit = advance_after_solo
    result = runner.run()
    assert (result.led, result.solo, result.rallies) == (1, 1, 2)
    assert [r["activity"] for r in game.records if r["event"] == "round_submitted"] == ["lead", "solo", "lead"]
    assert game.events.count("round_no_charge") == game.events.count("lead_cooldown") == 1
    assert game.clicks.count((1879, 204)) == game.clicks.count((755, 858)) == 2 and not game.steps


def test_default_lead_cooldown_preserves_stars_and_hourly_limit_after_no_charge():
    # First ship returned with 40 -> 41 -> 41 AP in the live cancellation.
    game = Replay(Scene().star_map(busy=True), ("idle", Scene().star_map(star=True)),
                  ((1876, 591), Scene().war()), ((1219, 333), Scene().dispatch()),
                  ((755, 861), Scene().star_map(busy=True)), returned(),
                  points=(41, 41, 41, 11, 11), levy=LevyOptions(lead_per_hour=1))
    runner = game.runner
    runner.ap = 40
    runner.lead_times.append(0)
    runner._settle("lead")
    assert runner.retry_lead == game.now + 1800 and runner.led == 0
    assert game.records[-1] == dict(event="lead_cooldown", minutes=30, solo=True, priority=True)
    due = runner.retry_lead
    assert runner.run(resume=True).joint == 1 and runner.retry_lead == due
    assert list(runner.lead_times) == [0]  # A real submission still uses a rolling hourly slot.
    assert game.now < due and "lead_search" not in game.events and not game.steps


def test_lead_only_during_cooldown_honors_deadline_without_enabling_solo():
    game = Replay(Scene().star_map(busy=True), returned(), points=(100, 100, 100, 100),
                  hours=0.002, total_rallies=None, strict_count=False,
                  levy=LevyOptions(lead_per_hour=3, solo=False, priority=False))
    game.runner.ap = 100
    game.runner._settle("lead")
    result = game.runner.run(resume=True)
    assert result.reason == "time_limit" and result.rallies == 0
    assert game.now < 10 and not game.clicks and game.events.count("lead_cooldown") == 1


@pytest.mark.parametrize("points, outcome", [((100, 70), "round_confirmed"), ((100, 81, 81), "round_ap_resynced")])
def test_late_lead_debit_or_ap_discrepancy_is_not_a_verified_cancellation(points, outcome):
    game = Replay(Scene().star_map(busy=True), returned(), points=points, levy=LevyOptions(lead_per_hour=3))
    game.runner.ap = 100
    game.runner._settle("lead")
    assert outcome in game.events and "lead_cooldown" not in game.events


def test_deploy_only_prompted_first_slot_then_back_and_resume():
    game = Replay(Scene().star_map().add("deploy_prompt", 104, 417),
                  ((57, 431), deck()), ((1077, 994), deck()), ((605, 35), Scene().star_map()),
                  ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned())
    assert game.runner.run().solo == 1 and "fleet_filled" in game.events
    assert not game.steps
    busy = Replay(Scene().star_map(busy=True).add("deploy_prompt", 104, 417))
    assert not busy.runner.actions.deploy() and not busy.clicks
    full = deck()
    full.bgr[872:911, 1075:1113] = 0
    assert EventView(full).fill_fleet() is None
    other = deck()
    other.bgr[83:114, 722:796] = 0
    assert EventView(other).fill_fleet() is None


@pytest.mark.parametrize("caption,expected", [
    ("活動", (1878, 262)), ("活动", (1878, 262)), ("活動禮包", None),
    ("禮包", None), ("第二賽季", None), ("活動活動", None),
])
def test_new_event_art_requires_unique_exact_right_column_caption(caption, expected):
    label = SimpleNamespace(text=caption, confidence=.954, box=((70, 197), (107, 197), (107, 221), (70, 221)))
    scene = Scene().star_map()
    scene.reader = SimpleNamespace(read=lambda *a, **k: [label])
    assert EventView(scene).activities() == expected
    scene.reader = SimpleNamespace(read=lambda *a, **k: [label, label])
    assert EventView(scene).activities() is None


@pytest.mark.parametrize("state", ["off_column", "oversized", "busy", "not_selected", "no_map"])
def test_event_caption_alone_cannot_override_position_or_fleet_guards(state):
    scene = Scene()
    if state != "no_map":
        scene.star_map(busy=state == "busy", selected=state != "not_selected")
    left, right = {"off_column": (10, 47), "oversized": (53, 126)}.get(state, (70, 107))
    label = SimpleNamespace(text="活動", confidence=.96, box=((left, 197), (right, 221)))
    scene.reader = SimpleNamespace(read=lambda *a, **k: [label])
    assert EventView(scene).activities() is None


def test_no_active_list_falls_back_to_solo_without_an_order_or_quota_use():
    empty = Scene().add("flow_tab", 600, 80).add("galaxy_back", 571, 16)
    game = Replay(Scene().star_map().add("events", 1854, 179),
                  ((1879, 204), empty), ((657, 96), empty), ((605, 35), Scene().star_map()),
                  ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  levy=LevyOptions(lead_per_hour=1))
    assert game.runner.run().solo == 1
    assert not game.runner.lead_times and game.events.count("lead_unavailable") == 1
    assert "lead_cooldown" not in game.events and game.runner.retry_lead <= 60 + game.now
    assert game.events.count("round_submitted") == 1 and not game.steps


def test_no_jump_on_ambiguous_banner_or_unconfirmed_departure():
    game = Replay(setup(wrong=True), ((460, 470), Scene().star_map()),
                  ((1280, 538), jump_page()), ((1295, 626), Scene().star_map()))
    with pytest.raises(ObservationTimeout):
        game.runner.actions.jump(120, (960, 718), timeout=4)
    assert game.events == ["jump_required", "jump_sent"] and game.loop.unverified and not game.steps
    assert not EventView(setup()).wrong_system()


def retained_lead(ap="298"):
    screen = setup()
    screen.add("ap_icon", 1830, 22)
    screen.lines[(1848, 19, 1906, 50)] = ap
    return screen


def test_open_lead_two_digit_ap_icon_shifted_right():
    screen = setup().add("ap_icon", 1840, 22)
    screen.lines[(1848, 19, 1906, 50)] = "38"
    assert EventView(screen).open_lead_ap() == 38


def test_missing_gold_alone_does_not_mean_a_cross_system_rejection():
    game = Replay(Scene(), ("idle", Scene().star_map(busy=True)))
    assert not game.loop.rally_rejected_for_system()
    assert not game.steps and not game.clicks
    game = Replay(Scene().add("wrong_system", 736, 329))
    assert not game.loop.rally_rejected_for_system()
    assert not game.clicks


def test_still_open_lead_requires_proof_of_no_debit_and_continues_from_map():
    game = Replay(retained_lead(), ((460, 470), Scene().star_map()),
                  ((1879, 673), Scene().star_map().target()),
                  ((1124, 713), Scene().star_map(busy=True)), returned(),
                  points=(298, 298, 298, 298, 288, 288), levy=LevyOptions(lead_per_hour=10), retry_forever=True)
    r = game.runner
    r.ap = 296
    r.ap_checked = -240
    r.lead_times.extend([-220, 0])
    r._settle("lead")
    assert r.ap == 298 and r.led == 0 and list(r.lead_times) == [-220]
    assert game.clicks == [(460, 470)] and game.events.count("ap_read") == 3
    assert game.events.count("round_no_charge") == game.events.count("lead_cooldown") == 1
    assert r.retry_lead == game.now + 1800
    assert r.run(resume=True).solo == 1 and not game.steps
    assert game.events.count("round_confirmed") == 1


@pytest.mark.parametrize("ap,retry", [("266", True), ("?", True), ("350", True), ("296", False)])
def test_ambiguous_or_charged_lead_never_clicks(ap, retry):
    game = Replay(retained_lead(ap), retry_forever=retry)
    game.runner.ap = 296
    game.runner.lead_times.append(0)
    with pytest.raises(CycleError) as exc:
        game.runner._settle("lead")
    assert exc.value.code == "levy_not_departed" and not game.clicks
    assert game.runner.lead_times and not {"round_no_charge", "lead_cooldown"}.intersection(game.events)


@pytest.mark.parametrize("busy,points", [(True, ()), (False, (296, 266))])
def test_dismissed_lead_late_departure_or_debit_never_starts_another(busy, points):
    game = Replay(retained_lead("296"), ((460, 470), Scene().star_map(busy=busy)), points=points,
                  retry_forever=True)
    game.runner.ap = 296
    game.runner.lead_times.append(0)
    with pytest.raises(CycleError) as exc:
        game.runner._settle("lead")
    assert exc.value.code == "levy_not_departed"
    assert game.clicks == [(460, 470)] and game.runner.lead_times
    assert not {"round_confirmed", "round_no_charge"}.intersection(game.events)


def test_tribute_jump_rechecks_ap_and_researches_only_once():
    calls = []
    def start(level, **kwargs):
        calls.append((level, kwargs["check_jump"]))
        if len(calls) == 1:
            raise WrongSystem((960, 718))
        return 42

    loop = SimpleNamespace(start=start, wait=lambda *a: SimpleNamespace(button=None),
                           read_action_points=lambda: (99, 300), wait_battle_end=lambda *a, **kw: "repair_icon")
    actions = SimpleNamespace(jump=lambda level, point, **kw: level == 3 and kw["tribute"] and point == (960, 718))
    game = LiveCycleGame(loop, lambda *a, **kw: None, actions)
    game.last_ap = (99, 300)
    options = CycleOptions("Test", tribute_jump=True, auto_deploy=False)
    assert game.rally(options) == "repair_icon" and calls == [(3, True), (3, True)]
    calls.clear()
    game.last_ap = (129, 300)
    with pytest.raises(CycleError, match="AP:"):
        game.rally(options)
    assert len(calls) == 1


@pytest.mark.parametrize("misses", [1, 6])
def test_recovery_reopens_only_a_known_page_and_preserves_batch_budget(misses):
    replay = Replay(Scene().star_map(), ((605, 35), Scene().star_map()))
    options = CycleOptions("Test", batch_size=2, total_rallies=2, strict_count=True, repair_after_rally=False,
                           retry_forever=True)
    loop = CycleLoop(replay, replay.emit, options, clock=lambda: replay.now)
    points = iter([300, 270] + [270] * misses + [240, 240])
    calls = []

    def rally(_):
        calls.append(replay.now)
        if len(calls) == 2:
            replay.current = deck()
        if 2 <= len(calls) <= 1 + misses:
            raise ObservationTimeout("navigation")
        return "repair_icon"

    runner = CycleRunner(SimpleNamespace(read_action_points=lambda: (next(points), 300), rally=rally),
                         options, emit=loop.emit, finish_requested=lambda: False, clock=loop.clock)
    result = loop.execute(runner)
    assert (result.rallies, result.batches, result.refills) == (2, 1, 0)
    assert len(calls) == misses + 2 and result.elapsed_seconds >= 2 and replay.clicks == [(605, 35)]
    assert replay.events.count("auto_retry") == replay.events.count("retry_resumed") == misses
    assert [r["delay"] for r in replay.records if r["event"] == "auto_retry"] == [2, 4, 8, 15, 15, 15][:misses]


def test_recovery_unknown_screen_passive_wait_and_deadline():
    replay = Replay(Scene())
    loop = CycleLoop(replay, replay.emit, CycleOptions("Test", retry_forever=True), clock=lambda: replay.now)
    loop.stopping = lambda: replay.now >= 30
    with pytest.raises(ObservationTimeout):
        loop.recover(ObservationTimeout("unknown"))
    assert [r["delay"] for r in replay.records] == [2, 4, 8, 15, 15]
    assert replay.now == 30 and not replay.clicks


@pytest.mark.parametrize("startup", [True, False])
def test_stale_join_recovery_resumes_only_from_map(startup):
    stale = Scene().dispatch(timer="00:46")
    stale.bgr[5:69, 1730:1904] = 0
    replay = Replay(stale, ("esc", Scene().star_map()))
    cfg = CycleOptions("", levy=LevyOptions(), retry_forever=True)
    loop = CycleLoop(replay, replay.emit, cfg, clock=lambda: replay.now)
    if startup:
        runner = SimpleNamespace(_reason=lambda: "", run=lambda resume: not resume and replay.frame().map_search())
        assert loop.execute(runner)
    else:
        loop.recover(ObservationTimeout("navigation"))
        assert replay.events == ["auto_retry", "levy_join_escape", "retry_resumed"]
        assert replay.records[0]["observation"] == "navigation"
    assert replay.escapes == 1 and not replay.steps and not replay.clicks
    assert "round_submitted" not in replay.events and replay.frame().repair_view()


@pytest.mark.parametrize("next_page", ["unknown", "map", "list"])
def test_joint_panel_must_still_be_present_for_esc(next_page):
    target = {"unknown": Scene(), "map": Scene().star_map(), "list": Scene().war()}[next_page]
    replay = Replay(Scene().dispatch(), ("idle", target))
    if next_page == "unknown":
        with pytest.raises(ObservationTimeout):
            leave_joint_setup(replay.loop, replay.emit)
    else:
        if next_page == "list":
            replay.steps.append(((607, 36), Scene().star_map()))
        leave_joint_setup(replay.loop, replay.emit)
        assert replay.frame().repair_view()
    assert replay.escapes == 0 and not replay.steps


def test_esc_does_not_repeat_if_the_next_screen_is_unknown():
    replay = Replay(Scene().dispatch(), ("esc", Scene()))
    with pytest.raises(ObservationTimeout):
        leave_joint_setup(replay.loop, replay.emit)
    assert replay.escapes == 1 and not replay.clicks and replay.events == ["levy_join_escape"]


@pytest.mark.parametrize("page", [Scene, setup, lambda: Scene().dispatch(recall=True),
                                  lambda: Scene().star_map().dispatch()])
def test_never_press_esc_on_other_pages(page):
    replay = Replay(page())
    assert not EventView(replay.frame()).join_panel()
    if not replay.frame().repair_view():
        with pytest.raises(ObservationTimeout):
            leave_joint_setup(replay.loop, replay.emit)
    assert not replay.escapes and not replay.clicks


def test_pending_join_is_observed_without_esc_even_during_read_recovery():
    replay = Replay(Scene().dispatch())
    cfg = CycleOptions("", levy=LevyOptions(), retry_forever=True)
    loop = CycleLoop(replay, replay.emit, cfg, clock=lambda: replay.now)
    loop.emit("round_submitted")
    loop.stopping = lambda: replay.now >= 5
    with pytest.raises(Stop):
        leave_joint_setup(loop, replay.emit)
    with pytest.raises(ObservationTimeout):
        loop.recover(ObservationTimeout("profile"), reading_only=True)
    assert loop.unverified and not replay.escapes and not replay.clicks


def test_unsettled_read_retries_only_the_read_not_the_action(monkeypatch):
    replay = Replay(Scene().star_map())
    loop = CycleLoop(replay, replay.emit, CycleOptions("Test", retry_forever=True), clock=lambda: replay.now)
    checks = iter([None, None, (82, 300)])

    def read(_self):
        result = next(checks)
        if result is None:
            raise ObservationTimeout("profile")
        return result

    monkeypatch.setattr(TributeLoop, "read_action_points", read)
    loop.emit("round_submitted")
    assert loop.read_action_points() == (82, 300)
    assert loop.unverified and replay.events.count("auto_retry") == 2 and not replay.clicks
    loop.emit("round_confirmed")
    assert not loop.unverified and loop.failures == 0


@pytest.mark.parametrize("state", ["off", "order", "finishing", "disconnect", "stopped", "closed"])
def test_recovery_never_replays_unsafe_or_disabled_actions(state):
    replay = Replay(Scene().star_map())
    loop = CycleLoop(replay, replay.emit, CycleOptions("Test", retry_forever=state != "off"))
    exc = {"disconnect": GameDisconnected("offline"), "stopped": Stop("F8"),
           "closed": CycleError("owner_closed")}.get(state, ObservationTimeout("bad"))
    if state in {"order", "finishing"}:
        loop.emit("finishing" if state == "finishing" else "round_submitted")
    with pytest.raises(type(exc)):
        loop.recover(exc)
    assert "auto_retry" not in replay.events and not replay.clicks


def test_lead_only_cli_and_defaults(capsys):
    cfg = CycleOptions("", levy=LevyOptions(solo=False, priority=False, lead_per_hour=4, lead_retry_minutes=17),
                       retry_forever=False, auto_deploy=False)
    assert cli(*cfg.arguments()) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["lead_per_hour"] == 4 and not any(plan[x] for x in ("solo", "priority", "auto_deploy", "retry_forever"))
    assert plan["lead_retry_minutes"] == 17
    assert cli("--levy") == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["lead_per_hour"] == 0 and plan["auto_deploy"] and not plan["retry_forever"]
    assert plan["lead_retry_minutes"] == 30
    for invalid in (-1, 61, True):
        with pytest.raises(CycleError):
            LevyOptions(lead_per_hour=invalid)
    for invalid in (0, -1, 1441, True, 1.5):
        with pytest.raises(CycleError, match="invalid_lead_retry_minutes"):
            LevyOptions(lead_per_hour=1, lead_retry_minutes=invalid)
    for flags in (("--captain", "Test", "--lead-retry-minutes", "15"), ("--levy", "--lead-retry-minutes", "15"),
                  ("--levy", "--lead-per-hour", "2", "--lead-retry-minutes", "0")):
        with pytest.raises(SystemExit, match="2"):
            cli(*flags)


@pytest.mark.parametrize("activity", [("--captain", "Test"), ("--levy",)])
def test_indefinite_retry_requires_explicit_opt_in(activity, capsys):
    for flags, expected in [((), False), (("--retry-forever",), True), (("--no-retry-forever",), False)]:
        assert cli(*activity, *flags) == 0
        assert json.loads(capsys.readouterr().out)["retry_forever"] is expected
    with pytest.raises(SystemExit, match="2"):
        cli(*activity, "--retry-forever", "--no-retry-forever")
