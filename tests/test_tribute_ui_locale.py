from __future__ import annotations

import pytest

from foundation_assistant import tribute_ui as ui
from foundation_assistant.launcher_locale import ENGLISH, SIMPLIFIED, TRADITIONAL, launcher_language


@pytest.mark.parametrize(("display", "expected"), [
    ("zh-CN", SIMPLIFIED), ("zh-SG", SIMPLIFIED), ("zh-Hans", SIMPLIFIED),
    ("zh-Hans-HK", SIMPLIFIED), ("zh_CN", SIMPLIFIED),
    ("zh-TW", TRADITIONAL), ("zh-HK", TRADITIONAL), ("zh-MO", TRADITIONAL),
    ("zh-Hant", TRADITIONAL), ("zh-Hant-CN", TRADITIONAL),
    ("en-US", ENGLISH), ("fr-FR", ENGLISH), ("ja-JP", ENGLISH), (None, ENGLISH),
])
def test_only_windows_chinese_display_languages_default_to_chinese(display, expected):
    assert launcher_language(display) == expected


@pytest.fixture(scope="module")
def tk_root():
    try:
        window = ui.tk.Tk()
    except ui.tk.TclError as exc:
        pytest.skip(f"Tk desktop unavailable: {exc}")
    window.withdraw()
    try:
        yield window
    finally:
        window.destroy()


@pytest.fixture
def root(tk_root):
    # Reuse Tcl/Tk so creating five views does not reload the Tk scripts.
    window = ui.tk.Toplevel(tk_root)
    window.withdraw()
    try:
        yield window
    finally:
        window.destroy()


@pytest.mark.parametrize(("display", "language", "selection", "start"), [
    ("zh-CN", SIMPLIFIED, "简体中文", "开始运行"),
    ("zh-TW", TRADITIONAL, "繁體中文", "開始執行"),
    ("de-DE", ENGLISH, "English", "Start"),
])
def test_new_launcher_applies_default_selection_to_widgets(monkeypatch, root, display, language, selection, start):
    monkeypatch.setattr(ui, "windows_display_language", lambda: display)
    app = ui.TributeUI(root, captain="Test captain")
    assert app.lang == language
    assert tuple(app.lang_box["values"]) == ("简体中文", "繁體中文", "English")
    assert app.lang_box.get() == selection and app.run_button["text"] == start


def test_dropdown_translates_existing_status_and_log_without_changing_parameters(monkeypatch, root):
    monkeypatch.setattr(ui, "windows_display_language", lambda: "zh-CN")
    app = ui.TributeUI(root, captain="Test captain")
    app.mode.set("count")
    app.total_rallies.set("30")
    app.validate()
    app.events = [{"event": "detail", "detail": "游戏窗口已确认。"}, {"event": "round_confirmed", "rallies": 2}]
    app.lang_box.current(1)
    app._language()
    assert root.title() == "貢品船循環"
    assert "30 次" in app.status_text["text"]
    assert "遊戲視窗已確認。" in app.log.get("1.0", "end")
    assert "累計 2 次" in app.log.get("1.0", "end")
    assert app.events[0]["detail"] == "游戏窗口已确认。"
    app.lang_box.current(2)
    app._language()
    assert app.run_button["text"] == "Start"
    app.lang_box.current(0)
    app._language()
    assert app.run_button["text"] == "开始运行"
    assert app._settings().total_rallies == 30 and app.captain.get() == "Test captain"


def test_english_launch_flag_overrides_windows_display_language(monkeypatch, root):
    monkeypatch.setattr(ui, "windows_display_language", lambda: pytest.fail("explicit English should bypass detection"))
    app = ui.TributeUI(root, english=True)
    assert app.lang_box.get() == "English"


def test_hunt_retry_check_interval_preview_and_worker_arguments(root):
    app = ui.TributeUI(root, captain="Test captain", english=True)
    assert app.hunt_check["text"] == "Retry unreadable Hunt list"
    assert app.hunt_retry.get() and app.hunt_interval.get() == "5"
    assert not app.hunt_spin.instate(["disabled"])

    app.hunt_interval.set("2")
    args = app._settings().arguments()
    assert args[args.index("--hunt-retry-minutes") + 1] == "2"
    app.validate()
    assert "every 2 min" in app.status_text["text"]
    app.lang_box.current(1)
    app._language()
    assert "巡獵列表" in app.hunt_check["text"] and "2 分鐘" in app.status_text["text"]

    app.hunt_check.invoke()
    assert app.hunt_spin.instate(["disabled"])
    assert "--no-hunt-retry" in app._settings().arguments()
    app.validate()
    assert "不再重查" in app.status_text["text"]
    app.running = True
    app._run_controls()
    assert app.hunt_check.instate(["disabled"])
    app.running = False
    app._run_controls()
    assert not app.hunt_check.instate(["disabled"]) and app.hunt_spin.instate(["disabled"])


