<div align="center">

<img src="ui/logo.svg" width="96" height="96" alt="Creality Cloud Automation Logo" />

# Creality Cloud Automation

**创想云自动化控制台 · 每日签到 / 批量抽奖 / 库存雷达 / 零依赖 Web UI**

[![Python](https://img.shields.io/badge/Python-3.8%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-10B981?style=flat-square)](#项目用途与核心特性)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Cross--Platform%20Core-0EA5E9?style=flat-square)](#部署方式)
[![Target](https://img.shields.io/badge/Site-crealitycloud.cn-38BDF8?style=flat-square)](https://www.crealitycloud.cn/)
[![License](https://img.shields.io/badge/License-MIT-FBBF24?style=flat-square)](LICENSE)

[用途与特性](#项目用途与核心特性) · [快速上手](#快速上手与日常用法) · [部署方式](#部署方式) · [AI 一键部署提示词](#ai-一键部署提示词) · [回归测试](#回归测试) · [安全说明](#安全与系统行为说明)

</div>

> ⭐ **如果这个项目帮到了你，欢迎点一下右上角的 Star！这对我非常重要**，也是我持续维护和更新的最大动力。

---

## 项目用途与核心特性

面向国内创想云（`crealitycloud.cn` / 创想商城）的轻量自动化工具集，解决 **每天忘记手动签到断签**、**签到抽奖次数攒太多手动点到手酸**、**热门兑换商品补货难蹲守** 等日常痛点，并提供零第三方依赖的本地深色 Web 控制台。

> **适用范围说明**：本工具当前仅针对国内版创想云 `https://www.crealitycloud.cn`（及官方领奖页 `share.crealitycloud.cn`），不适用于海外站 `crealitycloud.com`。

### 核心能力

- 🔐 **首次打开引导登录，自动跳转主 UI**：首次打开控制台无需手动翻找 Cookie，直接点击按钮打开独立 Edge / Chrome 登录窗口完成创想云登录（手机号 / 密码 / 微信扫码均可），程序自动识别校验并写入本地 `config.json`，随后自动跳转到主控制台（同时保留手动粘贴 `document.cookie` 作为备用方式）。
- 📅 **每日自动签到**（[`creality_checkin.py`](creality_checkin.py)）：自动查询当日签到状态并执行签到，支持随机延迟启动、开机网络未就绪重试与凭证失效检测。
- 🎟️ **安全批量抽奖**（[`lottery.py`](lottery.py)）：查看当前签到抽奖活动、剩余次数、奖池与个人中奖记录；默认采用拟人随机间隔（5–9 秒，覆盖前端动画时长），同时可选「去除动画时长（更快）」（0.8 秒/次）并在启动前弹出风险提示；支持设定次数上限（单次最多 100 次）、执行中随时停止后续次数，遇到网络不确定异常立即停批而不盲目重试。
- 📡 **商品库存雷达与按项自动下单**（[`watch_goods.py`](watch_goods.py)）：轮询创想商城目标商品库存，支持 ±30% 随机抖动间隔、夜间降频窗口、连续失败指数退避、Windows 系统 Toast + 置顶浮窗提醒；支持按商品单独启停自动兑换下单，自带每日尝试上限、冷却保护与成功自动停买机制。
- 🖥️ **零依赖本地深色 Web 控制台**（[`ui_server.py`](ui_server.py) + [`ui/index.html`](ui/index.html)）：纯 Python 标准库提供 `http://127.0.0.1:8765` 本地可视化面板，集成一键签到、积分/云币余额展示、签到定时修改、商品目录搜索筛选、监控与批量抽奖。

---

## 快速上手与日常用法

### 方式一：图形界面引导启动（推荐，免手动配 `config.json`）

1. 确保本机已安装 **Python 3.8+**（无需运行 `pip install`，全项目仅依赖 Python 标准库）。
2. 双击 [`start_ui.bat`](start_ui.bat)，或在项目根目录执行：
   ```bash
   python ui_server.py
   ```
3. 浏览器将自动打开 `http://127.0.0.1:8765`（传入 `--no-open` 可仅启动后台服务不自动弹窗）：
   - 首次使用时界面自动弹出 **创想云登录引导页**，点击 **「打开创想云登录窗口」** 完成官网登录；
   - 登录校验成功后，控制台将自动保存本地 `config.json` 并**自动进入主 UI 界面**；
   - 在 Windows 下首次登录完成时，若本机尚未存在同名任务，控制台会自动创建当前用户级后台计划任务（`CrealityDailySignin` 每日 `08:30` 自动签到、`CrealityGoodsWatch` 每 5 分钟静默监控库存），并在主界面顶部明确告知工作目录与执行策略，支持随时**一键清除**或**重新创建/切换目录**。
   - 若本机无 Edge / Chrome 或需要远程无头使用，可展开引导页下方的 **「手动粘贴凭证」**，或提前参考 [`config.example.json`](config.example.json) 填写。

### 方式二：命令行独立运行各模块

- **每日签到**（或直接运行 [`signin.bat`](signin.bat)）：
  ```bash
  python creality_checkin.py --check   # 仅查询今日签到状态，不执行签到
  python creality_checkin.py           # 执行一轮签到（默认含随机延迟与重试）
  ```
- **商品库存监控**（首次运行会自动从 [`goods_watch.example.json`](goods_watch.example.json) 初始化安全默认配置 `goods_watch.json`，默认 `auto_buy: false`、`targets: []`）：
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

| 文件 | 来源模板 | 说明 |
| --- | --- | --- |
| `config.json` | [`config.example.json`](config.example.json) | 存放 `model_token`、`model_user_id`、`device_id`、`random_delay_minutes`。通过 Web UI 登录会自动生成，也可手动复制模板填写。 |
| `goods_watch.json` | [`goods_watch.example.json`](goods_watch.example.json) | 存放监控目标 `targets`、轮询/夜间降频策略与 `address_id`。首次启动 UI 或监控脚本时自动初始化为安全默认值。 |

---

## 部署方式

### 方式一：Windows 本地开箱即用（最简单）

1. 下载本项目压缩包并解压，或克隆仓库到本地目录：
   ```bash
   git clone https://github.com/<your-username>/creality-cloud-automation.git
   cd creality-cloud-automation
   ```
2. 双击 [`start_ui.bat`](start_ui.bat) 启动控制台。
3. 在自动弹出的浏览器页面中完成一次创想云登录，即可开始使用全部功能。

### 方式二：Windows 计划任务长期后台静默部署

- **自动方式（推荐）**：在 Windows 下通过 Web 控制台完成首次登录时，若系统中尚不存在 `CrealityDailySignin` / `CrealityGoodsWatch`，程序会自动为当前项目目录注册这两个当前用户级后台任务并在页面顶部横幅明确告知；若检测到系统已存在指向其他目录的同名任务，则**不会静默覆盖**，而是提示由您选择切换到当前目录、保持原样或一键清除。
- **Web 管理**：主控制台「Windows 后台计划任务」控制条支持查看就绪状态、**一键创建 / 补齐 / 切换目录**以及**一键清除计划任务**（退出登录时也可勾选一并清除）；每日签到触发时间可在「每日签到引擎」卡片直接修改。
- **手动 / 脚本注册备用命令**：若需要无界面手动注册，可在项目根目录下以**普通用户 PowerShell** 执行（请将 `$RepoDir` 替换为实际目录，若使用虚拟环境可将 `pythonw.exe` 指向 `venv\Scripts\pythonw.exe`）：

```powershell
$RepoDir = (Get-Location).Path
$PythonW = (Get-Command pythonw.exe).Source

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
1. 检查当前环境的 Python 版本（需要 Python 3.8+）以及本机是否安装 Microsoft Edge 或 Chrome；本项目纯标准库实现，不要创建多余第三方依赖安装命令。
2. 运行全部 6 个本地桩回归测试确认代码健康：
   - python -B tests/test_backoff_jitter.py
   - python -B tests/test_buy_address.py
   - python -B tests/test_lottery_batch.py
   - python -B tests/test_target_autobuy.py
   - python -B tests/test_auth_flow.py
   - python -B tests/test_scheduled_tasks.py
3. 确保 goods_watch.json 如缺失则通过 watch_goods.ensure_watch_cfg() 初始化为安全默认值（必须保持 auto_buy=false，绝不能擅自开启任何商品的自动购买）。
4. 询问我是否需要注册 Windows 计划任务（CrealityDailySignin 每日 08:30 签到、CrealityGoodsWatch 每 5 分钟触发 --once）；若未提前注册，后续在 Windows Web 控制台首次登录成功后也会自动创建并提示，且支持页面一键清除。
5. 保持 Web 控制台仅绑定 127.0.0.1:8765（禁止暴露到 0.0.0.0 或公网），不要提交或打印 config.json 中的任何 model_token。
6. 最后运行 start_ui.bat（或 python ui_server.py）打开 http://127.0.0.1:8765，指导我在首次引导页面点击“打开创想云登录窗口”完成 crealitycloud.cn 登录并自动跳转到主界面。
```

### Linux / macOS 轻量部署 Prompt（可选）

```text
请帮我在当前 Linux/macOS 环境部署 Creality Cloud Automation：
1. 检查 python3 >= 3.8 并运行全部 6 个回归测试（python3 -B tests/*.py）。
2. 初始化 goods_watch.json（保持 auto_buy=false），不要暴露 127.0.0.1:8765 以外的监听地址。
3. 帮我生成并核对 crontab 条目：每天 08:30 运行 creality_checkin.py，每 5 分钟运行 watch_goods.py --once。
4. 启动 python3 ui_server.py --no-open，并提示我在需要配置凭证时访问本地面板通过“手动粘贴凭证”验证登录。
```

---

## 项目结构

```text
creality-cloud-automation/
├── auth_manager.py           # 首次登录引导、浏览器 CDP Cookie 捕获与凭证管理
├── creality_checkin.py       # 每日自动签到脚本（支持 --check 与随机延迟重试）
├── lottery.py                # 签到批量抽奖逻辑与异常保护
├── watch_goods.py            # 商城库存轮询、防风控退避、通知与可选自动下单
├── ui_server.py              # 仅绑定 127.0.0.1:8765 的本地 Web 控制台服务端
├── ui/
│   ├── index.html            # 深色控制台单页应用（含首次登录引导门禁）
│   ├── logo.svg              # 项目品牌矢量图标
│   └── favicon.ico           # 网页图标
├── tests/                    # 纯标准库本地桩回归测试
├── docs/项目树.md            # 维护文件清单
├── start_ui.bat              # Windows 启动 Web 控制台入口
├── signin.bat                # Windows 单次签到入口
├── start_watch.bat           # Windows 静默启动监控入口
├── config.example.json       # 凭证配置模板
└── goods_watch.example.json  # 商品监控配置模板
```

---

## 回归测试

`tests/` 目录包含纯标准库回归测试（所有外部接口与浏览器调试连接均为本地桩替换，**不会发起真实网络请求、不会消耗抽奖次数、不会修改仓库根配置**）：

```bash
python -B tests/test_backoff_jitter.py
python -B tests/test_buy_address.py
python -B tests/test_lottery_batch.py
python -B tests/test_target_autobuy.py
python -B tests/test_auth_flow.py
python -B tests/test_scheduled_tasks.py
```

---

## 安全与系统行为说明

1. **本机监听与凭证隔离**：`ui_server.py` 仅绑定 `127.0.0.1:8765`，不对外网或局域网暴露；所有后端接口均不向前端返回 `model_token`；批量抽奖与账户认证相关 `POST` 接口均校验 `Host`、`Origin`、`Sec-Fetch-Site`、`Content-Type`（抽奖启动额外校验一次性操作令牌）。
2. **独立浏览器登录沙盒**：点击「打开创想云登录窗口」时，使用临时隔离的 `--user-data-dir` 启动独立 Edge / Chrome 窗口，**不会读取或修改您日常浏览器的其他站点数据**；仅提取 `crealitycloud.cn` 域名下的 `model_token` 与 `model_user_id`，完成后立即关闭调试窗口并清理临时目录。
3. **关于 PowerShell 调用与 Windows 计划任务**：`watch_goods.py` 与 `ui_server.py` 在 Windows 下仅使用预置脚本调用 `powershell.exe -ExecutionPolicy Bypass`，用于弹出系统 Toast / 置顶浮窗通知，以及在首次登录自动初始化或用户主动点击创建/修改/一键清除时管理当前用户级计划任务（`CrealityDailySignin` / `CrealityGoodsWatch`）；若本机已存在指向其他目录的同名任务，绝不会静默覆盖。
4. **关于 `start_ui.bat` 端口清理**：启动前仅检查并清理占用本机 `8765` 端口且进程名包含 `python` 的残留进程，避免误杀其他服务。

---

## 免责声明

- 本项目为个人开源工具，与 **Creality / 创想三维 / 创想云** 官方无任何关联。
- 仅用于个人学习、自动化流程研究与自用效率辅助；使用前请自行评估目标平台用户协议及相关合规风险。
- 积分抽奖与商城兑换下单属于**不可撤销操作**，开启自动下单前请务必核对监控目标、积分/云币余额与收货地址设置，使用本项目造成的任何后果由使用者自行承担。

## License

[MIT](LICENSE)

---

<div align="center">

**如果这个项目为你省去了每天手动签到和蹲库存的麻烦，麻烦顺手点一颗 ⭐ Star，这对我真的很重要！**

欢迎提交 [Issue](../../issues) 反馈问题，或通过 [Pull Request](../../pulls) 一起完善功能。

</div>
