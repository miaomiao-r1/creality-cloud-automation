<div align="center">

<img src="ui/logo.svg" width="96" height="96" alt="Creality Cloud Automation Logo" />

# Creality Cloud Automation

**创想云自动化控制台 · 每日签到 / 批量抽奖 / 库存与下架雷达 / 零依赖 Web UI**

[![Release](https://img.shields.io/github/v/release/miaomiao-r1/creality-cloud-automation?style=flat-square&label=Windows%20%E5%85%8D%E8%A3%85%E7%89%88&color=10B981)](https://github.com/miaomiao-r1/creality-cloud-automation/releases/latest)
[![Python](https://img.shields.io/badge/Python-3.8%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-10B981?style=flat-square)](#项目用途与核心特性)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Cross--Platform%20Core-0EA5E9?style=flat-square)](#部署方式)
[![Target](https://img.shields.io/badge/Site-crealitycloud.cn-38BDF8?style=flat-square)](https://www.crealitycloud.cn/)
[![License](https://img.shields.io/badge/License-MIT-FBBF24?style=flat-square)](LICENSE)

[界面预览](#界面预览) · [用途与特性](#项目用途与核心特性) · [快速上手](#快速上手与日常用法) · [部署方式](#部署方式) · [AI 一键部署提示词](#ai-一键部署提示词) · [回归测试](#回归测试) · [安全说明](#安全与系统行为说明)

</div>

> [!WARNING]
> **使用前必读：[合规与风险说明](docs/合规与风险说明.md)**
>
> 本项目**非官方工具**，通过调用创想云网页端接口实现自动化。使用它意味着你接受：
> **账号可能被限流或封禁（不可逆）**、**积分与抽奖消耗后无法追回**、**接口随时可能失效**。
> 项目未对平台用户协议做条款级核查，**是否合规需你自行判断**。不认同请勿使用。

> [!IMPORTANT]
> **默认安全姿态**：自动兑换（`auto_buy`）在所有模板与新增商品中**默认关闭**。开启前请确认你清楚将消耗多少积分。
> 本项目支持最多 **5 个个人/家庭账号本地隔离管理**（单面板单视图切换 + 错峰签到 + 单通道共享商品监控）；**不提供**大规模账号池/轮换、跨账号并发抽奖/助力、代理池/IP 轮换、验证码绕过、接口签名破解或托管服务，也不接受相关 PR。

> ⭐ **如果这个项目帮到了你，欢迎点一下右上角的 Star！** 也是我持续维护和更新的最大动力。

---

## 界面预览

> 以下截图与动图均由本机真实前端页面配合**脱敏演示数据**渲染生成，未包含任何真实账户凭证、收件信息或个人记录。

<div align="center">
  <img src="docs/assets/demo.gif" width="880" alt="Creality Cloud Automation 控制台演示动图" />
  <p><sub>操作流程演示：首次沙盒扫码登录 → 控制台总览 → 监控与收货地址弹窗切换 → 批量抽奖中心</sub></p>
</div>

<details open>
<summary><b>展开查看高清功能截图（主控制台 / 监控与地址预览 / 批量抽奖中心）</b></summary>

<br />

| 主控制台总览（签到引擎 · 库存雷达 · 通知开关 · 计划任务） |
| :---: |
| ![主控制台总览](docs/assets/dashboard.png) |

| 监控商品管理（收货地址预览切换 · 商品下架警示与监测时间） |
| :---: |
| ![监控与收货地址预览](docs/assets/watch-and-address.png) |

| 批量抽奖中心（拟人/极速节奏 · 奖池 / 本次结果 / 历史获得奖品） |
| :---: |
| ![批量抽奖中心](docs/assets/lottery.png) |

</details>

---

## 项目用途与核心特性

面向国内创想云（`crealitycloud.cn` / 创想商城）的轻量本地自动化工具集，主打 **每日防断签**、**补货与下架雷达提醒**、**批量抽奖效率提升**，并提供零第三方依赖的本地深色 Web 控制台。

> **适用范围说明**：本工具当前仅针对国内版创想云 `https://www.crealitycloud.cn`（及官方领奖页 `share.crealitycloud.cn`），不适用于海外站 `crealitycloud.com`。

### 核心能力

- 🔐 **首次打开引导登录与多账号隔离管理**（[`account_store.py`](account_store.py) + [`auth_manager.py`](auth_manager.py)）：无需手动翻找 Cookie，直接点击按钮打开独立 Edge / Chrome 登录窗口完成创想云登录，自动识别校验并保存至隔离目录 `accounts/<uid>/`（最多支持 5 个个人/家庭账号，各账号独立 `device_id`、监控目标、收货地址与日志）；面板同一时刻只展示并操作当前选中账号，支持顶部一键切换与防串号校验。
- 📅 **多账号错峰每日自动签到**（[`creality_checkin.py`](creality_checkin.py)）：每日随机打乱启用签到的账号顺序，账号间随机错峰 3–12 分钟依次签到，单号凭证失效不阻塞其余账号；支持 `--account <uid>` 单号调试与面板修改计划任务时间。
- 📡 **单通道共享商品雷达**（[`watch_goods.py`](watch_goods.py)）：无论添加几个账号，每轮仅使用**一个主监控通道账号**拉取一次商品目录（1x 请求频率，主通道失效时自动故障转移），汇总后按账号隔离判定下架/到货、发送带账号备注的通知，并支持按项独立开启自动购买（多号重叠开启时错峰 3–8 秒依次下单）。
- 📦 **收货地址预览与按项自动兑换**（[`watch_goods.py`](watch_goods.py) + [`ui_server.py`](ui_server.py)）：控制台直观展示当前使用的收货地址，支持在已同步地址间快速切换（或默认跟随官网设置）与一键直达官网地址管理页；支持按商品单独启停自动兑换（默认全部关闭），自带每日尝试上限、冷却保护与成功后自动停买机制。
- 🎟️ **安全批量抽奖**（[`lottery.py`](lottery.py)）：按「**奖池 / 本次结果 / 历史获得奖品**」标签页清晰查看活动信息与中奖记录；默认采用拟人随机间隔（5–9 秒，覆盖前端动画时长），可选「去除动画时长（更快）」（0.8 秒/次）并在启动前弹出风险提示；单次最多 100 次，支持随时停止、异常即停不盲目重试。
- 🖥️ **零依赖本地深色 Web 控制台**（[`ui_server.py`](ui_server.py) + [`ui/index.html`](ui/index.html)）：纯 Python 标准库提供 `http://127.0.0.1:8765` 本地可视化面板，提供 Windows 免安装便携版（内置官方 Python Embeddable 运行时），普通用户解压双击即可使用。

---

## 快速上手与日常用法

### 方式一：Windows 免安装便携版（最推荐，免装 Python）

适合所有普通 Windows 用户，无需提前安装 Python 或配置命令行环境：

1. 前往本仓库 [**Releases 页面**](https://github.com/miaomiao-r1/creality-cloud-automation/releases/latest) 下载最新的 `creality-cloud-automation-v*-win64-portable.zip`（可配合 `SHA256SUMS.txt` 校验文件完整性）。
2. 将压缩包解压到任意本地目录（目录内已自带 `runtime/` 官方精简运行时）。
3. 双击 [`start_ui.bat`](start_ui.bat)，浏览器会自动打开 `http://127.0.0.1:8765`：
   - 首次使用时界面自动弹出 **创想云登录引导页**，点击 **「打开创想云登录窗口」** 完成官网登录；
   - 登录校验成功后，程序自动保存本地 `config.json` 并**自动进入主 UI 界面**；
   - 首次登录完成时，若本机尚未存在同名任务，控制台会自动创建当前用户级后台计划任务（`CrealityDailySignin` 每日 `08:30` 自动签到、`CrealityGoodsWatch` 每 5 分钟静默监控库存，均指向当前目录的 `runtime\pythonw.exe`），并在主界面顶部明确告知，支持随时**一键清除**或**切换目录**。

### 方式二：源码启动（需本机 Python 3.8+）

1. 确保本机已安装 **Python 3.8+**（无需运行 `pip install`，全项目仅依赖 Python 标准库）。
2. 克隆或下载源码后，双击 [`start_ui.bat`](start_ui.bat) 或在根目录执行：
   ```bash
   python ui_server.py
   ```
3. 浏览器打开 `http://127.0.0.1:8765` 完成登录引导即可（传入 `--no-open` 可仅启动服务不自动弹浏览器）。若本机无 Edge / Chrome 或需要远程无头使用，可展开引导页下方的 **「手动粘贴凭证」**，或提前参考 [`config.example.json`](config.example.json) 填写。

### 方式三：命令行独立运行各模块

- **每日签到**（或直接运行 [`signin.bat`](signin.bat)）：
  ```bash
  python creality_checkin.py --check   # 仅查询今日签到状态，不执行签到
  python creality_checkin.py           # 执行一轮签到（默认含随机延迟与重试）
  ```
- **商品库存与下架雷达**（首次运行会自动从 [`goods_watch.example.json`](goods_watch.example.json) 初始化安全默认配置 `goods_watch.json`，默认 `auto_buy: false`、`notify_enabled: true`、`targets: []`）：
  ```bash
  python watch_goods.py --test-toast   # 测试 Windows 系统 Toast 通知
  python watch_goods.py --test-popup   # 测试置顶提醒浮窗
  python watch_goods.py --once         # 按节流/退避策略执行单轮检查（适合计划任务）
  python watch_goods.py                # 前台常驻轮询
  ```
- **Web 控制台常用参数**：
  ```bash
  python ui_server.py --no-open        # 仅监听 127.0.0.1:8765，不自动打开浏览器
  ```

### 关键本地配置文件（均已加入 `.gitignore`）

| 文件 / 目录 | 来源模板 | 说明 |
| --- | --- | --- |
| `accounts/registry.json` | 自动生成 | 隔离账号索引、备注、当前激活视图、主监控通道与各账号签到/监控开关（**绝不存 `model_token`**）。 |
| `accounts/<uid>/config.json` | [`config.example.json`](config.example.json) | 对应账号独立的 `model_token`、`model_user_id`、独立 `device_id`、`random_delay_minutes`。旧版根目录 `config.json` 首次启动时会自动迁移并清理重复明文。 |
| `accounts/<uid>/goods_watch.json` | [`goods_watch.example.json`](goods_watch.example.json) | 对应账号独立的监控目标 `targets`、通知开关 `notify_enabled`、轮询策略与 `address_id`（默认 `auto_buy: false`）。 |
| `accounts/watch_channel_state.json` | 自动生成 | 单通道共享监控的全局节流与退避状态。 |

---

## 部署方式

### 方式一：Windows 免安装开箱即用（最简单）

1. 从 [Releases](https://github.com/miaomiao-r1/creality-cloud-automation/releases/latest) 下载 `win64-portable.zip` 并解压；或克隆源码到本地目录：
   ```bash
   git clone https://github.com/miaomiao-r1/creality-cloud-automation.git
   cd creality-cloud-automation
   ```
2. 双击 [`start_ui.bat`](start_ui.bat) 启动控制台。
3. 在自动弹出的浏览器页面中完成一次创想云登录，即可开始使用全部功能。

### 方式二：Windows 计划任务长期后台静默部署

- **自动方式（推荐）**：在 Windows 下通过 Web 控制台完成首次登录时，若系统中尚不存在 `CrealityDailySignin` / `CrealityGoodsWatch`，程序会自动为当前项目目录注册这两个当前用户级后台任务并在页面顶部横幅明确告知；若检测到系统已存在指向其他目录的同名任务，则**不会静默覆盖**，而是提示由您选择切换到当前目录、保持原样或一键清除。
- **Web 管理**：主控制台「Windows 后台计划任务」控制条支持查看就绪状态、**一键创建 / 补齐 / 切换目录**以及**一键清除计划任务**（退出登录时也可勾选一并清除）；每日签到触发时间可在「每日签到引擎」卡片直接修改。
- **手动 / 脚本注册备用命令**：若需要无界面手动注册，可在项目根目录下以**普通用户 PowerShell** 执行（便携版请将 `$PythonW` 指向 `.\runtime\pythonw.exe`，虚拟环境指向 `.\venv\Scripts\pythonw.exe`）：

```powershell
$RepoDir = (Get-Location).Path
$PythonW = if (Test-Path "$RepoDir\runtime\pythonw.exe") { "$RepoDir\runtime\pythonw.exe" } else { (Get-Command pythonw.exe).Source }

# 1. 每日定时签到任务：CrealityDailySignin（默认每天 08:30 静默运行）
$SignAction = New-ScheduledTaskAction -Execute $PythonW -Argument "`"$RepoDir\creality_checkin.py`"" -WorkingDirectory $RepoDir
$SignTrigger = New-ScheduledTaskTrigger -Daily -At 08:30
Register-ScheduledTask -TaskName "CrealityDailySignin" -Action $SignAction -Trigger $SignTrigger -Description "创想云每日自动签到" -Force

# 2. 商品库存雷达任务：CrealityGoodsWatch（每 5 分钟触发一次，实际请求间隔由脚本内防风控节流控制）
$WatchAction = New-ScheduledTaskAction -Execute $PythonW -Argument "`"$RepoDir\watch_goods.py`" --once" -WorkingDirectory $RepoDir
$WatchTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName "CrealityGoodsWatch" -Action $WatchAction -Trigger $WatchTrigger -Description "创想云商城库存监控" -Force
```

> 提示：可在 Web 控制台「每日签到引擎」卡片中直接调整 `CrealityDailySignin` 的触发时间并点击保存；也可随时点击界面上的「停止面板」关闭 Web 服务，不会影响后台计划任务运行。

### 方式三：Linux / macOS 或无桌面环境轻量部署

核心逻辑（签到、抽奖、商品监控、Web 面板 HTTP 服务）均为跨平台纯 Python 标准库实现：

1. 将 [`config.example.json`](config.example.json) 复制为 `config.json` 并填入 `model_token` 和 `model_user_id`（或启动 `python3 ui_server.py --no-open` 后在浏览器通过「手动粘贴凭证」完成登录）。
2. 复制 [`goods_watch.example.json`](goods_watch.example.json) 为 `goods_watch.json` 并添加需要监控的商品 ID。
3. 通过 `crontab -e` 配置定时任务：
   ```cron
   # 每天 08:30 执行签到（日志写入 signin.log）
   30 8 * * * cd /path/to/creality-cloud-automation && /usr/bin/python3 creality_checkin.py >> signin.log 2>&1

   # 每 5 分钟触发一次库存检查（脚本内置节流与退避控制）
   */5 * * * * cd /path/to/creality-cloud-automation && /usr/bin/python3 watch_goods.py --once
   ```

> 注意：Windows 系统 Toast 通知、置顶提醒浮窗及 Windows 计划任务面板联动仅在 Windows 环境下生效；Linux / macOS 下建议通过 Web 面板和日志文件查看运行状态。

---

## AI 一键部署提示词

如果你正在使用 **Antigravity / Cursor / Claude Code / Windsurf / Codex** 等 AI 编程助手，可以直接把下面整段提示词发给 AI，让它帮你完成环境自检、回归测试、计划任务部署并拉起登录界面。

### Windows 一键部署 Prompt（可直接复制发送给 AI）

```text
请帮我在当前工作目录部署并验证 Creality Cloud Automation（创想云自动化控制台）。

请严格按以下顺序执行：
1. 检查当前环境的 Python 运行时（优先使用目录内 runtime\python.exe，否则检查系统 Python 3.8+）以及本机是否安装 Microsoft Edge 或 Chrome；本项目纯标准库实现，不要创建多余第三方依赖安装命令。
2. 运行全部 12 个本地桩回归测试确认代码健康：
   - python -B tests/test_auth_flow.py
   - python -B tests/test_backoff_jitter.py
   - python -B tests/test_boost.py
   - python -B tests/test_buy_address.py
   - python -B tests/test_delisted_watch.py
   - python -B tests/test_lottery_batch.py
   - python -B tests/test_multi_account.py
   - python -B tests/test_notify_no_window.py
   - python -B tests/test_notify_toggle.py
   - python -B tests/test_risk_hardening.py
   - python -B tests/test_scheduled_tasks.py
   - python -B tests/test_target_autobuy.py
3. 确保 goods_watch.json 如缺失则通过 watch_goods.ensure_watch_cfg() 初始化为安全默认值（必须保持 auto_buy=false，绝不能擅自开启任何商品的自动购买）。
4. 询问我是否需要注册 Windows 计划任务（CrealityDailySignin 每日 08:30 签到、CrealityGoodsWatch 每 1 分钟触发 --once 并由内部 _next_check 抖动节流）；若未提前注册，后续在 Windows Web 控制台首次登录成功后也会自动创建并提示，且支持页面一键清除。
5. 保持 Web 控制台仅绑定 127.0.0.1:8765（禁止暴露到 0.0.0.0 或公网），不要提交或打印 config.json 中的任何 model_token。
6. 最后运行 start_ui.bat（或 python ui_server.py）打开 http://127.0.0.1:8765，指导我在首次引导页面点击“打开创想云登录窗口”完成 crealitycloud.cn 登录并自动跳转到主界面。
```

### Linux / macOS 轻量部署 Prompt（可选）

```text
请帮我在当前 Linux/macOS 环境部署 Creality Cloud Automation：
1. 检查 python3 >= 3.8 并逐一运行 tests/ 下全部 12 个回归测试（tests/test_*.py）。
2. 初始化 goods_watch.json（保持 auto_buy=false），不要暴露 127.0.0.1:8765 以外的监听地址。
3. 帮我生成并核对 crontab 条目：每天 08:30 运行 creality_checkin.py，每 1 分钟运行 watch_goods.py --once（由内部 _next_check 节流）。
4. 启动 python3 ui_server.py --no-open，并提示我在需要配置凭证时访问本地面板通过“手动粘贴凭证”验证登录。
```

---

## 项目结构

```text
creality-cloud-automation/
├── .github/
│   └── workflows/
│       └── release-portable.yml  # GitHub Actions 自动测试并打包 Windows 免安装便携版
├── account_store.py                # 多账号隔离目录管理、注册表与旧版配置自动迁移
├── auth_manager.py               # 首次登录引导、浏览器 CDP Cookie 捕获与凭证管理
├── creality_checkin.py           # 每日自动签到脚本（支持 --check 与随机延迟重试）
├── lottery.py                    # 签到批量抽奖逻辑与异常保护
├── watch_goods.py                # 商城库存与下架雷达、防风控退避、通知开关与可选下单
├── ui_server.py                  # 仅绑定 127.0.0.1:8765 的本地 Web 控制台服务端
├── ui/
│   ├── index.html                # 深色控制台单页应用（含首次登录引导门禁）
│   ├── logo.svg                  # 项目品牌矢量图标
│   └── favicon.ico               # 网页图标
├── docs/
│   ├── assets/                   # 脱敏界面截图、demo.gif 与 Social Preview 封面图
│   └── 项目树.md                  # 维护文件清单
├── tests/                        # 12 个纯标准库本地桩回归测试
├── start_ui.bat                  # Windows 启动 Web 控制台入口（自动识别 runtime/venv）
├── signin.bat                    # Windows 单次签到入口
├── start_watch.bat               # Windows 静默启动监控入口
├── config.example.json           # 凭证配置模板
└── goods_watch.example.json      # 商品监控配置模板
```

---

## 回归测试

`tests/` 目录包含 12 个纯标准库回归测试（所有外部接口与浏览器调试连接均为本地桩替换，**不会发起真实网络请求、不会消耗抽奖次数、不会修改仓库根配置**）：

```bash
python -B tests/test_auth_flow.py
python -B tests/test_backoff_jitter.py
python -B tests/test_boost.py
python -B tests/test_buy_address.py
python -B tests/test_delisted_watch.py
python -B tests/test_lottery_batch.py
python -B tests/test_multi_account.py
python -B tests/test_notify_no_window.py
python -B tests/test_notify_toggle.py
python -B tests/test_risk_hardening.py
python -B tests/test_scheduled_tasks.py
python -B tests/test_target_autobuy.py
```

---

## 安全与系统行为说明

1. **本机监听与凭证隔离**：`ui_server.py` 仅绑定 `127.0.0.1:8765`，不对外网或局域网暴露；所有后端接口均不向前端返回 `model_token`；批量抽奖、收货地址切换、通知开关与账户认证相关 `POST` 接口均校验 `Host`、`Origin`、`Sec-Fetch-Site`、`Content-Type`（抽奖启动额外校验一次性操作令牌）。
2. **独立浏览器登录沙盒**：点击「打开创想云登录窗口」时，使用临时隔离的 `--user-data-dir` 启动独立 Edge / Chrome 窗口，**不会读取或修改您日常浏览器的其他站点数据**；仅提取 `crealitycloud.cn` 域名下的 `model_token` 与 `model_user_id`，完成后立即关闭调试窗口并清理临时目录。
3. **关于 PowerShell 调用与 Windows 计划任务**：`watch_goods.py` 与 `ui_server.py` 在 Windows 下仅使用预置脚本调用 `powershell.exe -ExecutionPolicy Bypass`（且通过 `CREATE_NO_WINDOW` 避免闪出控制台黑框），用于弹出系统 Toast / 置顶浮窗通知，以及在首次登录自动初始化或用户主动点击创建/修改/一键清除时管理当前用户级计划任务（`CrealityDailySignin` / `CrealityGoodsWatch`）；若本机已存在指向其他目录的同名任务，绝不会静默覆盖。
4. **关于便携版安全校验**：Windows 免安装便携版由 [`.github/workflows/release-portable.yml`](.github/workflows/release-portable.yml) 在 GitHub 官方 CI 上直接拉取 Python 官方 Embeddable Package 与本仓库源码构建，所有测试通过后生成产物与 `SHA256SUMS.txt`，构建过程完全透明可审计。
5. **关于 `start_ui.bat` 端口清理**：启动前仅检查并清理占用本机 `8765` 端口且进程名包含 `python` 的残留进程，避免误杀其他服务。
6. **关于 CDP 调试端口的窗口期风险**：引导登录时程序会以 `--remote-debugging-port` 启动一个**临时隔离**的浏览器实例（独立 `--user-data-dir`，退出即清理）。在该实例存活的这段时间内，调试端口对**本机任意进程**开放——这是本机横向风险的现实来源。请勿在不受信任的多用户环境中使用登录引导，登录完成后程序会自动关闭该窗口。
7. **关于凭证存储**：`config.json` 中的 `model_token` 以**明文**保存，项目未做加密，也无到期提醒。请勿将该目录同步至网盘、纳入 Git 或共享给他人。若怀疑泄露，请立即在创想云官网重新登录以使旧凭证失效。
8. **关于日志内容**：`signin.log` / `watch.log` 会记录接口返回的业务数据（签到奖励、商品信息等）。提交 Issue 或寻求 AI 助手协助排查时，**请先手动脱敏**，不要整份日志外发。

---

## 免责声明

> **完整版请阅读 [合规与风险说明](docs/合规与风险说明.md)。以下为摘要。**

- 本项目与 **Creality / 创想三维 / 创想云** 官方**无任何关联**，非官方发布、未经授权、未获背书。
- 本项目通过调用平台网页端接口实现自动化。这些接口并非为第三方程序设计，**随时可能变更或失效**。
- **本项目未对平台用户协议做条款级核查，无法提供任何合规性结论。** 是否违反平台规则需你自行判断。
- **账号处置风险**：使用自动化工具可能导致限流、功能受限或封禁，**该结果不可逆**，且申诉结果不由你决定。
- **资产损失风险**：积分抽奖与商城兑换属于**不可撤销操作**，消耗后无法追回。开启自动下单前请务必核对监控目标、积分余额与收货地址。
- 本项目以 MIT 协议按"现状"提供，不附带任何担保。**使用产生的一切后果由使用者自行承担**，作者与贡献者不承担责任。

**如果你无法接受上述任何一条，请不要使用本项目。**

## 项目边界

本项目支持最多 **5 个个人/家庭账号的本地隔离管理**；**不提供**、也**不接受相关 PR**：

- ❌ 大规模账号池 / 批量导入 / 号池轮换 / 跨账号并发抽奖与助力
- ❌ 代理池、IP 轮换等规避平台限流的设施
- ❌ 验证码识别或绕过
- ❌ 接口签名逆向破解
- ❌ 对外托管服务（SaaS / 代挂）
- ❌ 积分、奖品或账号的买卖与代抢

详见 [合规与风险说明](docs/合规与风险说明.md) 第四节。

## License

[MIT](LICENSE)

---

<div align="center">

**如果这个项目为你省去了每天手动签到和蹲库存的麻烦，麻烦顺手点一颗 ⭐ Star，这对我真的很重要！**

欢迎提交 [Issue](https://github.com/miaomiao-r1/creality-cloud-automation/issues) 反馈问题，或通过 [Pull Request](https://github.com/miaomiao-r1/creality-cloud-automation/pulls) 一起完善功能。

</div>