@pytest.mark.parametrize("index", [0, 1, 2])
def test_tribute_recovery_dialog_and_worker_arguments(root, index):
    app = ui.TributeUI(root, captain="Test captain", english=True)
    app.lang_box.current(index)
    app._language()
    app.rally_options.invoke()
    dialog = next(w for w in root.winfo_children() if isinstance(w, ui.tk.Toplevel))
    assert dialog.title() == ui.tr(app.lang, "tribute_controls").rstrip("…")
    panel = dialog.winfo_children()[0]

    def control(row, column=0):
        return panel.grid_slaves(row=row, column=column)[0]

    spin = control(2, 1).grid_slaves(row=0, column=1)[0]
    apply = control(9).grid_slaves(row=0, column=1)[0]
    assert spin.get() == "5" and not control(6).instate(["selected"])
    control(2).invoke()
    assert spin.instate(["disabled"])
    control(2).invoke()
    control(1).invoke()
    control(5).invoke()
    control(6).invoke()
    spin.set("0")
    apply.invoke()
    assert control(8)["text"] and app.tribute_options == ui.TributeOptions()
    spin.set("7")
    apply.invoke()
    assert not dialog.winfo_exists() and app.hunt_check.instate(["disabled"])
    args = app._settings().arguments()
    assert args[args.index("--tribute-retry-minutes") + 1] == "7"
    assert {"--tribute-first", "--no-tribute-mail", "--tribute-recall"}.issubset(args)
    app.activity.set("levy")
    assert not any("tribute-" in arg for arg in app._settings().arguments())
    app.activity.set("tribute")
    assert app._settings().arguments() == args
    app.running = True
    app._run_controls()
    assert app.rally_options.instate(["disabled"])


def test_levy_ui_preserves_tribute_and_only_passes_active_options(root):
    app = ui.TributeUI(root, captain="Test captain", english=True)
    saved = app._settings()
    app.activity.set("levy")
    assert not hasattr(app, "recall_spin") and "2 per 20 min" in app.recall_check["text"]
    assert app._settings().levy == ui.LevyOptions()
    assert "--auto-recall" not in app._settings().arguments()
    app.recall_check.invoke()
    app.levy_refill.set(False)
    app.validate()
    assert "auto recall: on" in app.status_text["text"]
    assert "--auto-recall" in app._settings().arguments()
    for index, title in enumerate(("征缴活动", "徵繳活動", "Levy event")):
        app.lang_box.current(index)
        app._language()
        assert root.title() == title
        assert app._settings().levy == ui.LevyOptions(auto_refill=False, auto_recall=True)
        assert "20" in app.recall_check["text"]
        assert "3" in app.recall_check["text"]
        assert "2/3" in app._event_text(dict(event="levy_search_retry", timeouts=2, threshold=3, delay=4))
        assert "900" in app._event_text(dict(event="levy_search_retry", recall_wait=900, delay=12))
        assert "3" in app._event_text(dict(event="levy_timeout_recall", timeouts=3))
        assert app._event_text(dict(event="repair_unconfirmed"))
        assert "1200" in app._event_text(dict(event="levy_recall_wait", delay=1200))
        assert "60" in app._event_text(dict(event="levy_recall_unreadable", delay=60))
        text = app._event_text(dict(event="finished", solo=13, joint=4, ap=120, capacity=300,
                                    refills=1, recalls=0, repairs=2))
        assert "13" in text and "120/300" in text
        check = app._event_text(dict(event="levy_check_charge", ap_before=193, ap=134, cost=30, delay=3))
        assert "193" in check and "134" in check and "30" in check
        assert "134" in app._event_text(dict(event="round_ap_resynced", ap=134))
        assert app._event_text(dict(event="levy_input_retry"))
        assert app._event_text(dict(event="levy_refresh_ap"))
    app.levy_solo.set(False)
    assert app.recall_check.instate(["disabled"]) and not app._settings().levy.auto_recall
    assert "--auto-recall" not in app._settings().arguments()
    assert "--joint-only" in app._settings().arguments()
    app.levy_priority.set(False)
    app.validate()
    assert "at least one" in app.status_text["text"]
    app.activity.set("tribute")
    assert app._settings() == saved


