<div align="center">

# SPH · Silver Palace Helper

[简体中文](README.md) | **English** | [🤖 AI Setup Guide (Hand Off to Your AI)](AI_SETUP.md)

Windows daily automation assistant for *Silver Palace* (*白银之城*, Simplified Chinese PC client).  
Screen-reading & standard input simulation only. Free and open-source under [GPL-3.0](LICENSE).

</div>

> [!WARNING]
> **Use at your own risk.** SPH is an unofficial, fan-made tool not affiliated with the game developers.  
> Automated gameplay violates the game's Terms of Service / Fair Play policy and may result in account restrictions or bans. Decide carefully before using.

SPH **never reads/writes game memory, never injects code, and contains no anti-cheat bypasses**. Real-money / top-up buttons are strictly blocked, though SPH will spend in-game stamina, leisure trips, gifts, and coins according to your configuration. Watch the first run closely and press **F8** at any time to stop immediately.

![Itinerary Queue UI](assets/readme/queue.png)

## Features

Clicking **Start Itinerary** launches the game (or safely returns to the overworld from any menu), checks your resources, and runs enabled tasks in order:

| Task | Description | In-Game Cost |
| --- | --- | --- |
| Stamina / Trials (`training`) | Runs weekly bosses first, then spends remaining stamina on chosen dungeons | Stamina |
| Estate Dispatch (`estate`) | Collects estate income, claims assist rewards, and re-dispatches | None |
| Coffee Workshop (`coffee`) | Automated coffee-making minigame | Leisure trips (optional) |
| Red Vine (`vine`) | Automated card game (Repeat / Continuous Challenge / Advance modes; instant mid-match takeover) | Leisure trips (claiming disabled by default) |
| Partner Gifts (`gift`) | Sends preferred gifts to selected characters; optional shop restock | Gifts & in-game coins |
| Daily Rewards (`rewards`) | Claims activity milestones, Battle Pass tasks, stage plans, and mail | None by default |
| Hilbert Hotel (`hotel`) | Card picking, combat, door navigation, supply shop, checkout, and weekly rewards | In-run vouchers only (optional stamina incentive switch, off by default) |

- Drag to reorder tasks, toggle any item on/off, switch between **multiple profiles** (no credentials stored), and toggle **English / 简体中文** UI live without restarting.
- Run individual steps from the **Single Task** tab (plus helpers for auto-combat, dialogue skipping, and quest following).
- **Anti-capture Bounding-Box Overlay & Visual Servoing**: Press `F12` to toggle live detection boxes (`WDA_EXCLUDEFROMCAPTURE`, invisible to screen capture) alongside continuous move-and-turn navigation with visual stuck recovery.
- **Unattended Reliability**: Single-instance mutex, anti-sleep, per-step failure policies (`stop`/`skip`/`continue`), frame-freeze & repeated-click stuck detection, post-run actions (`close_game`/`shutdown`/`sleep`/`hibernate`), unified exit codes, and `--from <step>` resume for [AUTO-MAS](https://github.com/AUTO-MAS-Project/AUTO-MAS).
- **Diagnostics & Updater**: Auto-archives deduplicated unknown screens, one-click UID-masked diagnostic zip export, and non-blocking GitHub Release update checks.

![Single Task UI with demo data](assets/readme/single.png)

## Requirements

- **OS & Client**: Windows 10/11 (x64), *Silver Palace* Simplified Chinese PC client, default keybindings.
- **Window**: 16:9 aspect ratio, at least `1280 × 720`, kept visible in the foreground while running.
- **Prerequisites**: Unlock dungeon teleport waypoints manually before farming; login and CAPTCHAs must be completed manually.

## Quick Start

### Option 1: Portable Release (Recommended)

1. Download the latest `SPH-v*.zip` from [Releases](https://github.com/Lee-creator246/SPH/releases) and extract it to an **ASCII-only path** (e.g., `D:\SPH`, as some OCR runtimes fail on non-ASCII paths).
2. Double-click `SPH.exe` and accept the UAC elevation prompt (required to send input to an elevated game window).
3. Configure your tasks in the GUI and click **Start Itinerary**.

### Option 2: Let an AI Assistant Configure It for You

Hand this repository URL to any AI coding assistant (Antigravity, Claude Code, Cursor, Codex, etc.) and ask:

> Read `AI_SETUP.md` in `https://github.com/Lee-creator246/SPH` and help me install, configure, and self-test SPH on my machine.

See [AI_SETUP.md](AI_SETUP.md) for the complete AI-oriented playbook.

### Option 3: Run from Source (Python 3.12)

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install --no-deps -r requirements.txt
.\.venv\Scripts\python -X utf8 -m unittest discover
.\.venv\Scripts\python -X utf8 app.py --self-test
.\.venv\Scripts\python -X utf8 app.py
```

## Hotkeys

| Key | Action |
| --- | --- |
| `F12` | Cycle overlay mode (`off` / `status` / `debug_boxes`, capture-excluded) |
| `F10` | Pause / resume (also pauses the game via `Esc` during combat) |
| `F8` | Emergency stop and release all held keys |

## Reporting Issues

Open an issue on [GitHub Issues](https://github.com/Lee-creator246/SPH/issues) with your SPH version, game resolution, task name, and failure step. Logs are stored in `logs/` and failure screenshots in `runtime/fail/`.

> [!IMPORTANT]
> Always double-check logs and screenshots before uploading to make sure no UID, nickname, account info, or personal local path is exposed.

## License & Credits

Licensed under [GPL-3.0](LICENSE). Third-party libraries and attributions are listed in [THIRD_PARTY.md](THIRD_PARTY.md). All game trademarks, characters, and assets belong to their respective owners.
