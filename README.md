# GitHub 热门库每日扫描

每天从 GitHub 里捞一批和这三个方向相关、星标靠前的仓库：

- **AI 学习**：机器学习、深度学习、大模型、AI Agent
- **网络工程**：网络自动化、实验网络、网络设备
- **量化交易**：量化研究、策略回测、算法交易

每个方向分成三块：

| 板块 | 看什么 |
| --- | --- |
| 新出现 | 最近新建、星标靠前的仓库 |
| 近期崛起 | 稍早创建、目前仍然热的仓库 |
| 高星库 | 长期项目里，最近两周还有推送的头部仓库 |

第二次及以后的扫描，会把上次没进过名单的仓库标成 🆕。

## 手动跑一次

```bash
python3 scan.py
```

只扫一个方向：

```bash
python3 scan.py --category quant
```

报告写在：

- `reports/latest.md`：始终是最近一次
- `reports/YYYY-MM-DD.md`：按本地日期留档，默认保留 180 天

脚本只用 Python 标准库，不需要安装依赖。

## 每天自动跑

`run.sh` 会在仓库目录里执行扫描，把当天报告提交并推送到远端，再把输出追加到 `logs/scan.log`。

定时任务（本机时区每天 08:05）：

```cron
5 8 * * * /home/alvin/GitHub/GitHub-Search/run.sh
```

查看或改时间：

```bash
crontab -l
crontab -e
```

## 配置 GitHub token

不配置也能跑。匿名搜索大约每分钟 10 次，三个方向扫完大概要一分钟多。

配置 token 后额度大约是每分钟 30 次，扫描会快一些。token 放在下面任意一处，不要提交到 git：

- 环境变量 `GITHUB_TOKEN` 或 `GH_TOKEN`
- 项目里的 `.env`
- `~/.config/secrets/github.env`

文件格式：

```bash
GITHUB_TOKEN=ghp_你的token
```

经典 token 勾选 `public_repo` 的只读权限即可（fine-grained token 对公开仓库搜索一般不用额外仓库权限）。

## 改扫描范围

关键词、时间窗口和星标门槛都在 `scan.py` 顶部的 `CATEGORIES`。

GitHub 搜索有两条硬限制，改关键词时要守住：

- 一条查询最多 5 个 `OR`，总长不超过 256 个字符。多出来的词拆到下一个 `keyword_groups`。
- 不要加括号。括号会让 `created`、`stars` 这些条件失效。限定词写在整组关键词后面即可。

多个 `topic:` 也不能用 `OR` 拼在一起，所以长期高星库是按 topic 分条请求再合并的。

名单怎么分：

- **新出现**：AI 看近 14 天，网络工程和量化看近 30 天
- **近一年崛起**：创建不满一年、又不在「新出现」里的仓库
- **长期高星库**：创建超过一年，并且最近 14 天还有推送

第二次开始，新进入名单的仓库会标 🆕。已经见过的名字记在 `data/state.json`。
