# DMIT 与搬瓦工限量库存监控

Debian 的一条 cron 每 10 分钟调用一次 GitHub 的 `workflow_dispatch`。公开仓库的 `.github/workflows/monitor.yml` 负责运行 `monitor.py`、发信和保存 `stock_state.json`，没有内置定时任务。请勿在另一台机器同时开启脚本定时运行。没有 Telegram 订阅、聚合站或频道链接入口。

## 监控范围

| 品牌 | 限量套餐及订单 PID |
| --- | --- |
| 搬瓦工 | BIGGERBOX-PRO 156、MEGABOX-PRO 157、MINIBOX 151、POWERBOX 153 |
| 搬瓦工 | THE PLAN 2023 129、v2 131、2024 144、2024-06 147 |
| DMIT | LAX.Pro.WEE 183、LAX.Pro.MALIBU 186、LAX.EB.WEE 188、LAX.EB.CORONA 218 |

程序只读官网购物车，不提交订单。订购地址由固定 PID 生成。搬瓦工使用 bwh81.net，允许同品牌的 bandwagonhost.com、bwh88.net、bwh89.net。DMIT 使用 dmit.io，允许官网 www.dmit.io。只允许 HTTPS，跳转必须通过同一商家的路径和参数检查。

- 官网必须显示目标型号、可用的提交按钮和合法的订单表单。DMIT 还须确认年付。售罄和零库存提示优先。要求邀请码、验证码、403、超时、跳转异常或证据不足都会保留最近的已知状态，不发信。日志中的 HTTP 403 表示该轮无法确认库存。
- 只有无记录或上次明确缺货的套餐才会进入二次核验。两次独立会话都确认可下单才发送合并邮件。SMTP 接受后标记已提醒，持续有货不重复。首次发现可下单的未记录套餐也会提醒。
- 价格来自订单页，未知时显示“以官网下单页为准”。保留年费上限，DMIT 为 110 美元或 800 元人民币，搬瓦工为 110 美元，THE PLAN 为 120 美元。需要跨币种换算时使用欧洲央行参考汇率，无法换算时跳过。
- 仓库 Actions Secrets 需要 `MAILBOX` 与 `SMTP_PASS`。请勿将凭据写入仓库。发送使用 QQ SMTP SSL 465。

## 夜间免打扰

在仓库 Settings → Secrets and variables → Actions → Variables → New repository variable 添加 `QUIET_HOURS_ENABLED`，值设为 `true`。不设置或设为 `false` 时全天提醒。开启后，北京时间 00:00 至 08:30 前继续核验但不发库存邮件，白天首次巡检重新核验，仅仍可下单的套餐会提醒。手动选择 `test_mail` 会单独发送模拟邮件。

## 本地验证

使用 Python 3.12。单元测试模拟网络和 SMTP。只读巡检访问官网，不发信、不修改状态。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest discover -v
.venv/bin/python monitor.py --dry-run
```

如需改为本地独立运行，先停用现有调度，再按 `.env.example` 配置私有的 `.env` 并执行 `scripts/run_local.sh`。脚本使用文件锁并保留最近 2000 行本地日志。