def test_active_rallies_opt_in_limit_and_shared_navigation_controls(root):
    app = ui.TributeUI(root, captain="Test captain", english=True)
    assert not app._settings().retry_forever and "--retry-forever" not in app._settings().arguments()
    app.activity.set("levy")
    assert app.lead_spin.instate(["disabled"])
    assert not app._settings().retry_forever
    app.retry_check.invoke()
    assert app._settings().auto_deploy and app._settings().retry_forever
    assert "--retry-forever" in app._settings().arguments()
    app.validate()
    assert "Retries enabled" in app.status_text["text"]
    app.activity.set("tribute")
    assert "--retry-forever" in app._settings().arguments()
    app.validate()
    assert "Retries enabled" in app.status_text["text"]
    assert "Retries enabled" in app._event_text(dict(event="preparing", retry_forever=True))
    app.activity.set("levy")
    app.lead_enabled.set(True)
    assert not app.lead_spin.instate(["disabled"])
    app.levy_solo.set(False)
    app.levy_priority.set(False)
    for bad in ("0", "61", "not a number"):
        app.lead_limit.set(bad)
        app.validate()
        assert "1" in app.status_text["text"] and "60" in app.status_text["text"]
    app.lead_limit.set("7")
    app.retry_check.invoke()
    app.auto_deploy.set(False)
    app.tribute_jump.set(True)
    for index in range(3):
        app.lang_box.current(index)
        app._language()
        app.validate()
        assert "7" in app.status_text["text"]
        assert app._event_text(dict(event="round_submitted", activity="lead"))
        assert "464" in app._event_text(dict(event="levy_wait_departure", stage="idle", remaining=464))
        assert app._event_text(dict(event="levy_join_back", stage="setup"))
        assert "17" in app._event_text(dict(event="round_confirmed", solo=1, joint=3, led=17))
        assert "12" in app._event_text(dict(event="auto_retry", delay=12, attempt=2))
        opts = app._settings()
        assert opts.levy.lead_per_hour == 7 and not opts.tribute_jump
        assert not opts.retry_forever and not opts.auto_deploy
    app.activity.set("tribute")
    assert "--lead-per-hour" not in app._settings().arguments()
    assert app._settings().tribute_jump


def test_lead_retry_controls_preview_and_translated_cooldown_messages(root):
    app = ui.TributeUI(root, captain="Test captain", english=True)
    app.activity.set("levy")
    assert app.lead_retry_spin.instate(["disabled"]) and app.lead_retry_minutes.get() == "30"
    assert "--lead-retry-minutes" not in app._settings().arguments()
    app.lead_enabled.set(True)
    assert not app.lead_retry_spin.instate(["disabled"])
    for bad in ("", "1.5", "0", "1441"):
        app.lead_retry_minutes.set(bad)
        app.validate()
        assert app.status[0] == "invalid_lead_retry_minutes"
    app.lead_retry_minutes.set("23")
    args = app._settings().arguments()
    assert args[args.index("--lead-retry-minutes") + 1] == "23"
    app.validate()
    for index in range(3):
        app.lang_box.current(index)
        app._language()
        assert "23" in app.status_text["text"]
        for solo, priority, key in ((True, True, "levy_both"), (True, False, "levy_only_solo"),
                                    (False, True, "levy_only_joint"), (False, False, "lead_wait_only")):
            message = app._event_text(dict(event="lead_cooldown", minutes=23, solo=solo, priority=priority))
            assert "23" in message and ui.tr(app.lang, key) in message
    app.running = True
    app._run_controls()
    assert app.lead_retry_spin.instate(["disabled"])
    app.running = False
    app._run_controls()
    assert not app.lead_retry_spin.instate(["disabled"])
    app.activity.set("tribute")
    assert "--lead-retry-minutes" not in app._settings().arguments()
    app.activity.set("levy")
    assert app._settings().levy.lead_retry_minutes == 23
    app.lead_enabled.set(False)
    app.lead_retry_minutes.set("bad")
    assert app.lead_retry_spin.instate(["disabled"]) and app._settings().levy == ui.LevyOptions()
