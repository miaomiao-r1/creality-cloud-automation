# Security Policy（安全规范与漏洞反馈）

## 本地凭证与敏感配置保护

1. **严禁提交敏感文件**：
   - `config.json` 保存个人的 `model_token`、`model_user_id`、`device_id`，相当于账号登录态凭证。
   - `goods_watch.json` 保存个人的监控商品列表与收货地址 ID（`address_id`）。
   - `*.log` 与 `watch_state.json` 记录运行日志与兑换状态。
   以上文件均已在 `.gitignore` 中排除，提交代码或发 Issue / PR 时请务必核对 `git status`，切勿附上任何个人 Token、Cookie 或日志截图。
2. **若不慎泄露凭证**：
   - 立即在创想云官网重新登录或退出登录以使旧 `model_token` 失效，并重新获取凭证。

## 本地服务安全模型

- **仅限本机访问**：`ui_server.py` 仅监听 `127.0.0.1:8765`，不对局域网或公网开放，也不向前端 HTML/JS 返回 `model_token`。
- **全量写操作同源校验**：所有 `POST /api/action` 接口均校验 `Host`、`Origin`、`Sec-Fetch-Site` 与 `Content-Type: application/json`，阻止跨站表单攻击与 DNS Rebinding。
- **批量抽奖二次防护**：`lottery_start` 额外校验页面下发的一次性操作令牌（`X-Creality-Lottery-Token` + `operation_id`），防止重复触发或跨标签误触。
- **Windows 计划任务安全边界**：`tasks_install` / `tasks_remove` 等操作仅在 Windows 下注册当前用户级计划任务，绝不静默覆盖指向其他目录的同名任务，通过环境变量向 PowerShell 传递路径以避免命令注入，全部受同源 JSON 校验保护，且支持在 Web 控制台或退出登录时一键清除。

## 不可撤销操作风险提示

- 创想云积分抽奖与商城兑换下单属于**不可撤销操作**。
- 公开模板默认关闭所有自动购买开关（`auto_buy: false`），新增监控商品时亦默认关闭；启用前请务必核对目标商品、所需积分与收货地址。

## 安全问题反馈

如发现本仓库存在潜在安全漏洞（例如同源校验绕过、凭证泄露路径或测试夹具残留真实信息），请**不要**直接在公开 Issue 中贴出可复现的真实个人凭证，可通过 GitHub Security Advisories（Private vulnerability reporting）或仅附带脱敏后的复现步骤与行号提交反馈。
