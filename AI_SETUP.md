# SPH · AI 全程配置与排障指南 / AI Setup & Operations Guide

> **给人类用户 / For Human Users**：只需把本仓库链接发给你的 AI 助手（Antigravity、Claude Code、Cursor、Codex 等），说一句「按 `AI_SETUP.md` 帮我安装并配置 SPH」即可。  
> **For AI Agents**：This file is the canonical machine-readable playbook for installing, configuring, verifying, troubleshooting, and contributing to **SPH (Silver Palace Helper)**. Follow the safety rules strictly.

---

## 1. 安全与隐私红线 / Safety & Privacy Rules (Mandatory)

1. **绝不触碰真钱 / Never spend real money**：严禁绕过 `sph/game.py` 中的 `MONEY` 充值拦截，严禁替用户点击充值、月卡购买、付费解锁或人机验证/登录。
2. **启动前告知用户 / Inform before running live**：实机运行会接管键鼠并弹出 Windows 管理员权限（UAC）提示，**必须在启动前征得用户同意**。
3. **保护隐私 / Zero PII leakage**：向用户汇报、提交 Issue 或 PR 时，严禁泄露真实 UID、账号、昵称、手机号、个人邮箱或用户本机隐私路径；严禁把 `config/`、`state/`、`logs/`、`runtime/`、`cache/` 提交进 git。
4. **合法边界 / Scope**：仅通过截图 + OCR + 标准键鼠输入操作，禁止读内存、注入或修改游戏文件。

---

## 2. 环境检查与安装 / Environment Setup

### 2.1 便携版（普通用户首选 / Portable Release）
- 从 `https://github.com/Lee-creator246/SPH/releases` 下载最新 `SPH-v*.zip`。
- **必须解压到纯英文路径**（如 `D:\SPH`，避免 OpenVINO / ONNX OCR 无法加载含中文路径的模型）。
- 目录结构：
  - `SPH.exe`：带管理员清单的启动器（双击即用）
  - `python/`：内置 Python 3.12 环境
  - `app/`：程序源码，运行后自动生成 `app/config/`、`app/state/`、`app/logs/`、`app/runtime/fail/`

### 2.2 源码版（开发者/自定义调试 / From Source）
要求 Windows 10/11 x64 + Python 3.12：

```powershell
git clone https://github.com/Lee-creator246/SPH.git
cd SPH
python -m venv .venv
.\.venv\Scripts\python -m pip install --no-deps -r requirements.txt
```

### 2.3 验证安装是否正常 / Verification (No Game Needed)
> 注意：本仓库使用 Python 标准库 **`unittest`**，不要默认调用 `pytest`。

```powershell
# 1. 运行全套离线单元测试
.\.venv\Scripts\python -X utf8 -m unittest discover

# 2. 运行程序自检（确认 Qt 字体、OCR 模型、配置加载均正常；不要设 QT_QPA_PLATFORM=offscreen）
.\.venv\Scripts\python -X utf8 app.py --self-test
```
看到 `SPH 自检通过` 即表示环境完好。

---

## 3. 帮用户配置任务 / Configuring `config/dragon.json`

用户可以通过 GUI 界面配置，也可以由 AI 询问用户偏好后直接编辑 `config/dragon.json`（便携版在 `app/config/dragon.json`）。

### 3.1 核心任务 ID 与参数速查

| 任务 `id` | 中文名 | 关键参数（`params`）与默认值 | 说明 |
| --- | --- | --- | --- |
| `launch` | 启动游戏 | `{}`（内置，自动优先执行） | 支持冷启动、热更新等待、小月卡领取；游戏已开着停在未知界面时会自动安全退回大世界 |
| `survey` | 资源盘点 | `{}` | 速览精力、空闲行程、周本、旅馆积分、活跃度 |
| `training` | 清体力 | `weekly: true`, `weekly_name`, `name: "资金筹集"`, `double: true`, `reserve: 0`, `auto_combat: true` | 刷副本前需先手动解锁传送点 |
| `estate` | 房产派遣 | `{}` | 收收益、领协助奖励、一键续派 |
| `coffee` | 咖啡工坊 | `mode: "daily"`, `claim: true`, `rounds: 1`, `budget: 20` | `claim: false` 可不花空闲行程 |
| `vine` | 红藤秘弈 | `mode: "repeat"`, `rounds: 1`, `claim: false`, `budget: 5`, `retry_loss: true` | 默认不领奖、不花空闲行程 |
| `gift` | 同谋赠礼 | `tier: "gold"`, `each: 3`, `restock: true`, `coins: 90000`, `first`/`second`/`third` | 会消耗礼物与古董币，开启前向用户确认预算与角色顺序 |
| `rewards` | 领取日常奖励 | `mail: true`, `coffee: false`, `consumable: false` | 领活跃度、侦探行令、阶段计划、邮件 |
| `hotel` | 希尔伯特旅馆 | `level: "glory"`, `difficulty: 0`, `runs: 3`, `claim: true`, `minutes: 60`, `heal: true`, `shop: true`, `assist: true`, `incentive: false`, `incentive_double: false`, `incentive_budget: 60` | `difficulty: 0` 表示沿用游戏当前选择；`incentive`（消耗精力领住宿激励）默认关闭，开启前需用户确认 |

