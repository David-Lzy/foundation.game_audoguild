"""Small multilingual Windows launcher for the guarded Tribute cycle."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, ttk
from uuid import uuid4

from foundation_assistant.launcher_locale import (
    ENGLISH, LANGUAGES, LANGUAGE_LABELS, TRADITIONAL, launcher_language, traditional_text, windows_display_language,
)
from foundation_assistant.paths import PROJECT_DIR, RUNS_DIR
from foundation_assistant.tribute_cycle import (
    DEFAULT_BATCH, DEFAULT_HUNT_RETRY_MINUTES, DEFAULT_LEAD_RETRY_MINUTES, DEFAULT_TIMEOUT, MAX_BATCH,
    MAX_HUNT_RETRY_MINUTES, MAX_LEADS_PER_HOUR, MAX_LEAD_RETRY_MINUTES, MAX_TOTAL_RALLIES, MIN_RESULT_TIMEOUT,
    DEFAULT_RETRY_FOREVER, DEFAULT_TRIBUTE_RETRY_MINUTES, CycleError, CycleOptions, LevyOptions, TributeOptions,
)
from foundation_assistant.win.admin import application_command, is_user_admin, run_as_admin_and_wait
from foundation_assistant.win.window import ensure_dpi_awareness


TEXT = {
    "title": ("贡品船循环", "Tribute Vessel Loop"),
    "tagline": ("1080p 星图 · 补体力 · 集结 · 核对结算", "1080p star map · refill AP · rally · verify outcome"),
    "language": ("启动器语言", "Launcher language"),
    "settings": ("运行参数", "Run settings"),
    "activity": ("任务", "Activity"),
    "tribute": ("贡品船", "Tribute Vessel"),
    "levy": ("征缴活动", "Levy event"),
    "levy_title": ("征缴活动", "Levy event"),
    "levy_tagline": ("1080p · 第一艘旗舰 · 独立操作", "1080p · first flagship · independent mode"),
    "levy_tasks": ("出击目标", "Targets"),
    "lead_event": ("断流行动", "Disruption"),
    "lead": ("主动集结＋跃迁（30 体力）", "Lead + jump (30 AP)"),
    "lead_limit": ("每小时最多", "Max/hour"),
    "lead_retry": ("失败等待（分）", "Retry in (min)"),
    "lead_plan": ("主动集结 ≤ {limit} 次/小时，失败后等 {minutes} 分钟",
                  "Lead ≤ {limit}/hour, retry after {minutes} min on failure"),
    "invalid_lead_limit": ("每小时主动集结上限请填 1–60 的整数。", "Enter a whole number from 1 to 60 rallies per hour."),
    "invalid_lead_retry_minutes": ("主动集结失败等待时间请填 1–1440 的整数（分钟）。",
                                   "Enter a retry interval from 1 to 1440 whole minutes."),
    "auto_deploy": ("提示时一键上阵（首舰）", "Auto-deploy on prompt (ship 1)"),
    "retry_forever": ("无限尝试模式（默认关）", "Retry indefinitely (opt-in)"),
    "retry_enabled": ("无限尝试已开启", "Retries enabled"),
    "tribute_jump": ("跨星区时自动跃迁（繁中，独立首舰）", "Jump across systems (Traditional Chinese, ship 1)"),
    "tribute_controls": ("集结与恢复…", "Rally options…"),
    "tribute_idle": ("检查首舰，忙碌时等待空闲", "Wait if the selected first ship is busy"),
    "tribute_first": ("固定使用第一艘旗舰（独立操作）", "Use ship 1 only (independent mode)"),
    "tribute_retry": ("确认集结未成且未扣费后重试", "Retry verified no-charge cancellations"),
    "tribute_delay": ("等待分钟", "Delay (min)"),
    "tribute_wait": ("出发后超时继续等返航（需开启无限尝试模式）", "Keep watching a deployed ship past timeout (requires retries)"),
    "tribute_ap": ("体力变化异常时多次复核", "Recheck unexpected AP changes"),
    "tribute_mail": ("用本轮胜利战报辅助确认", "Use fresh victory mail as fallback"),
    "tribute_recall": ("连续 3 次明确提示无目标后召回首舰（繁中）", "Recall after 3 explicit no-target notices (Traditional Chinese)"),
    "tribute_hint": ("跃迁或召回会固定使用独立首舰。召回消耗传送次数，每 20 分钟最多 2 次。仅搜索超时或要求更高级星系不会召回。",
                     "Jump or recall requires ship 1 in independent mode. Recall uses up to 2 teleports per 20 min. Timeouts and higher-system requirements do not trigger it."),
    "apply": ("应用", "Apply"),
    "cancel": ("取消", "Cancel"),
    "invalid_tribute_retry": ("贡品船失败等待请填 1–1440 的整数（分钟）。", "Enter 1–1440 whole minutes for Tribute retries."),
    "tribute_plan": ("集结未成：等 {minutes} 分钟重试。", "Verified cancellation: retry in {minutes} min."),
    "tribute_retry_off": ("集结未成时停止。", "Stop on a verified cancellation."),
    "tribute_mail_off": ("不查邮件。", "Mail fallback off."),
    "tribute_refresh_ap": ("等待结束，重读集结前体力。", "Wait over. Refreshing pre-rally AP."),
    "tribute_red_retry": ("目标卡仍在，重新定位并打开集结设置。", "Target still visible. Reopening setup, not resubmitting."),
    "tribute_departed": ("已看到首舰出发，等待返航。", "Ship 1 departed. Waiting for return."),
    "tribute_verify_return": ("返航后首舰状态变化，等待稳定并复核体力，不重发。",
                              "Ship 1 status changed after return. Waiting and rechecking AP, not resubmitting."),
    "tribute_wait_return": ("本轮已过 {elapsed} 秒，继续等首舰返航，不重发。", "Still watching ship 1 after {elapsed}s. No repeat order."),
    "tribute_check_ap": ("体力 {ap_before} → {ap}，{delay} 秒后复核。", "AP {ap_before} → {ap}. Rechecking in {delay}s."),
    "tribute_cooldown": ("已核实集结未成，{minutes} 分钟后重新搜寻。", "Verified cancellation. New search in {minutes} min."),
    "tribute_not_formed": ("集结未成，未计次，已停止。", "Rally did not form. Stopped without counting it."),
    "tribute_ap_uncertain": ("无法核对本轮体力消耗，未计次，不重发。", "Could not reconcile AP. No credit or repeat order."),
    "flagship_return": ("已核对首舰返航和体力，累计 {rallies} 次。", "Ship 1 returned and AP verified. Total: {rallies}."),
    "tribute_miss": ("贡品船明确提示无目标（{misses}/3）。", "Explicit no-target notice ({misses}/3)."),
    "auto_retry": ("第 {attempt} 次恢复：{delay} 秒后重查画面，未确认的出击不重发。",
                   "Recovery #{attempt}: rechecking in {delay}s. No unverified orders will be replayed."),
    "retry_resumed": ("已回到星图，复核体力后继续。", "Map verified. Rechecking AP to resume."),
    "fleet_filled": ("已为首舰一键上阵，提示已消失。", "Ship 1 auto-deployed. Prompt cleared."),
    "fleet_unconfirmed": ("未确认上阵结果，已返回星图，暂不重复点击。", "Deployment unverified. Back on the map; no immediate repeat."),
    "lead_search": ("进入断流行动，寻找最右侧最低等级舰队。", "Checking the far end of the event list for the lowest level."),
    "lead_target": ("已选择 {level} 级联合征缴舰队，核对集结按钮。", "Selected a Lv. {level} joint fleet. Checking rally controls."),
    "lead_quota": ("过去一小时主动集结：{used}/{limit}。", "Rallies led in the past hour: {used}/{limit}."),
    "lead_unavailable": ("未发起集结，60 秒后再查目标，期间继续其他任务。", "No rally started. Rechecking targets in 60s; other tasks continue."),
    "lead_cooldown": ("主动集结未成，至少 {minutes} 分钟后再试，仍受每小时上限限制。期间：{tasks}。",
                      "Rally did not form. Retry in {minutes} min, subject to the hourly cap. Meanwhile: {tasks}."),
    "lead_wait_only": ("等待下次主动集结", "wait for the next rally attempt"),
    "jump_required": ("游戏提示首舰与目标不在同一星系，正在核对跃迁入口。", "Different system. Checking the jump controls."),
    "jump_sent": ("已点击跃迁，等待确认首舰出发。", "Jump clicked. Waiting for ship 1 to depart."),
    "jump_departed": ("首舰正在跃迁，抵达后再集结。", "Ship 1 is jumping. Waiting for arrival before rallying."),
    "jump_arrived": ("首舰已抵达，重新核对目标。", "Ship 1 arrived. Verifying the target again."),
    "levy_solo_check": ("单打 30 级征缴舰（10 体力）", "Solo Lv. 30 levy ship (10 AP)"),
    "levy_priority": ("带星时优先加入联合征缴舰队（30 体力）", "Prioritize starred joint levy rallies (30 AP)"),
    "levy_refill": ("体力不够出击时，用第一行推荐数量补满", "Use recommended potions when AP is insufficient"),
    "levy_recall": ("提示无目标或连续 3 次搜索超时召回首舰（20 分钟 2 次）",
                    "Recall ship 1: no target or 3 timeouts (2 per 20 min)"),
    "levy_total": ("总出击次数", "Total sorties"),
    "levy_timeout": ("出击超时（秒）", "Sortie timeout (s)"),
    "levy_repair": ("出击后快捷维修（使用已有维修模组）", "Quick repair after each sortie (owned modules)"),
    "levy_flow": ("仅支持繁体中文游戏。首舰空闲时优先检查带星旗。出发、恢复空闲并核对体力后计 1 次。",
                  "Traditional Chinese game only. Check starred rallies first. Count after ship 1 returns and AP is verified."),
    "levy_warning": ("收尾时若体力仍满，可能补打单舰。召回消耗传送次数，不会传送所有舰船或购买道具。",
                     "Cleanup may add solo attacks if AP is full. Recall uses a teleport. No purchases or fleet-wide recalls."),
    "levy_duration_count": ("{target} 次后收尾", "finish after {target} sorties"),
    "levy_duration_strict": ("最多 {target} 次（不补打）", "up to {target} sorties, no extras"),
    "levy_plan": ("首舰 · {tasks} · {duration}。补体力：{refill}；自动召回：{recall}。未操作游戏。",
                  "Ship 1 · {tasks} · {duration}. Refill: {refill}; auto recall: {recall}. Preview only."),
    "levy_both": ("优先联合集结，空闲打 30 级", "Joint first, then solo Lv. 30"),
    "levy_only_joint": ("只加联合集结", "Joint only"),
    "levy_only_solo": ("只打 30 级", "Solo Lv. 30 only"),
    "levy_on": ("开", "on"),
    "levy_off": ("关", "off"),
    "levy_no_task": ("请至少选择一个出击目标。", "Select at least one target."),
    "levy_bad_recall": ("自动召回需要开启单打。", "Auto recall requires solo mode."),
    "levy_started": ("征缴活动：检查首舰和体力。", "Levy event: checking the first ship and AP."),
    "levy_single": ("已切换独立操作。", "Switched to independent mode."),
    "levy_busy": ("首舰忙碌，等待空闲，不打断它。", "First ship busy; waiting without interrupting."),
    "levy_refresh_ap": ("首舰已空闲，重新读取出击前体力。", "Ship 1 is idle. Refreshing AP before dispatch."),
    "levy_input_retry": ("鼠标或焦点变化，尚未点击。2 秒后重新检查星图和集结旗。", "Input changed before clicking. Rechecking the map and rally flag in 2s."),
    "levy_star": ("发现带星旗帜，检查联合征缴舰队。", "Starred flag detected. Checking joint levy rallies."),
    "levy_preempt": ("优先检查新集结。", "Checking the new starred rally first."),
    "levy_no_joint": ("暂无可加入的联合征缴舰队。", "No eligible joint levy rally."),
    "levy_battle_join": ("已点「战斗中」联合征缴舰队的加入，等待核对首舰。", "Clicked Join for an ongoing joint levy battle. Checking ship 1."),
    "levy_join_escape": ("未提交联合集结，已按 Esc，正在核对返回页面。",
                         "No rally sent. Pressed Esc and checking the destination."),
    "levy_join_unavailable": ("未能核实联合集结，已回星图。8 秒后再查带星旗，期间继续其他任务。",
                              "Join not verified. Back on the map. Other tasks continue; checking rallies again in 8s."),
    "levy_too_late": ("已退出集结选择，未提交（航程过长或到点）。", "Left setup without joining: too far or run ending."),
    "levy_departed": ("已看到首舰出发，等待空闲。", "First ship deployed; waiting for idle."),
    "levy_wait_departure": ("联合集结未见出发（{page}）。只复核本轮，最多再等 {remaining} 秒，不重发。",
                            "Joint departure not seen ({page}). Watching this order for up to {remaining}s more, without resubmitting."),
    "join_page_setup": ("选船页", "ship selection"),
    "join_page_list": ("战争列表", "war list"),
    "join_page_map": ("星图，待核实首舰", "map, checking ship 1"),
    "join_page_idle": ("首舰空闲", "ship 1 idle"),
    "join_page_unknown": ("画面未识别", "unknown screen"),
    "levy_join_back": ("已点击退出{page}，等星图稳定后核对首舰和体力。",
                       "Leaving {page}. Waiting for the map to stabilize before checking ship 1 and AP."),
    "levy_wait_return": ("出击已过 {elapsed} 秒，继续观察首舰返航，不重发。",
                         "Sortie in progress for {elapsed}s. Waiting for ship 1 to return without resubmitting."),
    "levy_verify_short_return": ("未捕捉到单打出发标记，但首舰空闲并出现新扳手，复核两次体力。",
                                 "Missed the solo departure badge. Ship 1 is idle with a new wrench; checking AP twice."),
    "lead_verify_open": ("集结面板仍在，核对体力后退出设置，不重复点击集结。",
                         "Rally setup still open. Checking AP before leaving; not submitting again."),
    "levy_verify_idle_miss": ("未见首舰出发，正在复核空闲状态及三次体力，不重发。",
                              "No departure. Rechecking idle status and AP three times without resubmitting."),
    "levy_check_charge": ("首舰已返回，体力 {ap_before} → {ap}，预计消耗 {cost}。{delay} 秒后复核。", "Ship 1 returned. AP {ap_before} → {ap}, expected cost {cost}. Rechecking in {delay}s."),
    "round_no_charge": ("已复核首舰空闲且体力未扣（{ap}），本次不计数。", "Confirmed idle with no AP spent ({ap}). Not counted."),
    "round_ap_resynced": ("首舰空闲，体力已稳定在 {ap}。本轮消耗不符，不计次，按最新体力继续。", "Ship 1 idle. AP stabilized at {ap}. Unexpected cost; continuing without counting this sortie."),
    "levy_submit_solo": ("已点 30 级征缴舰攻击，等待首舰出发。", "Solo Lv. 30 attack clicked. Waiting for departure."),
    "levy_submit_joint": ("已点联合集结，等待首舰出发。", "Joint rally clicked. Waiting for departure."),
    "levy_submit_lead": ("已点击主动集结，等待确认首舰出发。", "Rally clicked. Waiting for ship 1 to depart."),
    "levy_confirmed": ("已核对出击：单打 {solo} 次，加入 {joint} 次，主动 {led} 次。", "Verified: {solo} solo, {joint} joined, {led} led."),
    "levy_search_retry": ("未点击攻击，{delay} 秒后重新搜寻（连续 {misses} 次），仍检查带星集结。",
                          "No attack sent. Retrying search in {delay}s ({misses} consecutive misses). Still checking starred rallies."),
    "levy_target_timeout": ("30 级目标搜索超时（{timeouts}/{threshold}），{delay} 秒后重搜。连续超时达上限将尝试召回首舰。",
                            "Lv. 30 search timed out ({timeouts}/{threshold}). Retry in {delay}s. At the limit, check recall for ship 1."),
    "levy_search_cooldown": ("召回还需等待 {recall_wait} 秒，{delay} 秒后重搜，仍检查带星集结。",
                             "Recall on hold for {recall_wait}s. Searching again in {delay}s; still checking starred rallies."),
    "levy_timeout_recall": ("连续 {timeouts} 次未搜到 30 级目标，前往驻地核对首舰和召回次数。",
                            "No Lv. 30 target after {timeouts} searches. Checking ship 1 and available recalls at the station."),
    "levy_missing": ("收尾时未确认可攻击的目标，已停止，体力可能仍满。", "No verified target during cleanup; stopped. AP may still be full."),
    "levy_returning": ("已识别找不到目标提示，前往驻地。", "Target unavailable. Opening the station."),
    "levy_home_pan": ("驻地星球偏低，已上拖星图，重新识别。", "Panned the home planet upward. Rechecking the map."),
    "levy_recall_sent": ("已点首舰召回，累计 {recalls} 次。", "Single-ship recall sent. Total: {recalls}."),
    "levy_recall_wait": ("召回次数已用完，{delay} 秒后可再检查。期间继续找目标和检查集结。",
                         "Out of recalls. Recheck in {delay}s; target and rally checks continue."),
    "levy_recall_unreadable": ("未确认可用的召回次数或按钮，暂不召回。{delay} 秒后可再检查。",
                               "Recall count or button not verified. Skipped; recheck in {delay}s."),
    "levy_not_departed": ("已点击但未确认首舰出发，停止且不重发。", "Departure unverified; stopped without resubmitting."),
    "levy_unsettled": ("首舰仍未确认空闲，停止且不重发。", "First ship not verified idle; stopped without replay."),
    "levy_ap_mismatch": ("复核后仍无法确认首舰空闲或体力稳定，未计次，不重发。", "Could not verify an idle ship and stable AP. Not counted or resubmitted."),
    "levy_finished": ("已结束：单打 {solo} 次，加入 {joint} 次，主动 {led} 次，体力异常跳过 {resynced} 次，维修 {repairs} 次，补充 {refills} 次，召回 {recalls} 次。体力 {ap}/{capacity}。",
                      "Done: {solo} solo, {joint} joined, {led} led, {resynced} AP discrepancies skipped, {repairs} repairs, {refills} refills, {recalls} recalls. AP {ap}/{capacity}."),
    "captain": ("游戏昵称", "Player name"),
    "name_hint": ("填准确昵称，不带公会前缀。", "Enter the exact name without its alliance tag."),
    "level": ("贡品船等级", "Vessel level"),
    "batch": ("每批集结次数", "Rallies per batch"),
    "mode": ("运行模式", "Run mode"),
    "timed": ("定时", "Timed"),
    "count": ("按次数", "By count"),
    "continuous": ("持续运行", "Continuous"),
    "hours": ("运行小时数", "Run for (hours)"),
    "total_rallies": ("总集结次数", "Total rallies"),
    "no_limit": ("不限时长和次数", "No time or count limit"),
    "strict_count": ("严格不超次数（可能以满体力停止）", "Strict count limit (final AP may be full)"),
    "timeout": ("结算超时（秒）", "Rally timeout (s)"),
    "repair": ("战后快捷维修（使用已有维修模组）", "Quick repair after each rally (uses owned modules)"),
    "hunt_retry": ("巡猎列表读不到时重查", "Retry unreadable Hunt list"),
    "hunt_interval": ("间隔（分钟）", "Interval (min)"),
    "launcher": ("游戏启动器（选填）", "Game launcher (optional)"),
    "browse": ("浏览…", "Browse…"),
    "exe": ("可执行文件", "Executables"),
    "flow": ("每批体力低于 300 才补。根据返航、新扳手或战报核对本轮，确认体力消耗后计次。",
             "Refill below 300 AP per batch. Check return, new wrench or report, then verify AP before counting."),
    "controls": ("启动器保留并更新日志。游戏会自动拉回前台，运行时别操作键鼠。F9 收尾；F8 急停（体力可能仍满）。",
                 "This window shows live logs. The game returns to the foreground; avoid using the mouse or keyboard. F9: finish. F8: stop."),
    "warning": ("请先打完已有集结并回到星图。支持繁中或英文游戏；只用已有道具，不购买。",
                "Finish existing rallies and return to the star map. Traditional Chinese or English game; no purchases."),
    "status": ("运行状态", "Run status"),
    "idle": ("填好参数后，点「开始运行」。", "Fill in the settings, then select Start."),
    "plan": ("预览参数", "Preview settings"),
    "start": ("开始运行", "Start"),
    "open_log": ("打开日志", "Open log"),
    "plan_result": ("预览：{level} 级 · 每批 {batch} 次 · {duration}。未操作游戏。\n{hunt_plan}",
                    "Preview only: Lv. {level} · {batch}/batch · {duration}.\n{hunt_plan}"),
    "plan_hunt_on": ("巡猎列表读不到时，每 {minutes} 分钟重查。",
                     "Retry unreadable Hunt list every {minutes} min."),
    "plan_hunt_off": ("巡猎列表读不到时不再重查邮件，仍监测扳手。",
                      "No mail retries after an unreadable Hunt list; keep watching for the wrench."),
    "duration_hours": ("{hours} 小时", "{hours} hours"),
    "duration_count": ("完成 {target} 次后收尾（满体力时可能补打）", "start cleanup after {target} rallies (may add rallies if AP is full)"),
    "duration_strict": ("最多 {target} 次（不补打）", "up to {target} rallies (no extra rallies)"),
    "starting_worker": ("正在启动。系统可能要求确认管理员权限。", "Starting. Windows may ask for administrator consent."),
    "running_event": ("运行中：{message}", "Running: {message}"),
    "close_running": ("正在运行。请先按 F9 收尾或 F8 急停，再关闭窗口。", "A run is active. Press F9 to finish or F8 to stop before closing."),
    "worker_error": ("运行未完成或未确认最终体力。请检查日志。", "Run did not finish or final AP was not verified. Check the log."),
    "start_failed": ("没能启动运行进程。", "Could not start the worker."),
    "invalid_captain": ("请输入准确的游戏昵称，不带公会前缀。", "Enter your exact player name without its alliance tag."),
    "invalid_level": ("等级必须是 1–99 的整数。", "Level must be a whole number from 1 to 99."),
    "invalid_batch": ("每批次数必须是 1–10 的整数。", "A batch must contain 1 to 10 rallies."),
    "invalid_hours": ("定时运行请输入大于 0、最多 720 的小时数。", "Enter a timed duration above 0 and no more than 720 hours."),
    "invalid_total_rallies": (f"总集结次数必须是 1–{MAX_TOTAL_RALLIES} 的整数。", f"Enter a whole rally count from 1 to {MAX_TOTAL_RALLIES}."),
    "invalid_timeout": ("结算超时必须是 60–1800 秒。", "Rally timeout must be 60 to 1800 seconds."),
    "invalid_hunt_retry_minutes": (f"巡猎重查间隔必须是 1–{MAX_HUNT_RETRY_MINUTES} 分钟的整数。",
                                   f"Enter a whole Hunt retry interval from 1 to {MAX_HUNT_RETRY_MINUTES} minutes."),
    "invalid_launcher": ("请选择本机存在的游戏启动器 .exe，或留空。", "Choose an existing game launcher .exe, or leave it blank."),
    "unknown_capacity": ("没有读到可确认的 300 体力上限，已停。", "Could not verify a 300 AP cap; stopped."),
    "refill_not_full": ("没核对到补满，已停。", "A full refill could not be verified; stopped."),
    "not_enough_ap": ("体力不够出击，已停。", "Not enough AP to deploy; stopped."),
    "no_ap_decrease": ("集结结束后没有读到体力下降，已停。", "AP did not decrease after the rally; stopped."),
    "unverified_completion": ("没有核对到本轮结束，已停。", "This rally's completion was not verified; stopped."),
    "cleanup_limit": ("未能在收尾中把体力降到 300 以下，已停。", "Cleanup could not verify AP below 300; stopped."),
    "launch_failed": ("游戏没有启动到可识别的窗口。", "The game did not open in a recognized window."),
    "game_disconnected": ("游戏断开连接，已停止。请手动重新登录，先核对是否有未结算的集结。",
                          "Game disconnected. Reconnect manually and check for a pending rally before restarting."),
    "owner_closed": ("启动界面已关闭，运行停止。", "The launcher was closed; the run stopped."),
    "focus_restoring": ("游戏失去前台，正在等键鼠空闲并尝试拉回。", "Game lost focus; waiting for input to settle and restoring it."),
    "focus_restored": ("游戏已回到前台，将重新截图确认。", "Game back in front; taking a fresh screenshot."),
    "focus_recovery_failed": ("多次尝试仍无法稳定将游戏拉回前台，安全停止。", "Repeated attempts could not keep the game in front; stopped safely."),
    "input_interrupted": ("点击或拖动按下后失去前台，已释放按键，没有重放。", "Focus changed after mouse-down. The button was released and the action was not replayed."),
    "finish_requested": ("已收到 F9，当前操作确认后进入收尾。", "F9 received. Finishing safely after the current action."),
    "interrupted": ("运行被中断，未确认最终体力。", "Run interrupted; final AP was not verified."),
    "runtime_stop": ("触发安全停止，未确认最终体力。", "Safety stop triggered; final AP was not verified."),
    "preparing": ("正在检查游戏窗口。", "Checking the game window."),
    "window_ready": ("游戏画面已确认 1920×1080。", "Confirmed a 1920×1080 game client."),
    "ap_read": ("体力：{ap}/{capacity}", "AP: {ap}/{capacity}"),
    "batch_started": ("第 {batch} 批开始。", "Starting batch {batch}."),
    "refill_started": ("准备补体力：{ap}/{capacity}", "Preparing to refill: {ap}/{capacity} AP"),
    "refilled": ("已核对补满：{ap}/{capacity}", "Refill verified: {ap}/{capacity} AP"),
    "refill_skipped": ("当前 {ap}/{capacity}，不补。", "Already at {ap}/{capacity} AP; no refill."),
    "round_started": ("第 {batch} 批 · 第 {number}/{size} 次 · {level} 级", "Batch {batch} · rally {number}/{size} · Lv. {level}"),
    "setup_retry": ("未点黄色确认，体力仍是 {ap}/{capacity}；重新搜索一次。",
                    "No yellow confirmation sent, and AP is still {ap}/{capacity}; searching once more."),
    "target_retry": ("没确认到红色集结，仍在星图且体力是 {ap}/{capacity}；重新搜索一次。",
                     "Red Rally not verified; on the map with unchanged AP ({ap}/{capacity}). Searching once more."),
    "target_not_ready": ("重新搜寻后仍未确认到红色集结；已停，未提交本次集结。",
                         "Red Rally still not verified after searching again; no rally was submitted."),
    "setup_retry_ap_changed": ("集结提交前的页面未确认，且体力读数变了；已停，未重试。",
                               "The pre-submission screen could not be verified and AP changed; stopped without retrying."),
    "round_submitted": ("已点击集结，开始监测结算。", "Rally clicked. Watching for completion."),
    "hunt_retry_waiting": ("巡猎列表暂时读不到，{minutes} 分钟后重查；期间仍监测扳手。",
                           "Hunt list unreadable. Retrying in {minutes} min; still watching for the wrench."),
    "hunt_retry_disabled": ("巡猎列表暂时读不到，本轮不再重查邮件；仍监测扳手。",
                            "Hunt list unreadable. No more mail retries for this rally; still watching for the wrench."),
    "hunt_retry_past_deadline": ("结算剩余时间不足以重查巡猎列表，继续监测扳手直到超时。",
                                 "No Hunt retry fits before the deadline. Still watching for the wrench."),
    "round_confirmed": ("本轮结束，累计 {rallies} 次。", "Rally completed. Total: {rallies}."),
    "repair_icon": ("新扳手出现，本轮结束，累计 {rallies} 次。", "New wrench detected; rally completed. Total: {rallies}."),
    "victory_mail": ("新胜利战报已确认，累计 {rallies} 次。", "New victory report verified. Total: {rallies}."),
    "repair_done": ("快捷维修提示已清除，累计维修 {repairs} 次。", "Quick-repair prompt cleared. Total repairs: {repairs}."),
    "repair_skipped": ("未见可用的维修按钮，跳过。", "No available repair button; skipped."),
    "repair_unconfirmed": ("已回到星图，本次维修未确认，不计维修次数，继续任务。",
                           "Back on the map. Repair unconfirmed; continuing without counting it."),
    "batch_done": ("已完成 {batches} 批。", "Completed {batches} batches."),
    "count_reached": ("已达到 {target} 次上限，不再开启新批次。", "Reached the limit of {target}; no more batches will start."),
    "count_limit_full_ap": ("已完成 {rallies} 次并按次数上限停止，体力仍满：{ap}/{capacity}。没有补打。",
                            "Stopped at the limit of {rallies}. AP is still full: {ap}/{capacity}. No extra runs."),
    "finishing": ("进入收尾，不再补体力。", "Finishing without refilling."),
    "cleanup_round": ("收尾集结：当前 {ap}/{capacity}。", "Cleanup rally: currently {ap}/{capacity} AP."),
    "finished": ("正常结束：{rallies} 次集结（收尾 {cleanup} 次）· {repairs} 次维修 · 补体力 {refills} 次 · 最终 {ap}/{capacity}。",
                 "Finished: {rallies} rallies ({cleanup} cleanup) · {repairs} repairs · {refills} refills · final AP {ap}/{capacity}."),
}


def tr(lang: str, key: str, **fields: object) -> str:
    simplified, english = TEXT[key]
    template = english if lang == ENGLISH else traditional_text(simplified) if lang == TRADITIONAL else simplified
    return template.format(**fields)


def params(*, captain: str, level: str, batch: str, mode: str, hours: str, timeout: str, launch: str,
           repair_after_rally: bool = True, total_rallies: str = "", strict_count: bool = False,
           hunt_retry: bool = True, hunt_interval: str = str(DEFAULT_HUNT_RETRY_MINUTES),
           levy: LevyOptions | None = None, retry_forever: bool = DEFAULT_RETRY_FOREVER, auto_deploy: bool = True,
           tribute_jump: bool = False, tribute: TributeOptions = TributeOptions()) -> CycleOptions:
    if levy is not None:
        captain, level, batch, hunt_retry = "", "30", str(DEFAULT_BATCH), False
    numbers: list[int] = []
    for name, value in (("level", level), ("batch", batch), ("timeout", timeout)):
        try:
            numbers.append(int(value))
        except ValueError as exc:
            raise CycleError(f"invalid_{name}") from exc
    try:
        duration = float(hours) if mode == "timed" else None
    except ValueError as exc:
        raise CycleError("invalid_hours") from exc
    try:
        total = int(total_rallies) if mode == "count" else None
    except ValueError as exc:
        raise CycleError("invalid_total_rallies") from exc
    try:
        retry_minutes = int(hunt_interval) if hunt_retry and tribute.mail else None
    except ValueError as exc:
        raise CycleError("invalid_hunt_retry_minutes") from exc
    return CycleOptions(captain, numbers[0], numbers[1], duration, numbers[2],
                        Path(launch.strip()) if launch.strip() else None, repair_after_rally,
                        total_rallies=total, strict_count=strict_count and total is not None,
                        hunt_retry_minutes=retry_minutes, levy=levy, retry_forever=retry_forever,
                        auto_deploy=auto_deploy, tribute_jump=tribute_jump and levy is None,
                        tribute=tribute if levy is None else TributeOptions())


def _worker(args: list[str], done: SimpleQueue) -> None:
    try:
        if is_user_admin():
            proc = subprocess.run(application_command(args), cwd=PROJECT_DIR,
                                  creationflags=subprocess.CREATE_NO_WINDOW, check=False)
            done.put((proc.returncode, ""))
        else:
            import pythoncom

            pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED | pythoncom.COINIT_DISABLE_OLE1DDE)
            try:
                result = run_as_admin_and_wait(["foundation_assistant", *args], cwd=str(PROJECT_DIR))
            finally:
                pythoncom.CoUninitialize()
            done.put((result.get("exit_code"), ""))
    except Exception as exc:
        done.put((None, str(exc)))


class TributeUI:
    def __init__(self, root: tk.Tk, *, captain: str = "", english: bool = False) -> None:
        self.root = root
        self.lang = ENGLISH if english else launcher_language(windows_display_language())
        self.bindings = []
        self.status = ("idle", {})
        self.record: Path | None = None
        self.events: list[dict] = []
        self.offset = 0
        self.running = False
        self.done = SimpleQueue()
        self.captain = tk.StringVar(value=captain)
        self.level = tk.StringVar(value="3")
        self.batch = tk.StringVar(value=str(DEFAULT_BATCH))
        self.mode = tk.StringVar(value="timed")
        self.hours = tk.StringVar(value="1")
        self.total_rallies = tk.StringVar(value=str(DEFAULT_BATCH))
        self.strict_count = tk.BooleanVar(value=False)
        self.timeout = tk.StringVar(value=str(DEFAULT_TIMEOUT))
        self.launch = tk.StringVar()
        self.repair_after_rally = tk.BooleanVar(value=True)
        self.hunt_retry = tk.BooleanVar(value=True)
        self.hunt_interval = tk.StringVar(value=str(DEFAULT_HUNT_RETRY_MINUTES))
        self.activity = tk.StringVar(value="tribute")
        self.levy_solo = tk.BooleanVar(value=True)
        self.levy_priority = tk.BooleanVar(value=True)
        self.levy_refill = tk.BooleanVar(value=True)
        self.levy_recall = tk.BooleanVar(value=False)
        self.lead_enabled = tk.BooleanVar(value=False)
        self.lead_limit = tk.StringVar(value="2")
        self.lead_retry_minutes = tk.StringVar(value=str(DEFAULT_LEAD_RETRY_MINUTES))
        self.auto_deploy = tk.BooleanVar(value=True)
        self.retry_forever = tk.BooleanVar(value=DEFAULT_RETRY_FOREVER)
        self.tribute_jump = tk.BooleanVar(value=False)
        self.tribute_options = TributeOptions()
        self._build()
        self.hunt_retry.trace_add("write", self._hunt_controls)
        self.levy_solo.trace_add("write", self._levy_controls)
        self.lead_enabled.trace_add("write", self._levy_controls)
        self.activity.trace_add("write", self._activity_changed)
        self._translate()

    def local(self, widget, key: str):
        self.bindings.append((widget, key))
        return widget

    def _build(self) -> None:
        root = self.root
        # Keep the last two options and the action bar accessible at 150%
        # on a 1080p screen. This affects only the launcher, not Windows.
        scale = float(root.tk.call("tk", "scaling"))
        ceiling = 2.0 if root.winfo_screenheight() >= 1200 else 1.75
        if scale > ceiling:
            root.tk.call("tk", "scaling", ceiling)
        large = min(scale, ceiling) > 1.8
        root.geometry("990x1080" if large else "900x950")
        root.minsize(965 if large else 885, 928)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)
        root.configure(background="#eaf0f8")
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        font = "Microsoft YaHei UI"
        style.configure("TFrame", background="#eaf0f8")
        style.configure("TLabelframe", background="#eaf0f8", bordercolor="#b4c2d3")
        style.configure("TLabelframe.Label", background="#eaf0f8", foreground="#122b46", font=(font, 11, "bold"))
        style.configure("TLabel", background="#eaf0f8", foreground="#1e3755", font=(font, 10))
        style.configure("TRadiobutton", background="#eaf0f8", foreground="#1e3755", font=(font, 10))
        style.configure("TCheckbutton", background="#eaf0f8", foreground="#1e3755", font=(font, 10))
        style.configure("TButton", padding=(11, 6), background="#f5f9ff", foreground="#16334e", font=(font, 10))
        style.map("TButton", background=[("active", "#e1edfb"), ("disabled", "#dce4ee")])
        style.configure("Go.TButton", background="#155daa", foreground="white", font=(font, 10, "bold"))
        style.map("Go.TButton", background=[("active", "#104782"), ("disabled", "#5b6d80")])
        style.configure("Tip.TLabel", foreground="#3f526b", font=(font, 9))
        style.configure("Focus.TLabel", foreground="#173d65", font=(font, 9, "bold"))
        style.configure("Status.TLabel", foreground="#113f73", font=(font, 10, "bold"))

        hero = tk.Frame(root, background="#142941", padx=24, pady=6)
        hero.grid(sticky="ew")
        hero.columnconfigure(0, weight=1)
        self.local(tk.Label(hero, background="#142941", foreground="#fff", font=(font, 20, "bold")), "title").grid(row=0, column=0, sticky="w")
        self.local(tk.Label(hero, background="#142941", foreground="#c6daf1", font=(font, 10)), "tagline").grid(row=1, column=0, sticky="w", pady=(5, 0))
        self.local(tk.Label(hero, background="#142941", foreground="#c6daf1", font=(font, 9)), "language").grid(row=0, column=1, sticky="w", padx=(14, 0))
        self.lang_box = ttk.Combobox(hero, values=LANGUAGE_LABELS, state="readonly", width=11)
        self.lang_box.current(LANGUAGES.index(self.lang))
        self.lang_box.grid(row=1, column=1, sticky="e", padx=(14, 0))
        self.lang_box.bind("<<ComboboxSelected>>", self._language)

        content = ttk.Frame(root, padding=(20, 8, 20, 9))
        content.grid(row=1, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(4, weight=1)
        form = self.local(ttk.LabelFrame(content, padding=(14, 4, 14, 6)), "settings")
        self.form = form
        form.grid(row=0, sticky="ew")
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        def label(row, col, key):
            self.local(ttk.Label(form, anchor="w"), key).grid(row=row, column=col, sticky="w", padx=(0, 10), pady=3)

        label(1, 0, "captain")
        self.name_entry = ttk.Entry(form, textvariable=self.captain)
        self.name_entry.grid(row=1, column=1, columnspan=3, sticky="ew", pady=3)
        self.local(ttk.Label(form, style="Tip.TLabel"), "name_hint").grid(row=2, column=1, columnspan=3, sticky="w")
        label(3, 0, "level")
        ttk.Spinbox(form, from_=1, to=99, textvariable=self.level, width=7).grid(row=3, column=1, sticky="w", pady=3)
        label(3, 2, "batch")
        ttk.Spinbox(form, from_=1, to=MAX_BATCH, textvariable=self.batch, width=7).grid(row=3, column=3, sticky="w", pady=3)
        label(4, 0, "mode")
        modes = ttk.Frame(form)
        modes.grid(row=4, column=1, columnspan=3, sticky="w")
        for col, key in enumerate(("timed", "count", "continuous")):
            self.local(ttk.Radiobutton(modes, value=key, variable=self.mode, command=self._change_mode), key).grid(row=0, column=col, padx=(0, 16), pady=4)
        self.limit_label = ttk.Label(form, anchor="w")
        self.limit_label.grid(row=5, column=0, sticky="w", padx=(0, 10), pady=3)
        self.limit_entry = ttk.Entry(form, width=10)
        self.limit_entry.grid(row=5, column=1, sticky="w", pady=3)
        label(5, 2, "timeout")
        ttk.Spinbox(form, from_=MIN_RESULT_TIMEOUT, to=1800, increment=15, textvariable=self.timeout, width=7).grid(row=5, column=3, sticky="w", pady=3)
        label(6, 0, "launcher")
        ttk.Entry(form, textvariable=self.launch).grid(row=6, column=1, columnspan=2, sticky="ew", padx=(0, 8), pady=3)
        self.local(ttk.Button(form, command=self._browse), "browse").grid(row=6, column=3, sticky="e")
        self.local(ttk.Checkbutton(form, variable=self.repair_after_rally), "repair").grid(row=7, column=1, columnspan=3, sticky="w", pady=(4, 1))
        hunt = ttk.Frame(form)
        hunt.grid(row=8, column=1, columnspan=3, sticky="w", pady=(3, 1))
        self.hunt_check = self.local(ttk.Checkbutton(hunt, variable=self.hunt_retry), "hunt_retry")
        self.hunt_check.grid(row=0, column=0, sticky="w")
        self.local(ttk.Label(hunt), "hunt_interval").grid(row=0, column=1, padx=(14, 6))
        self.hunt_spin = ttk.Spinbox(hunt, from_=1, to=MAX_HUNT_RETRY_MINUTES, textvariable=self.hunt_interval, width=4)
        self.hunt_spin.grid(row=0, column=2, sticky="w")
        self.count_check = self.local(ttk.Checkbutton(form, variable=self.strict_count), "strict_count")
        self.count_check.grid(row=9, column=1, columnspan=3, sticky="w", pady=(3, 1))

        # Reuse the same form area for the activity-specific controls. The
        # hidden task retains its settings but never contributes worker flags.
        self.tribute_fields = [widget for widget in form.grid_slaves()
                               if int(widget.grid_info()["row"]) in (1, 2, 3, 8)]
        label(0, 0, "activity")
        tasks = ttk.Frame(form)
        tasks.grid(row=0, column=1, columnspan=3, sticky="w", pady=(0, 3))
        for col, name in enumerate(("tribute", "levy")):
            self.local(ttk.Radiobutton(tasks, value=name, variable=self.activity), name).grid(
                row=0, column=col, padx=(0, 18))
        self.levy_fields = []
        for row, (key, var) in enumerate((("levy_priority", self.levy_priority),
                                           ("levy_solo_check", self.levy_solo),
                                           ("levy_refill", self.levy_refill)), 1):
            widget = self.local(ttk.Checkbutton(form, variable=var), key)
            widget.grid(row=row, column=1, columnspan=3, sticky="w", pady=1)
            self.levy_fields.append(widget)
        targets = self.local(ttk.Label(form), "levy_tasks")
        targets.grid(row=1, column=0, sticky="w")
        self.recall_check = self.local(ttk.Checkbutton(form, variable=self.levy_recall), "levy_recall")
        self.recall_check.grid(row=8, column=1, columnspan=3, sticky="w", pady=(3, 1))
        self.levy_fields.extend((targets, self.recall_check))
        lead_event = self.local(ttk.Label(form), "lead_event")
        lead_event.grid(row=10, column=0, sticky="w")
        lead = ttk.Frame(form)
        lead.grid(row=10, column=1, columnspan=3, sticky="w", pady=2)
        self.local(ttk.Checkbutton(lead, variable=self.lead_enabled), "lead").grid(row=0, column=0)
        self.local(ttk.Label(lead), "lead_limit").grid(row=0, column=1, padx=(9, 5))
        self.lead_spin = ttk.Spinbox(lead, from_=1, to=MAX_LEADS_PER_HOUR, textvariable=self.lead_limit, width=3)
        self.lead_spin.grid(row=0, column=2)
        self.local(ttk.Label(lead), "lead_retry").grid(row=0, column=3, padx=(9, 5))
        self.lead_retry_spin = ttk.Spinbox(lead, from_=1, to=MAX_LEAD_RETRY_MINUTES,
                                           textvariable=self.lead_retry_minutes, width=5)
        self.lead_retry_spin.grid(row=0, column=4)
        self.levy_fields.extend((lead_event, lead))
        jump = self.local(ttk.Checkbutton(form, variable=self.tribute_jump), "tribute_jump")
        jump.grid(row=10, column=1, columnspan=3, sticky="w", pady=2)
        self.tribute_fields.append(jump)
        self.rally_options = self.local(ttk.Button(form, command=self._rally_options), "tribute_controls")
        self.rally_options.grid(row=10, column=0, sticky="w")
        self.tribute_fields.append(self.rally_options)
        recovery = ttk.Frame(form)
        recovery.grid(row=11, column=1, columnspan=3, sticky="w", pady=2)
        self.local(ttk.Checkbutton(recovery, variable=self.auto_deploy), "auto_deploy").grid(row=0, column=0)
        self.retry_check = self.local(ttk.Checkbutton(recovery, variable=self.retry_forever), "retry_forever")
        self.retry_check.grid(row=0, column=1, padx=(14, 0))

        for row, key in enumerate(("flow", "controls", "warning"), start=1):
            style_name = "Focus.TLabel" if key == "controls" else "Tip.TLabel"
            self.local(ttk.Label(content, style=style_name, wraplength=733, justify="left"), key).grid(row=row, sticky="ew", pady=(7 if row == 1 else 3, 0))

        status = self.local(ttk.LabelFrame(content, padding=(10, 5, 10, 7)), "status")
        status.grid(row=4, sticky="nsew", pady=(9, 0))
        status.columnconfigure(0, weight=1)
        status.rowconfigure(1, weight=1)
        self.status_text = ttk.Label(status, wraplength=706, style="Status.TLabel")
        self.status_text.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 3))
        self.log = tk.Text(status, width=1, height=4, wrap="word", bg="white", fg="#1e3755", font=(font, 9), relief="flat", padx=7, pady=4, state="disabled")
        self.log.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(status, orient="vertical", command=self.log.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.log.configure(yscrollcommand=scroll.set)

        bar = ttk.Frame(root, padding=(20, 0, 20, 14))
        bar.grid(row=2, sticky="ew")
        bar.columnconfigure(1, weight=1)
        self.log_button = self.local(ttk.Button(bar, command=self._open_log, state="disabled"), "open_log")
        self.log_button.grid(row=0, column=0, sticky="w")
        self.plan_button = self.local(ttk.Button(bar, command=self.validate), "plan")
        self.plan_button.grid(row=0, column=2, padx=(0, 8))
        self.run_button = self.local(ttk.Button(bar, style="Go.TButton", command=self.run), "start")
        self.run_button.grid(row=0, column=3)

        content.bind("<Configure>", lambda event: self._wrap(event.width))
        root.protocol("WM_DELETE_WINDOW", self._close)

    def _wrap(self, width: int) -> None:
        for widget, key in self.bindings:
            if key in {"flow", "controls", "warning"}:
                widget.configure(wraplength=max(400, width - 40))
        self.status_text.configure(wraplength=max(400, width - 60))

    def _language(self, _event=None) -> None:
        index = self.lang_box.current()
        if 0 <= index < len(LANGUAGES):
            self.lang = LANGUAGES[index]
            self._translate()

    def _translate(self) -> None:
        levy = self.activity.get() == "levy"
        self.root.title(tr(self.lang, "levy_title" if levy else "title"))
        for widget in self.tribute_fields if levy else self.levy_fields:
            widget.grid_remove()
        for widget in self.levy_fields if levy else self.tribute_fields:
            widget.grid()
        for widget, key in self.bindings:
            if levy and key in {"title", "tagline", "flow", "warning", "timeout", "repair"}:
                key = "levy_" + key
            widget.configure(text=tr(self.lang, key))
        self._change_mode()
        self._levy_controls()
        self._render_status()
        self._render_log()

    def _activity_changed(self, *_args) -> None:
        self.status = ("idle", {})
        self._translate()

    def _levy_controls(self, *_args) -> None:
        disabled = self.running or not self.levy_solo.get()
        self.recall_check.state(["disabled" if disabled else "!disabled"])
        for spin in (self.lead_spin, self.lead_retry_spin):
            spin.state(["disabled" if self.running or not self.lead_enabled.get() else "!disabled"])

    def _change_mode(self) -> None:
        mode = self.mode.get()
        count_key = "levy_total" if self.activity.get() == "levy" else "total_rallies"
        self.limit_label.configure(text=tr(self.lang, {"count": count_key, "timed": "hours"}.get(mode, "no_limit")))
        self.limit_entry.configure(textvariable=self.total_rallies if mode == "count" else self.hours,
                                   state="normal" if not self.running and mode in {"timed", "count"} else "disabled")
        if mode == "continuous":
            self.limit_entry.grid_remove()
        else:
            self.limit_entry.grid()
        if mode == "count":
            self.count_check.grid()
        else:
            self.count_check.grid_remove()

    def _hunt_controls(self, *_args) -> None:
        disabled = self.running or not self.tribute_options.mail
        self.hunt_check.state(["disabled" if disabled else "!disabled"])
        self.hunt_spin.state(["disabled" if disabled or not self.hunt_retry.get() else "!disabled"])

    def _rally_options(self) -> None:
        if self.running:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title(tr(self.lang, "tribute_controls").rstrip("…"))
        dialog.transient(self.root)
        dialog.resizable(False, False)
        panel = ttk.Frame(dialog, padding=18)
        panel.grid()
        cfg = self.tribute_options

        def checkbox(row, key, default):
            value = tk.BooleanVar(dialog, value=default)
            ttk.Checkbutton(panel, text=tr(self.lang, key), variable=value).grid(
                row=row, column=0, columnspan=1 if key == "tribute_retry" else 2, sticky="w", pady=5)
            return value

        idle = checkbox(0, "tribute_idle", cfg.check_idle)
        first = checkbox(1, "tribute_first", cfg.first_ship)
        retry = checkbox(2, "tribute_retry", cfg.retry_minutes is not None)
        delay = tk.StringVar(dialog, value=str(cfg.retry_minutes or DEFAULT_TRIBUTE_RETRY_MINUTES))
        controls = ttk.Frame(panel)
        controls.grid(row=2, column=1, sticky="w", padx=(14, 0))
        ttk.Label(controls, text=tr(self.lang, "tribute_delay")).grid(row=0, column=0)
        spin = ttk.Spinbox(controls, width=5, from_=1, to=1440, textvariable=delay)
        spin.grid(row=0, column=1, padx=(6, 0))
        wait = checkbox(3, "tribute_wait", cfg.wait_return)
        recheck = checkbox(4, "tribute_ap", cfg.ap_recheck)
        mail = checkbox(5, "tribute_mail", cfg.mail)
        recall = checkbox(6, "tribute_recall", cfg.recall)
        ttk.Label(panel, text=tr(self.lang, "tribute_hint"), wraplength=490, style="Tip.TLabel").grid(
            row=7, column=0, columnspan=2, sticky="w", pady=(8, 0))
        error = ttk.Label(panel, foreground="#a02727")
        error.grid(row=8, column=0, columnspan=2, sticky="w")

        def sync(*_):
            spin.state(["!disabled" if retry.get() else "disabled"])

        def apply():
            try:
                minutes = int(delay.get()) if retry.get() else None
                self.tribute_options = TributeOptions(idle.get(), first.get(), minutes, wait.get(),
                                                       recheck.get(), mail.get(), recall.get())
            except (ValueError, CycleError):
                error.configure(text=tr(self.lang, "invalid_tribute_retry"))
                return
            dialog.destroy()
            self._hunt_controls()
            self.validate()

        retry.trace_add("write", sync)
        sync()
        buttons = ttk.Frame(panel)
        buttons.grid(row=9, column=0, columnspan=2, sticky="e", pady=(6, 0))
        ttk.Button(buttons, text=tr(self.lang, "cancel"), command=dialog.destroy).grid(row=0, column=0)
        ttk.Button(buttons, text=tr(self.lang, "apply"), command=apply, style="Go.TButton").grid(
            row=0, column=1, padx=(8, 0))
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        dialog.grab_set()

    def _run_controls(self) -> None:
        state = ["disabled" if self.running else "!disabled"]

        def update(parent):
            for child in parent.winfo_children():
                if isinstance(child, (ttk.Entry, ttk.Spinbox, ttk.Radiobutton, ttk.Checkbutton, ttk.Button)):
                    child.state(state)
                update(child)

        update(self.form)
        self.plan_button.state(state)
        self.run_button.state(state)
        self._change_mode()
        self._hunt_controls()
        self._levy_controls()

    def _browse(self) -> None:
        path = filedialog.askopenfilename(parent=self.root, title=tr(self.lang, "launcher"), filetypes=[(tr(self.lang, "exe"), "*.exe")])
        if path:
            self.launch.set(path)

    def _settings(self) -> CycleOptions:
        levy = None
        if self.activity.get() == "levy":
            limit = 0
            retry_minutes = DEFAULT_LEAD_RETRY_MINUTES
            if self.lead_enabled.get():
                try:
                    limit = int(self.lead_limit.get())
                except ValueError as exc:
                    raise CycleError("invalid_lead_limit") from exc
                if not 1 <= limit <= MAX_LEADS_PER_HOUR:
                    raise CycleError("invalid_lead_limit")
                try:
                    retry_minutes = int(self.lead_retry_minutes.get())
                except ValueError as exc:
                    raise CycleError("invalid_lead_retry_minutes") from exc
            levy = LevyOptions(self.levy_solo.get(), self.levy_priority.get(), self.levy_refill.get(),
                               auto_recall=self.levy_solo.get() and self.levy_recall.get(), lead_per_hour=limit,
                               lead_retry_minutes=retry_minutes)
        return params(captain=self.captain.get(), level=self.level.get(), batch=self.batch.get(), mode=self.mode.get(),
                      hours=self.hours.get(), timeout=self.timeout.get(), launch=self.launch.get(),
                      repair_after_rally=self.repair_after_rally.get(), total_rallies=self.total_rallies.get(),
                      strict_count=self.strict_count.get(), hunt_retry=self.hunt_retry.get(),
                      hunt_interval=self.hunt_interval.get(), levy=levy, retry_forever=self.retry_forever.get(),
                      auto_deploy=self.auto_deploy.get(), tribute_jump=self.tribute_jump.get(),
                      tribute=self.tribute_options)

    def _status(self, key: str, **fields: object) -> None:
        self.status = (key, fields)
        self._render_status()

    def _other_targets(self, solo: bool, priority: bool) -> str:
        if solo:
            return tr(self.lang, "levy_both" if priority else "levy_only_solo")
        return tr(self.lang, "levy_only_joint" if priority else "lead_wait_only")

    def _render_status(self) -> None:
        key, stored = self.status
        fields = dict(stored)
        if key in {"plan_result", "levy_plan"}:
            hours = fields.pop("hours")
            total, strict = fields.pop("total_rallies"), fields.pop("strict_count")
            if total is not None:
                duration_key = "duration_strict" if strict else "duration_count"
                if key == "levy_plan":
                    duration_key = "levy_" + duration_key
                fields["duration"] = tr(self.lang, duration_key, target=total)
            else:
                fields["duration"] = tr(self.lang, "continuous") if hours is None else tr(self.lang, "duration_hours", hours=f"{hours:g}")
            if fields.pop("retry_forever", False):
                fields["duration"] += " · " + tr(self.lang, "retry_enabled")
            if key == "levy_plan":
                cfg = fields.pop("levy")
                if cfg.lead_per_hour:
                    parts = [tr(self.lang, "lead_plan", limit=cfg.lead_per_hour, minutes=cfg.lead_retry_minutes)]
                    if cfg.priority:
                        parts.insert(0, tr(self.lang, "levy_priority"))
                    if cfg.solo:
                        parts.append(tr(self.lang, "levy_solo_check"))
                    description = " → ".join(parts)
                else:
                    description = self._other_targets(cfg.solo, cfg.priority)
                fields.update(tasks=description, recall=tr(self.lang, "levy_on" if cfg.auto_recall else "levy_off"),
                              refill=tr(self.lang, "levy_on" if cfg.auto_refill else "levy_off"))
            else:
                retry = fields.pop("hunt_retry_minutes")
                tribute = fields.pop("tribute")
                mail = "tribute_mail_off" if not tribute.mail else "plan_hunt_off" if retry is None else "plan_hunt_on"
                plan = "tribute_plan" if tribute.retry_minutes is not None else "tribute_retry_off"
                fields["hunt_plan"] = tr(self.lang, mail, minutes=retry) + " " + tr(
                    self.lang, plan, minutes=tribute.retry_minutes)
        if key == "running_event":
            fields["message"] = self._event_text(fields.pop("row")) or tr(self.lang, "preparing")
        self.status_text.configure(text=tr(self.lang, key, **fields))

    def validate(self) -> None:
        try:
            cfg = self._settings()
        except CycleError as exc:
            self._status(exc.code)
        else:
            self._status("levy_plan" if cfg.levy else "plan_result", level=cfg.level, batch=cfg.batch_size,
                         hours=cfg.hours, total_rallies=cfg.total_rallies, strict_count=cfg.strict_count,
                         hunt_retry_minutes=cfg.hunt_retry_minutes, levy=cfg.levy, tribute=cfg.tribute,
                         retry_forever=cfg.retry_forever)

    def run(self) -> None:
        if self.running:
            return
        try:
            cfg = self._settings()
        except CycleError as exc:
            self._status(exc.code)
            return
        path = RUNS_DIR / f"{'levy' if cfg.levy else 'tribute'}-cycle-{uuid4().hex[:12]}" / "events.jsonl"
        try:
            path.parent.mkdir(parents=True, exist_ok=False)
        except OSError as exc:
            self._status("start_failed")
            self.events = [{"event": "detail", "detail": str(exc)}]
            self._render_log()
            return
        self.record, self.offset, self.events = path, 0, []
        self.running = True
        self._run_controls()
        self.log_button.configure(state="disabled")
        self._status("starting_worker")
        self._render_log()
        args = ["tribute-cycle", "--execute", "--event-log", str(path), "--owner-pid", str(os.getpid()), *cfg.arguments()]
        # This window remains open and never goes topmost. The worker is
        # responsible for restoring game focus before it uses the desktop.
        threading.Thread(target=_worker, args=(args, self.done), daemon=True, name="tribute-runtime").start()
        self.root.after(600, self._poll)

    def _read_events(self) -> bool:
        if not self.record or not self.record.is_file():
            return False
        added = False
        with self.record.open("rb") as stream:
            stream.seek(self.offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                self.offset += len(line)
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(event, dict):
                    self.events.append(event)
                    added = True
        self.events = self.events[-180:]
        return added

    def _event_text(self, row: dict) -> str:
        row = {"led": 0} | row
        kind = row.get("event")
        key = row.get("code", "runtime_stop") if kind == "stopped" else kind
        if kind == "preparing" and row.get("retry_forever"):
            return tr(self.lang, "retry_enabled") + " · " + tr(self.lang, "preparing")
        if kind == "round_confirmed" and row.get("completion") in ("repair_icon", "victory_mail", "flagship_return"):
            key = row["completion"]
        if kind == "round_submitted" and row.get("activity") in ("solo", "joint", "lead"):
            key = "levy_submit_" + row["activity"]
        if kind in ("levy_wait_departure", "levy_join_back"):
            page = "join_page_" + str(row.get("stage", "unknown"))
            row["page"] = tr(self.lang, page if page in TEXT else "join_page_unknown")
        if kind == "levy_search_retry":
            if row.get("timeouts"):
                key = "levy_target_timeout"
            elif row.get("recall_wait"):
                key = "levy_search_cooldown"
        if kind == "lead_cooldown":
            row["tasks"] = self._other_targets(row.get("solo", False), row.get("priority", False))
        if kind == "round_confirmed" and "solo" in row:
            key = "levy_confirmed"
        if kind == "finished":
            row = {"repairs": 0, "cleanup": 0, "resynced": 0} | row
            if "solo" in row:
                key = "levy_finished"
        if isinstance(key, str) and key in TEXT:
            try:
                return tr(self.lang, key, **row)
            except (KeyError, ValueError, TypeError):
                pass
        return ""

    def _render_log(self) -> None:
        lines = []
        for row in self.events:
            kind = row.get("event")
            message = self._event_text(row)
            if message:
                lines.append(message)
            if row.get("detail") and (kind == "stopped" or self.lang != ENGLISH):
                detail = str(row["detail"])
                lines.append(traditional_text(detail) if self.lang == TRADITIONAL else detail)
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.insert("end", "\n".join(lines))
        self.log.see("end")
        self.log.configure(state="disabled")

    def _poll(self) -> None:
        try:
            updated = self._read_events()
        except OSError:
            updated = False
        try:
            rc, detail = self.done.get_nowait()
        except Empty:
            if updated:
                row = next((e for e in reversed(self.events) if self._event_text(e)), None)
                if row is not None:
                    self._status("running_event", row=row)
                self._render_log()
            self.root.after(800, self._poll)
            return
        try:
            self._read_events()
        except OSError:
            pass
        self.running = False
        self._run_controls()
        final = next((r for r in reversed(self.events) if r.get("event") in {"finished", "stopped"}), None)
        if rc == 0 and final and final["event"] == "finished":
            self._status("levy_finished" if "solo" in final else "finished", **({"repairs": 0, "cleanup": 0, "resynced": 0, "led": 0} | final))
        elif final and final["event"] == "stopped" and final.get("code") in TEXT:
            self._status(final["code"], **final)
        else:
            self._status("start_failed" if rc is None else "worker_error")
        if detail:
            self.events.append({"event": "stopped", "code": "start_failed", "detail": detail})
        if self.record and self.record.exists():
            self.log_button.configure(state="normal")
        self._render_log()

    def _open_log(self) -> None:
        if self.record and self.record.is_file():
            try:
                os.startfile(str(self.record.parent))
            except OSError:
                self._status("worker_error")

    def _close(self) -> None:
        if not self.running:
            self.root.destroy()
        else:
            self._status("close_running")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Traditional Chinese, Simplified Chinese, or English Tribute Vessel settings window.")
    parser.add_argument("--captain", default="", help="Optional initial player name.")
    parser.add_argument("--levy", action="store_true", help="Open the Levy event settings.")
    parser.add_argument("--english", action="store_true", help="Open in English instead of following the Windows display language.")
    args = parser.parse_args(argv)
    ensure_dpi_awareness()
    root = tk.Tk()
    ui = TributeUI(root, captain=args.captain, english=args.english)
    if args.levy:
        ui.activity.set("levy")
    else:
        ui.name_entry.focus_set()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
