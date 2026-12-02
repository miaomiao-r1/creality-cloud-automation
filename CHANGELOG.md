# Changelog

本项目遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

## [1.2.1] — 2026-12-02

### 上游风控防护与请求频率加固

- **HTTP 429 与风控拦截码即时熔断**（`creality_checkin.py`、`watch_goods.py`、`lottery.py`、`ui_server.py`）：全链路保留 HTTP 状态码、`rate_limited` 标记与 `Retry-After`；签到、目录拉取、自动下单与批量抽奖遇 HTTP 429 或风控关键词拦截立即熔断/停批并告警，不再硬重试或跨号盲目轮询；`creality_checkin.py` 新增 `EXIT_RISK_BLOCKED = 4` 并中断同批次后续账号签到。
- **轮询节拍与并发突发控制**（`watch_goods.py`、`ui_server.py`、`lottery.py`）：Windows 监控计划任务触发周期改为 `1` 分钟交由内部 `_next_check`（`180s ± 30%` 抖动）节流，避免 `5` 分钟周期架空随机抖动；`--once` 路径纳入 `only_instance()` 互斥锁防止叠跑重复下单；监控轮询下限 `>= 30s`、退避增设 `[0.85, 1.25]` 抖动（默认上限 `120` 分钟）与 `episodes` 逐次衰减；同账号多商品下单批内随机间隔 `2–5s` 并轮内复用收货地址，多账号下单错峰拉大至 `15–45s`，取消 `buy_daily_limit = 0` 的无限语义；极速抽奖改为 `0.8–1.4s` 随机抖动。
- **面板流量抑制、DUID 一致与协议细节对齐**（`ui_server.py`、`account_store.py`、`auth_manager.py`）：`prewarm` 在面板空闲 `10` 分钟后自动暂停预热；商品缓存按账号分桶，下单与加监控优先复用原始字典缓存并增加 `60s` 异常失败冷却；`POST /api/action` 高敏写动作加 `_action_lock`，`refresh` 增加 `10s` 节流；浏览器与手动登录校验及落盘复用同一 `device_id` 消除 DUID 漂移；`GET` 请求省略 `Content-Type` 并按接口自动匹配 `Referer`；新增纯本地跨账号同地址/手机号复用提示（`address_reuse_warning`）。
- **测试与文档同步**：新增 `tests/test_risk_hardening.py`（全套共 **12 个**离线回归测试），同步更新 `docs/合规与风险说明.md`、`docs/项目树.md`、`README.md` 与 `CONTRIBUTING.md`。

## [1.2.0] — 2026-12-01

### 个人/家庭多账号本地隔离管理

- **独立隔离存储与旧配置自动迁移**（`account_store.py`）：新增 `accounts/<uid>/` 分账号目录，隔离保存凭证、`device_id`、监控目标、收货地址 ID、运行状态与日志；限定最多 **5 个**个人/家庭账号（`MAX_ACCOUNTS = 5`），`accounts/registry.json` 绝不保存 `model_token`；首次启动自动迁移旧版根目录单账号配置并清理重复明文文件。
- **多账号错峰自动签到**（`creality_checkin.py`）：每日随机打乱启用签到的账号顺序，账号间错峰等待 3–12 分钟依次执行，单号凭证失效不阻塞其余账号；支持 `--account <uid>` 与 `--no-delay`。
- **单通道共享商品监控**（`watch_goods.py`）：无论添加几个账号，每轮仅使用单个主监控通道账号拉取一次商品目录（1x 请求频率，主通道失效时自动故障转移），按账号隔离判定下架/补货并发送带账号备注的通知；多号重叠开启自动购买时错峰 3–8 秒依次下单。
- **深色玻璃态切号器与并发加载**（`ui_server.py` + `ui/index.html`）：顶栏整合深色玻璃态账号切换浮层与管理弹窗，切号时通过 `ThreadPoolExecutor` 并发拉取账号概览数据并展示三阶段切号进度条与加载卡片；所有写操作强制校验 `account_id` 防串号，并限制同一时刻仅单账号执行批量抽奖或助力券使用。
- **测试、CI 与文档边界同步**（`tests/test_multi_account.py`）：新增多账号隔离回归测试（全套共 11 个离线回归测试），CI 与便携版构建同步纳入 `account_store.py` 与 `accounts/` 防泄露检查；同步更新 `README.md`、`docs/合规与风险说明.md`、`CONTRIBUTING.md` 与 `docs/项目树.md`。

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
