# Contributing（贡献指南）

欢迎提交 Issue 与 Pull Request 一起完善本工具。提交前请遵循以下约定：

## 核心约束

1. **零第三方依赖**：项目仅使用 Python 3.8+ 标准库，请勿引入 `requests`、`playwright`、`flask` 等需要额外 `pip install` 的依赖。
2. **严禁包含个人隐私或真实业务数据**：
   - 代码、示例配置与测试用例中禁止出现真实 `model_token`、`model_user_id`、`device_id`、收货地址 ID、手机号、邮箱、本机绝对路径（如 `C:\Users\...`）或个人真实商品/活动快照 ID。
   - 请使用通用占位 ID（如 `test-product-0001`、`addr-1`、`9999`）。
3. **批处理文件保持 CRLF 换行**：
   - Windows `cmd.exe` 按字节偏移解析 `.bat` 脚本，LF-only 换行会导致多行逻辑截断失败。
   - 仓库已通过 `.gitattributes` 锁定 `*.bat text eol=crlf`，修改 `.bat` 文件后请确认仍为 CRLF 换行。
4. **遵守能力边界**：本项目仅支持最多 5 个个人/家庭账号的本地隔离管理；不提供、也不合并涉及大规模账号池/轮换、跨账号并发操作、代理池/IP 轮换、验证码识别或绕过、接口签名逆向破解、对外托管服务、积分/奖品/账号买卖与代抢的贡献。详见 [合规与风险说明](docs/合规与风险说明.md) 第四节。
5. **写操作不得盲目重试**：新增对外部接口的调用时，**结果不确定的写操作（下单、抽奖、助力、兑换）不得自动重试**，必须先回查状态再决定。这是本项目既有的安全约定，见 `lottery.py` 与 `boost.py` 的模块说明。

## 提交前必读

- 首次贡献请先阅读 [合规与风险说明](docs/合规与风险说明.md) 与 [社区行为准则](CODE_OF_CONDUCT.md)。
- 安全相关问题（凭证泄露、同源校验绕过等）请走 [GitHub Security Advisories](https://github.com/miaomiao-r1/creality-cloud-automation/security/advisories/new)，**不要开公开 Issue**。

## 运行回归测试

提交代码前请在仓库根目录运行全部回归测试（`-B` 参数避免生成 `__pycache__`，所有测试均使用本地桩替换网络与浏览器，不会发起真实请求或写脏工作区）：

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

## 提交前自查

- 运行 `git status --ignored`，确认未暂存 `accounts/`、`config.json`、`goods_watch.json`、`watch_state.json`、`*.log` 或 `__pycache__/`。
- 如增删主要源码、脚本或文档，请同步更新 `docs/项目树.md`。