全局顶层字段：
- `close_game` (`bool`, 默认 `false`)：一条龙全部完成后是否关闭游戏
- `close_on_fail` (`bool`, 默认 `false`)：失败时是否也关闭游戏（仅 `close_game: true` 生效）
- `reset_hour` (`int`, 默认 `5`)：日常刷新小时（北京时间）

### 3.2 帮用户配置的标准对话步骤（给 AI）
1. 询问用户游戏启动器路径是否已安装（SPH 会自动查找官方启动器，找不到时再在设置页指定）。
2. 询问用户每天想自动做哪几项（如清体力副本名、是否刷周本、是否开启旅馆、旅馆是否消耗精力领住宿激励、是否送礼及送给哪三位角色、做完要不要关游戏）。
3. 写入或更新 `config/dragon.json`，跑一次 `app.py --self-test` 确认 JSON 合法无报错。
4. 告知用户：游戏需设为 **16:9（至少 1280×720）简体中文默认键位**，首次运行在旁观察，`F10` 暂停/继续、`F8` 立即停止。

---

## 4. 命令行与调度器接入 / CLI Usage (AUTO-MAS Compatible)

```powershell
# 跑完整一条龙并在结束后退出程序（不关游戏）
python -X utf8 app.py -t 一条龙 -e --no-close-game

# 只跑指定步骤（忽略开关配置，不修改用户设置）
python -X utf8 app.py -t 一条龙 --only launch,hotel --force -e --no-close-game
```

常用参数：
- `-t 一条龙`：自动开始运行一条龙
- `--only a,b`：仅执行指定任务 ID（逗号分隔）
- `--force`：忽略今天已完成的记录强制再跑一次
- `-e` / `--exit`：跑完自动退出 SPH 窗口
- `--close-game` / `--no-close-game`：临时覆盖结束后是否关闭游戏

> 若游戏以管理员权限运行，命令行启动 SPH 也必须提权（PowerShell 使用 `-Verb RunAs -PassThru` + `$p.WaitForExit()`）。

---

## 5. 快速排障指引 / Troubleshooting Playbook

当用户反馈某一步失败时，AI 按以下顺序定位（避免盲猜）：
1. **看日志**：先读 `logs/YYYY-MM-DD.log` 末尾，定位失败步骤、报错信息及 `WARNING`（已包含窗口遮挡、鼠标偏移、重试次数等诊断信息）。
2. **看失败截图**：到 `runtime/fail/` 找时间戳对应的 `YYYYMMDD-HHMMSS-<step>.jpg`，确认当时停在什么画面。
3. **常见根因速查**：
   - `游戏是用管理员权限打开的` → 未以管理员权限运行 SPH。
   - `窗口大小不对` / 识字漂移 → 游戏分辨率非 16:9 或小于 `1280×720`，或系统缩放下游戏窗口被遮挡。
   - `点击位置被其他窗口遮挡` → 有非穿透置顶窗口盖住游戏（SPH 自带透明悬浮窗已自动跳过）。
   - 高负载下识字超时 → `sph/game.py` 中 `Game.FRESH = 3.5`，如低配电脑仍频繁触发旧图重试，可先关闭后台高占用程序。
   - 中文路径报错 → 将便携包移至纯英文路径。
4. **先离线重现再改代码**：拿 `runtime/fail/` 截图用 `sph.reading.Reader` 与 `sph.pages.recognize` 离线复现，修改后补单元测试并跑通 `python -X utf8 -m unittest discover`。
