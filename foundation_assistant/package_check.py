"""Offline package smoke test. It never looks for or controls the game window."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tkinter as tk
import traceback

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from foundation_assistant.games.profiles import get_profile
from foundation_assistant.paths import ARTIFACTS_DIR, PROJECT_DIR
from foundation_assistant.tribute_loop_vision import TextReader, compact
from foundation_assistant.tribute_ui import TributeUI
from foundation_assistant.win.admin import REQUIRE_ADMIN_ENV, application_command


def _check() -> dict:
    from rapidocr import __file__ as rapidocr_file

    # The live worker imports this lazily. Verify frozen builds contain it
    # without attaching to or interacting with the game.
    from foundation_assistant.tribute_rally import TributeWatch

    if not callable(TributeWatch.settle):
        raise RuntimeError("Missing Tribute settlement handler.")
    model_files = ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx")
    models = Path(rapidocr_file).parent / "models"
    if not all((models / name).is_file() for name in model_files):
        raise RuntimeError("Bundled OCR models are missing.")

    root = tk.Tk()
    try:
        root.withdraw()
        ui = TributeUI(root, captain="Smoke Check")
        choices = root.tk.splitlist(ui.lang_box["values"])
        if tuple(choices) != ("简体中文", "繁體中文", "English"):
            raise RuntimeError(f"Unexpected display languages: {choices}")
        default_language = ui.lang_box.get()
        titles = ("贡品船循环", "貢品船循環", "Tribute Vessel Loop")
        for index, title in enumerate(titles):
            ui.lang_box.current(index)
            ui._language()
            root.update_idletasks()
            if root.title() != title:
                raise RuntimeError(f"Launcher title did not switch to {choices[index]}.")
        default_retry = ui._settings().retry_forever
        if default_retry or "--retry-forever" in ui._settings().arguments():
            raise RuntimeError("Indefinite retry should default to off.")
        ui.retry_check.invoke()
        if not ui._settings().retry_forever or "--retry-forever" not in ui._settings().arguments():
            raise RuntimeError("Indefinite retry did not reach the Tribute worker.")
        ui.retry_check.invoke()
        defaults = ui._settings().tribute
        if (defaults.retry_minutes != 5 or defaults.first_ship or defaults.recall
                or not all((defaults.check_idle, defaults.wait_return, defaults.ap_recheck, defaults.mail))):
            raise RuntimeError("Unexpected Tribute recovery defaults.")
        default_hunt_retry = ui._settings().hunt_retry_minutes
        if default_hunt_retry != 5 or ui.hunt_spin.instate(["disabled"]):
            raise RuntimeError("Hunt retry was not enabled at the default five-minute interval.")
        ui.hunt_interval.set("2")
        if ui._settings().hunt_retry_minutes != 2:
            raise RuntimeError("The Hunt retry interval did not reach worker settings.")
        ui.hunt_check.invoke()
        if ui._settings().hunt_retry_minutes is not None or not ui.hunt_spin.instate(["disabled"]):
            raise RuntimeError("The Hunt retry checkbox did not turn off retrying.")
        ui.activity.set("levy")
        ui.mode.set("count")
        ui.total_rallies.set("1")
        ui.strict_count.set(True)
        event = ui._settings()
        if not event.levy or not event.levy.priority or event.levy.auto_recall or event.level != 30:
            raise RuntimeError("Levy settings did not reach the worker.")
        ui.recall_check.invoke()
        event = ui._settings()
        if "--auto-recall" not in event.arguments():
            raise RuntimeError("Auto recall did not reach the levy worker.")
        if event.levy.lead_per_hour or event.retry_forever or not event.auto_deploy:
            raise RuntimeError("Unexpected activity defaults.")
        ui.retry_check.invoke()
        if "--retry-forever" not in ui._settings().arguments():
            raise RuntimeError("Indefinite retry did not reach the Levy worker.")
        ui.lead_enabled.set(True)
        ui.lead_limit.set("3")
        default_lead_retry = ui._settings().levy.lead_retry_minutes
        if default_lead_retry != 30 or ui.lead_retry_spin.instate(["disabled"]):
            raise RuntimeError("Expected a 30-minute cooldown for unsuccessful rallies.")
        ui.lead_retry_minutes.set("15")
        event = ui._settings()
        if event.levy.lead_per_hour != 3 or "--lead-per-hour" not in event.arguments():
            raise RuntimeError("Rally limit did not reach the levy worker.")
        if event.levy.lead_retry_minutes != 15 or "--lead-retry-minutes" not in event.arguments():
            raise RuntimeError("Rally cooldown did not reach the levy worker.")
    finally:
        root.destroy()

    templates = sorted(get_profile().templates_dir.rglob("*.png"))
    required = {"map_search.png", "map_quick_repair.png", "search_header_en.png", "search_header.png",
                "target_rally.png", "target_rally_en.png", "setup_rally.png", "refill_use.png"}
    if not required.issubset({path.name for path in templates}):
        raise RuntimeError("Game recognition templates are missing.")
    from foundation_assistant.levy_cycle import LevyRunner

    event_templates = {path.stem for path in templates if path.parent.name == "levy"}
    if not {"gold", "vessel", "joint", "preparing", "fighting", "spark", "join_confirm", "recall_confirm",
            "events", "flow_tab", "found_anchor", "found_fleets", "found_ship", "lead_badge", "lead_title",
            "wrong_system", "jump", "jump_empty", "deploy_prompt", "deck_first", "deck_title", "deck_empty",
            "deck_fill"} <= event_templates:
        raise RuntimeError(f"Missing templates for {LevyRunner.__name__}.")
    for path in templates:
        with Image.open(path) as template:
            template.verify()

    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    reader = TextReader()
    recognized = {}
    for label, text, font in (("en", "Rally 30", "arialbd.ttf"), ("zh-Hant", "貢品船", "msjhbd.ttc")):
        if label == "zh-Hant" and not (fonts / font).is_file():
            continue  # Not all English Windows installations have this optional system font.
        image = Image.new("RGB", (440, 108), "white")
        ImageDraw.Draw(image).text((22, 14), text, fill="black", font=ImageFont.truetype(str(fonts / font), 56))
        actual = "".join(hit.text for hit in reader.read(np.asarray(image)))
        if compact(actual) != compact(text):
            raise RuntimeError(f"Unexpected {label} OCR result: {actual!r}")
        recognized[label] = actual

    # Test the UI's self-relaunch command with a plan that cannot act on the game.
    env = os.environ.copy()
    env.pop(REQUIRE_ADMIN_ENV, None)
    worker = subprocess.run(application_command([
        "tribute-cycle", "--captain", "Smoke Check", "--level", "3", "--total-rallies", "1", "--strict-count",
        "--tribute-first", "--tribute-retry-minutes", "7",
    ]), cwd=PROJECT_DIR, env=env, timeout=30, capture_output=True)
    worker.check_returncode()
    if not getattr(sys, "frozen", False) and json.loads(worker.stdout)["mode"] != "plan":
        raise RuntimeError("Worker did not return a dry-run plan.")
    levy_worker = subprocess.run(application_command(["tribute-cycle", *event.arguments()]),
                                 cwd=PROJECT_DIR, env=env, timeout=30, capture_output=True, check=True)

    return {"languages": choices, "default_language": default_language, "templates": len(templates),
            "tribute_retry_default_minutes": defaults.retry_minutes,
            "retry_forever_default": default_retry,
            "hunt_retry_default_minutes": default_hunt_retry, "levy_templates": len(event_templates),
            "levy_plan_exit": levy_worker.returncode, "lead_retry_default_minutes": default_lead_retry,
            "ocr": recognized, "worker_plan_exit": worker.returncode, "artifacts_dir": str(ARTIFACTS_DIR)}


def write_smoke_report(path: Path) -> int:
    try:
        report = {"ok": True, **_check()}
    except Exception:
        report = {"ok": False, "error": traceback.format_exc()}
    with path.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    return 0 if report["ok"] else 1
