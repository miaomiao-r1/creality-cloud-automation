# Changelog

本项目遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### 开源就绪（面向陌生使用者）

- **新增 [合规与风险说明](docs/合规与风险说明.md)**：完整披露账号处置、资产损失、权益作废、本机数据与接口失效五类风险，并明确列出项目**不做**的能力边界。
- **README 风险前置**：顶部新增 WARNING / IMPORTANT 双提示块，说明非官方性质、不可逆风险与默认安全姿态；免责声明重写为可执行的风险摘要，新增「项目边界」章节。
- **安全说明补充三项现实风险**：CDP 调试端口的本机窗口期风险、`config.json` 明文凭证无加密无到期提醒、日志含业务数据需脱敏后再外发。
- **社区协作文件补齐**：新增 `CODE_OF_CONDUCT.md`、Issue 模板（Bug / Feature）与 Issue 配置、Pull Request 模板；PR 模板内置「边界确认」必填项与「未对结果不确定的写操作自动重试」自查。
- **CI 增补**：新增 `Tests` 工作流，在 **Ubuntu / Windows × Python 3.8 / 3.10 / 3.12** 六组合上运行全量回归测试，验证 README 宣称的 3.8+ 兼容性；新增凭证泄露扫描任务，阻止 `config.json` / `goods_watch.json` / `watch_state.json` / `*.log` 被纳入版本控制，并扫描受控文件中的疑似真实 token。

### 文档修正

- 修正测试数量口径不一致：README 四处、CONTRIBUTING 一处均按实际 **10 个**回归测试更新（原为 9 个 / 5 套，三处互相矛盾）。
- CONTRIBUTING 补齐缺失的 5 个测试文件运行命令。

## [1.1.1]

未单独记录变更明细。本版本为 `v1.0.0` 之后的功能迭代累积，包含助力券自动使用、签到与助力抽奖分源、通知开关、收货地址预览与自动兑换等能力，详见提交历史。

## [1.0.0] — 2026-11-30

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
