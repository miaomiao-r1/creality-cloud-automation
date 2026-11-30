# Changelog

## v1.0.0 — 2026-11-30

首个公开版本，基于个人工具重构脱敏并补充公开仓库安全基线：

### 核心功能
- **每日自动签到**（`creality_checkin.py`）：支持 `--check` 只读查询、随机延迟窗口、开机网络瞬断重试与凭证失效识别。
- **批量抽奖**（`lottery.py`）：支持奖池/历史记录浏览（自动剔除敏感兑换码/物流号）、受控批量抽取、主动中断及网络不确定异常保护性停批。
- **库存监控与自动下单**（`watch_goods.py`）：支持随机抖动轮询、夜间降频、连续失败指数退避、Windows Toast/置顶浮窗通知，以及按商品独立控制自动兑换开关与冷却/每日上限保护。
- **引导登录与本地 Web 控制台**（`auth_manager.py` + `ui_server.py` + `ui/`）：支持独立 Edge/Chrome CDP 引导登录或手动粘贴 Cookie 录入凭证，提供 `127.0.0.1:8765` 本地控制台。

### 公开仓库与安全加固
- 分离敏感运行配置：`config.example.json` 与 `goods_watch.example.json` 模板化，首次运行自动初始化本地 `goods_watch.json` 且安全默认关闭自动购买。
- 全量写接口同源校验：`POST /api/action` 所有动作均强制校验 `Host`、`Origin`、`Sec-Fetch-Site` 与 `Content-Type: application/json`。
- Windows 兼容修复：统一 `.bat` 启动脚本为 CRLF 换行并添加 `.gitattributes`；修复 `ps_json()` 读取 PowerShell 输出的 UTF-8 编码，解决中文错误信息乱码；完善 `start_ui.bat` 端口清理进程名校验。
- 文档与测试体系：补齐 `README.md`、`LICENSE`、`SECURITY.md`、`CONTRIBUTING.md`，并包含 5 套纯标准库离线回归测试。
