# GLaDOS 手动签到提醒

GitHub Actions 定期读取 [China Network Insight](https://glados.space/console/network)，通过 [Server酱 Max](https://max.ft07.com/) 提醒你打开官网手动签到。无需电脑常开、浏览器进程、ChatGPT 或自建服务器。

**默认关闭。** 唯一的工作流是 [GLaDOS Insight](.github/workflows/insight.yml)。它只向 GLaDOS 发送一次只读指数 GET，不查询个人签到记录，不提交签到、兑换、验证或登录请求。旧版 `checkin.py` 留作历史参考，运行它可能签到和兑换，请勿用于本系统。不要重跑旧版 Actions。

## 启用

1. 在手机绑定 Max，允许系统通知。在 [Max 控制台](https://max.ft07.com/) 取得一个单独的新版 Key。迁移过 SC3 的用户也请用 Max 原生 Key。
2. 在浏览器正常登录 `glados.space`，打开[指数页](https://glados.space/console/network)。在开发者工具 Network 中刷新一次，找到成功的 `GET /api/user/network-insight`，从同一个请求的 Request Headers 取下面两项。遇到验证请自行在官网完成，无法正常访问时停止。
3. 在仓库 **Settings → Secrets and variables → Actions → Secrets** 建立三个 Repository secrets。不要发到聊天、Issue、工作流输入、日志或普通 Variables 中。

| Secret | 填写内容 |
| --- | --- |
| `GLADOS_MONITOR_COOKIE` | 同一账号的 Cookie，仅需 `gld:sess` 和 `gld:sess.sig` 两个键值对，用分号分隔 |
| `GLADOS_MONITOR_UA` | 同一请求完整的 User-Agent 值 |
| `SERVERCHAN_MAX_SENDKEY` | Max 控制台的 `scx-` 开头 Key |

4. 在 **Actions → GLaDOS Insight → Run workflow** 选择默认分支和 **setup**。它会尝试读取一次指数、保存历史并检查 Key 格式，不发送推送。确认采集显示 `ok`，下载 `insight-history` 核对 CSV 最后一行和网页。Key 格式正确不能证明服务器接受或手机送达。
5. 确认无误后，在 **Settings → Secrets and variables → Actions → Variables** 添加 **`GLADOS_INSIGHT_ENABLED=true`**。可等待定时任务，也可选择 **monitor** 立即按同一套策略运行一次。首次提醒请在 Max 控制台和手机分别核对投递。删除此变量或改为 `false` 可停用后续监测，正在执行的任务需单独取消。

仅在默认分支工作，禁用时定时任务显示跳过，手动 setup 仍可运行。请使用 Run workflow 新建运行，Re-run 不执行监测。旧版 Secrets 不会自动复用。Cookie 具有账号权限，请仅在自己控制的仓库使用，审查能修改工作流的人及代码。旧自动签到不再使用的凭据建议自行撤销或清理。

## 何时提醒

2026-12-16 在登录后的[官网 Cable Bonus 卡片](https://glados.space/console/network)核对了全部六档。每次读取都要求 `data.ready`、整数 `data.current.score` 及 `data.tiers` 的标签和分值匹配。实际积分由手动签到时的官网结算决定。

| 指数 | < 90 | 90–94 | 95–99 | 100–109 | 110–130 | > 130 |
| --- | --- | --- | --- | --- | --- | --- |
| Cable Bonus | +9 | +7 | +5 | +3 | +2 | +1 |

按北京时间每天 07:17 至 23:47，每小时第 17、47 分计划采样，共 34 次。以实际运行时间判断，当天第一次满足条件时通知，之后继续采集。初始策略可以在 [insight.py](insight.py) 的 `WINDOWS` 调整，采样时段另见工作流的 UTC cron。

| 北京时间 | 触发条件 |
| --- | --- |
| 07:00–13:59 | 指数 < 90，预计 +9 |
| 14:00–17:59 | 指数 < 95，预计至少 +7 |
| 18:00–20:59 | 指数 < 100，预计至少 +5 |
| 21:00–23:59 | 当天仍未提醒则兜底，指数不可用时也提醒 |

每日去重按北京时间自然日计算。系统不知道你是否已手动签到，已签请忽略。多个晚间时段可覆盖个别调度延迟，无法保证一定送达。[GitHub 调度说明](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)提示任务可能延迟或被丢弃，公开仓库 60 天没有活动可能停用定时工作流。建议每月查看运行记录、下载最新数据并检查是否需重新启用。不会为保活自动写仓库。

## 历史和策略复盘

工作流串行运行，使用只读 `GITHUB_TOKEN` 恢复同仓库默认分支的最新快照。每次产物 `insight-history` 含滚动 365 天的 `history.csv`，如有推送优先下载该次的 `insight-final`。每份快照保留 30 天（受仓库设置限制），持续运行时自动带入上一份数据。长时间停用前请先下载。不要删除最近运行或产物，否则可能丢失记录或当天去重状态。没有任何可用快照时，只有手动 setup 能重新初始化。

CSV 仅记录北京时间、指数、预计加分、来源状态、策略决策和推送状态。**公开仓库的产物和日志可被他人查看**，其中可推断提醒时间。不会上传原始响应、账号、Cookie、Key、回执 ID 或浏览器配置。下载解压后可在本地按小时比较有效样本、最低指数、平均加分、+9 和至少 +7 的占比，缺失数据不参与计算。

```powershell
python -m venv .venv
.venv\Scripts\python.exe monitor.py report "解压目录\history.csv"
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_insight*.py"
```

监测和以上离线测试只用 Python 标准库。Actions 使用 Ubuntu 自带 Python 3 和 GitHub CLI。按 31 天估计每月约 1,054 次计划运行，正常每日最多一条 Max 消息。[公开仓库标准运行器](https://docs.github.com/en/billing/concepts/product-billing/github-actions)目前免费，产物存储、私有仓库计算和 Max 配额请按账户核对。

## 故障与去重

- `config`、`denied`、`limited`、`invalid`、`rules` 会暂停后续 GLaDOS 请求。按顺序分别检查会话配置、正常登录/设备校验、限频、返回格式及规则变化。排除原因后手动运行 setup，限频期间请等待官网允许访问。不会切域名、重试验证、自动刷新会话或绕过限制。暂停期间保留晚间兜底。
- `unavailable` 表示临时网络错误、服务器错误或尚无数据，本次不重试。首个异常会令任务报错，后续相同状态会继续记录。历史读取、校验或预存失败时不发消息，避免因丢失去重状态而误发。
- 发送前先保存 `pending`。只有 [Max 原生接口](https://doc.max.ft07.com/api/send/) 返回 HTTP 200 和匹配的消息 ID 才记录 `accepted`，表示服务端受理。超时、回执异常为 `unknown`。发送阶段中断可能只留下 `pending`。这三种状态当天都不再尝试，包括兜底。回执不明时请查看 Max 投递记录并手动确认签到。
- `rejected` 表示明确拒绝或 Key 格式错误，后续推送暂停为 `blocked`。排除 Key、权限或限频问题后运行 setup，再按需运行 monitor。超过 5 分钟或跨日的预留标为 `expired`，不发送过期消息。
- 工作流停用、产物不可用、Max 故障或手机拦截时，晚间兜底也可能失效。若当天没收到提醒，请直接[打开官网签到](https://glados.space/console/checkin)。
