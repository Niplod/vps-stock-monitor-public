# VPS 库存监控

定时巡检由 GitHub Actions 每 10 分钟自动执行。搬瓦工检查洛杉矶 DC1 的 BIGGERBOX-PRO、MEGABOX-PRO，以及 THE PLAN v2 和 THE PLAN 2024-06 的订购页，并监听 HostMonit，排除 MINIBOX 和标明 500GB 流量的套餐。DMIT 通过官方 Telegram 频道和 HostMonit 监控，匹配 FONTANA、Palm Spring 等美西特惠，排除 TINY、LAX.Pro.WEE 等非目标套餐。V.PS 匹配圣何塞活动。ZgoCloud 只检查 Special Offer 页面的美西套餐，并排除 ISP VPS。SpartanHost 检查西雅图 E5 页面，CloudSilk 检查圣何塞 4837 套餐 B。

GitHub Actions 也支持手动触发。在 **Actions → VPS stock monitor → Run workflow** 勾选 **test_mail** 可发送一条模拟补货。测试和正式提醒使用同一版式，包含品牌、年费、配置、剩余库存和直达链接。按公开年付价筛选，只有较短周期的报价时折算成年费。DMIT 年费上限为 $110 或 ¥800。搬瓦工上限为 $110，THE PLAN 为 $120，人民币按欧洲央行参考汇率换算。其他商家上限为 $55 或 ¥380。欧元用欧洲央行参考汇率换算成美元。搬瓦工和 SpartanHost 的折后价按优惠码计算，以结账页为准。频道提醒优先展示正文里的下单链接，保留其余 HTTP(S) 链接。正文没有链接时直接跳转到该则公告。

常规巡检将库存和三个频道独立的最新消息 ID 保存在 **stock_state.json**。旧版状态中的 DMIT 游标和仍在监控的套餐库存会继续使用。ZgoCloud Special Offer、SpartanHost 西雅图 E5、CloudSilk 圣何塞 4837 存储每次成功巡检的完整商品列表，包括名称、原始价格周期、链接和库存。首次成功抓取时建立基线。之后会在符合监控条件的套餐恢复库存、新套餐或新特惠链接可购买、同币种同周期公开价格下降至少 10%，或频道出现匹配的新消息时发送提醒。商家网页抓取失败（包括 HTTP 403）时记录警告并保留其上次记录，其余来源照常巡检。Telegram 频道抓取失败或全部来源失败时，巡检返回非零退出码。

CloudSilk 官网返回 HTTP 403 时，巡检改用 PickMyVPS 的公开数据核对圣何塞 4837 套餐 B。备用数据须显示检测正常且不超过 20 分钟，补货提醒会标注备用来源并保留商家订购链接。

安装 `requirements.txt` 中的依赖后，运行 `python -m unittest discover -v` 执行回归测试。

## Debian 本地 cron 部署（可选）

改由 Debian 本地运行时，请先在 GitHub 禁用工作流，避免重复巡检。以下命令假定安装到 `$HOME/vps-stock-monitor`。如果当前用户是 root，系统安装命令可直接去掉 `sudo`。

### 1. 拉取仓库并安装依赖

```sh
sudo apt-get update
sudo apt-get install -y git python3 python3-venv cron util-linux
sudo systemctl enable --now cron

git clone https://github.com/Niplod/vps-stock-monitor-public.git "$HOME/vps-stock-monitor"
cd "$HOME/vps-stock-monitor"
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

### 2. 配置授权码并测试发信

```sh
cd "$HOME/vps-stock-monitor"
(umask 077; cp -n .env.example .env)
chmod 600 .env
nano .env
```

将 QQ 邮箱地址填进 `MAILBOX`，将邮箱的 SMTP 授权码填进 `SMTP_PASS`。如使用 GitHub Actions，也在仓库的 **Settings → Secrets and variables → Actions** 下配置相同名称的两个仓库 Secret。公开 Telegram 频道无需令牌。网页或 Telegram 抓取需要代理时，按 `.env.example` 填写 `HTTP_PROXY` / `HTTPS_PROXY`。SMTP 仍需要服务器能直连 `smtp.qq.com:465`。

```sh
./scripts/run_local.sh --test-mail
tail -n 20 logs/monitor.log
```

看到日志中的“QQ SMTP 已接受新版模板测试邮件”后，在收件箱核对模拟补货。测试邮件不会推进库存基线。

### 3. 切换定时巡检

先运行 `crontab -e`，删除所有原来调用 GitHub Actions 的 VPS 监控条目（例如包含 `vps-stock-monitor-dispatch` 或旧 `dispatch.sh` 的行）。等已启动的 GitHub 巡检结束后，从仓库带入最后一份服务端基线，再手动试跑一次。

```sh
cd "$HOME/vps-stock-monitor"
git pull --ff-only
./scripts/run_local.sh
tail -n 30 logs/monitor.log
```

确认日志显示退出码 `0` 后，用 `crontab -e` 添加以下一行，再运行 `crontab -l` 核对。

```cron
*/10 * * * * "$HOME/vps-stock-monitor/scripts/run_local.sh"
```

本地巡检直接读写仓库目录的 `stock_state.json`。这个文件是后续巡检的基线，更新代码时请保留 Debian 上的版本。启动脚本用 `flock` 跳过重叠运行，带时间戳的输出追加到 `logs/monitor.log`，每次运行结束后保留最近 2000 行。
