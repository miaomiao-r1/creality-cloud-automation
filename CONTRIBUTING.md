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

## 运行回归测试

提交代码前请在仓库根目录运行全部回归测试（`-B` 参数避免生成 `__pycache__`，所有测试均使用本地桩替换网络与浏览器，不会发起真实请求或写脏工作区）：

```bash
python -B tests/test_auth_flow.py
python -B tests/test_backoff_jitter.py
python -B tests/test_buy_address.py
python -B tests/test_lottery_batch.py
python -B tests/test_target_autobuy.py
```

## 提交前自查

- 运行 `git status --ignored`，确认未暂存 `config.json`、`goods_watch.json`、`watch_state.json`、`*.log` 或 `__pycache__/`。
- 如增删主要源码、脚本或文档，请同步更新 `docs/项目树.md`。
