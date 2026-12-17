# 贡品船循环与征缴活动 / Tribute Vessel Runner & Levy Event

A Windows tool for Foundation: Galactic Frontier. Tribute Vessel supports the **Traditional Chinese and English** game clients. The optional **Levy event** uses the Traditional Chinese game client and the first flagship shown in the [workflow guide](docs/tribute-loop.md).

脚本把游戏客户区调整为 1920×1080，按需使用已有药水，核对贡品船等级并发起集结，按新扳手或新战报确认结算，最后按设置维修。支持定时、总次数上限和持续运行，不会购买道具。

在「任务」中可切换到**征缴活动**：首舰独立出击，优先加入带星的联合征缴舰队，空闲时单打 30 级征缴舰。活动仅支持繁体中文游戏。找不到目标时可启用自动召回首舰（默认关闭），每 20 分钟最多 2 次，冷却期间继续搜寻和检查集结。用 `FoundationTributeRunner.exe --levy` 可直接打开活动设置，不会自动出击。

**断流行动**默认关闭。在征缴活动中勾选后，可设置滚动一小时最多主动集结 1–60 次。先检查带星集结，再找列表最右端的最低等级舰队主动集结，最后单打。明确提示不同星系时，先跃迁，核对抵达和目标后才发起集结。贡品船有单独的跃迁开关。

**一键上阵与异常重试**默认开启。繁中游戏提示「上陣戰艦」时，核对首舰空位后补齐并退出舰队页。遇到导航问题会尝试从星图继续，保留上限和已完成次数；未知页面只等待，断线或未确认的消费不会自动重发。详见[操作说明](docs/tribute-loop.md)。

## 下载 / Download

在 [GitHub Releases](https://github.com/David-Lzy/foundation.game_audoguild/releases/latest) 下载 `FoundationTributeRunner-*-win-x64-setup.exe`。这是 Windows 10/11 x64 的单文件离线安装包，内含 Python 运行时和 OCR 模型。可以选择安装路径，并按需勾选「创建桌面快捷方式」（新安装默认不勾选）。也可从开始菜单打开 **Foundation Tribute Runner**。安装需要管理员确认；启动界面不会操作游戏。

Download the single Windows x64 setup EXE from [GitHub Releases](https://github.com/David-Lzy/foundation.game_audoguild/releases/latest). It bundles Python and the OCR models. Choose the install folder and optionally create a desktop shortcut. The Start menu shortcut is always installed.

安装包目前没有代码签名。可用 `Get-FileHash -Algorithm SHA256` 与 Releases 的 `SHA256SUMS.txt` 核对下载。

## Run from source / 从源码运行

In a PowerShell window opened in this repository:

```powershell
python -m venv .venv-tribute
& '.\.venv-tribute\Scripts\python.exe' -m pip install -e .
.\tools\tribute-ui.cmd
```

1. Open the game and return to the star map. Use either Traditional Chinese or English in the game's **Text Language** settings.
2. Choose a task. For Tribute, fill in the nickname without its alliance tag, local vessel level and batch size. For Levy (Traditional Chinese game), choose starred rallies, leading event rallies, solo attacks, or a combination in that priority order. Leading is off by default; configure 1–60 per rolling hour. It includes a verified jump if the game reports a different system. Choose a stop mode.
3. Use **Preview settings** to review the numbers and **Start** to run. The launcher offers Simplified Chinese, Traditional Chinese, and English and defaults to the matching Windows display language, or English for other languages. This does not change the game language.

Navigation retries and prompted auto-deployment for the first fleet are enabled by default. The new jump and deployment controls recognize the Traditional Chinese game. Unknown screens are not clicked; disconnects and unverified orders are not automatically replayed.

要手动操作游戏，请先用 **F9** 正常收尾或 **F8** 急停。运行中游戏失去焦点时，脚本会在键鼠空闲后尝试拉回前台。正式运行会消耗已有体力、药水和维修模组。请先查看游戏条款。

See [使用说明 / Full usage](docs/tribute-loop.md) for the no-spend previews, hotkeys, and count-limit behavior, or [打包说明 / Build the installer](docs/windows-build.md) to build your own EXE.

License: GPL-3.0-or-later. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
