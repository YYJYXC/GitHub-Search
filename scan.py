#!/usr/bin/env python3
"""Scan GitHub for active repositories in three tracks and write a daily digest.

Tracks: AI learning, network engineering, quantitative trading.
Uses the public Search API. A token raises the rate limit from 10 to 30
requests per minute. Set GITHUB_TOKEN, or put it in .env or
~/.config/secrets/github.env.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPORT_DIR = ROOT / "reports"
DATA_DIR = ROOT / "data"
STATE_PATH = DATA_DIR / "state.json"
USER_AGENT = "github-hot-scan/1.0"
API = "https://api.github.com/search/repositories"
KEEP_REPORT_DAYS = 180

# GitHub 限制：一条查询最多 5 个 OR，总长 256 字符。
# 不要加括号，括号会让限定条件失效或匹配到全站。
# 限定词（created、stars、archived）放在整条查询末尾，会作用到每个 OR 分支。
# 名字或简介里对不上 match_terms 的结果会丢掉，避免只在 README 里蹭到关键词。
CATEGORIES: list[dict] = [
    {
        "id": "ai",
        "title": "AI 学习",
        "blurb": "机器学习、深度学习、大模型和常用学习框架。",
        "keyword_groups": [
            '"machine learning" OR "deep learning" OR "large language model" OR 机器学习 OR 深度学习 OR pytorch',
            'transformers OR langchain OR ollama OR 大模型 OR huggingface OR "neural network"',
        ],
        "match_terms": [
            "machine learning",
            "deep learning",
            "large language model",
            "机器学习",
            "深度学习",
            "大模型",
            "pytorch",
            "transformers",
            "langchain",
            "ollama",
            "huggingface",
            "neural network",
            "tensorflow",
            "scikit-learn",
            "scikit learn",
        ],
        "new_days": 14,
        "new_min_stars": 30,
        "rising_min_stars": 80,
        "established_groups": [
            '"machine learning" OR "deep learning" OR pytorch OR tensorflow OR transformers OR scikit-learn',
        ],
        "established_topics": [],
        "established_min_stars": 2000,
    },
    {
        "id": "network",
        "title": "网络工程",
        "blurb": "网络自动化、实验网络、网络设备与网络工程实践。",
        "keyword_groups": [
            '"network automation" OR "network engineering" OR netmiko OR napalm OR nornir OR containerlab',
            '网络工程 OR 网络自动化 OR scrapli OR pyats OR "packet tracer"',
        ],
        "match_terms": [
            "network automation",
            "network engineering",
            "network",
            "netmiko",
            "napalm",
            "nornir",
            "containerlab",
            "scrapli",
            "pyats",
            "packet tracer",
            "网络工程",
            "网络自动化",
            "路由",
            "交换",
            "cisco",
            "mikrotik",
        ],
        "new_days": 30,
        "new_min_stars": 3,
        "rising_min_stars": 10,
        "established_groups": [],
        "established_topics": ["network-automation"],
        "established_min_stars": 200,
    },
    {
        "id": "quant",
        "title": "量化交易",
        "blurb": "量化研究、策略回测和算法交易框架。",
        "keyword_groups": [
            '"quantitative trading" OR "algorithmic trading" OR 量化交易 OR freqtrade OR qlib OR vnpy',
            "backtrader OR 策略回测 OR 量化研究 OR backtesting OR zipline",
        ],
        "match_terms": [
            "quantitative",
            "algorithmic trading",
            "quant",
            "量化",
            "回测",
            "freqtrade",
            "qlib",
            "vnpy",
            "backtrader",
            "backtesting",
            "backtest",
            "zipline",
            "trading",
            "策略",
        ],
        "new_days": 30,
        "new_min_stars": 5,
        "rising_min_stars": 20,
        "established_groups": [],
        "established_topics": ["algorithmic-trading", "quantitative-finance"],
        "established_min_stars": 300,
    },
]

NEW_LIMIT = 10
RISING_LIMIT = 8
ESTABLISHED_LIMIT = 5
ACTIVE_DAYS = 14
# 简介里塞这些词、或者仓库名被连字符拉得很长的，多半是带货文，不进日报。
REJECT_TERMS = ("uncensored", "虚拟卡", "usdt", "闲置算力")
# 高星库只收创建超过这么久的仓库，最近一年的热度放在「崛起」里。
ESTABLISHED_AGE_DAYS = 365
MAX_ORS = 5


@dataclass
class Repo:
    full_name: str
    url: str
    description: str
    stars: int
    language: str | None
    created: str
    pushed: str
    topics: list[str]

    @classmethod
    def from_item(cls, item: dict) -> Repo:
        return cls(
            full_name=item["full_name"],
            url=item["html_url"],
            description=item.get("description") or "",
            stars=int(item.get("stargazers_count") or 0),
            language=item.get("language"),
            created=(item.get("created_at") or "")[:10],
            pushed=(item.get("pushed_at") or "")[:10],
            topics=list(item.get("topics") or []),
        )


class SearchError(Exception):
    pass


class GitHubSearch:
    def __init__(self, token: str | None) -> None:
        self.token = token
        self.interval = 1.2 if token else 7.0
        self._last = 0.0
        self.remaining: str | None = None

    def search(self, query: str, per_page: int = 30) -> tuple[list[Repo], int]:
        if len(query) > 256:
            raise SearchError(f"查询超过 256 字符（{len(query)}）：{query}")
        params = urllib.parse.urlencode(
            {
                "q": query,
                "sort": "stars",
                "order": "desc",
                "per_page": str(per_page),
            }
        )
        url = f"{API}?{params}"
        payload = self._get(url)
        repos = [Repo.from_item(item) for item in payload.get("items") or []]
        return repos, int(payload.get("total_count") or 0)

    def _get(self, url: str) -> dict:
        last_error = "unknown error"
        for attempt in range(3):
            self._pace()
            req = urllib.request.Request(url, headers=self._headers())
            try:
                with urllib.request.urlopen(req, timeout=45) as resp:
                    self._last = time.monotonic()
                    self.remaining = resp.headers.get("X-RateLimit-Remaining")
                    return json.load(resp)
            except urllib.error.HTTPError as exc:
                self._last = time.monotonic()
                body = exc.read().decode("utf-8", errors="replace")
                last_error = brief_http(exc.code, body)
                if exc.code in (403, 429) and attempt < 2:
                    self._sleep_for_limit(exc.headers)
                    continue
                raise SearchError(last_error) from exc
            except urllib.error.URLError as exc:
                last_error = f"网络错误: {exc.reason}"
                if attempt < 2:
                    time.sleep(3)
                    continue
                raise SearchError(last_error) from exc
        raise SearchError(last_error)

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _pace(self) -> None:
        elapsed = time.monotonic() - self._last
        if self._last and elapsed < self.interval:
            time.sleep(self.interval - elapsed)

    def _sleep_for_limit(self, headers) -> None:
        reset = headers.get("X-RateLimit-Reset") if headers else None
        if reset:
            wait = max(0, int(reset) - time.time()) + 1
        else:
            wait = 15
        wait = min(wait, 75)
        print(f"触发搜索限流，等待 {wait:.0f} 秒后重试", file=sys.stderr)
        time.sleep(wait)


def brief_http(status: int, body: str) -> str:
    message = body[:160]
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        errors = data.get("errors") or []
        if errors and isinstance(errors, list) and isinstance(errors[0], dict):
            message = str(errors[0].get("message") or data.get("message") or message)
        else:
            message = str(data.get("message") or message)
    lowered = message.lower()
    if "rate limit" in lowered:
        return "搜索额度用完了"
    if "five and" in lowered or "or / not" in lowered:
        return "一条查询里的 OR 超过了 5 个"
    return f"HTTP {status}: {message}"


def load_token() -> str | None:
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    for path in (ROOT / ".env", Path.home() / ".config" / "secrets" / "github.env"):
        token = token_from_file(path)
        if token:
            return token
    return None


def token_from_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() in {"GITHUB_TOKEN", "GH_TOKEN"}:
            return value.strip().strip('"').strip("'")
    return None


def load_state() -> dict:
    if not STATE_PATH.is_file():
        return {"seen": {}}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"seen": {}}
    data.setdefault("seen", {})
    return data


def save_state(seen: dict[str, str], local_today: date) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Keep the index from growing without bound.
    if len(seen) > 4000:
        ranked = sorted(seen.items(), key=lambda item: item[1], reverse=True)
        seen = dict(ranked[:4000])
    payload = {
        "last_run": datetime.now().astimezone().isoformat(timespec="seconds"),
        "report_date": iso(local_today),
        "seen": seen,
    }
    STATE_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def iso(day: date) -> str:
    return day.isoformat()


def or_count(expr: str) -> int:
    return len(re.findall(r"\bOR\b", expr))


def keyword_query(keywords: str, extra: str) -> str:
    return f"{keywords} archived:false fork:false {extra}"


def topic_query(topic: str, extra: str) -> str:
    return f"topic:{topic} archived:false fork:false {extra}"


def validate_categories() -> None:
    for category in CATEGORIES:
        groups = category["keyword_groups"] + category["established_groups"]
        for group in groups:
            count = or_count(group)
            if count > MAX_ORS:
                raise SystemExit(
                    f"{category['title']} 的关键词有 {count} 个 OR，GitHub 最多允许 {MAX_ORS} 个"
                )
            if "(" in group or ")" in group:
                raise SystemExit(f"{category['title']} 的关键词不要加括号：{group}")


def rejected(repo: Repo) -> bool:
    name = repo.full_name.split("/", 1)[-1]
    if name.count("-") >= 8:
        return True
    hay = f"{repo.full_name} {repo.description}".lower()
    return any(term in hay for term in REJECT_TERMS)


def mentions(repo: Repo, terms: list[str]) -> bool:
    hay = f"{repo.full_name} {repo.description}".lower().replace("-", " ").replace("_", " ")
    for term in terms:
        needle = re.escape(term.lower().replace("-", " ").replace("_", " "))
        if re.search(rf"(?<![a-z0-9]){needle}(?![a-z0-9])", hay):
            return True
    return False


def take_unique(
    repos: list[Repo],
    limit: int,
    blocked: set[str],
    terms: list[str] | None = None,
) -> list[Repo]:
    chosen: list[Repo] = []
    seen: set[str] = set()
    for repo in sorted(repos, key=lambda item: item.stars, reverse=True):
        if repo.full_name in blocked or repo.full_name in seen or rejected(repo):
            continue
        if terms is not None and not mentions(repo, terms):
            continue
        seen.add(repo.full_name)
        chosen.append(repo)
        if len(chosen) >= limit:
            break
    return chosen


def run_queries(
    client: GitHubSearch,
    queries: list[str],
    per_page: int = 30,
) -> tuple[list[Repo], list[str]]:
    found: list[Repo] = []
    errors: list[str] = []
    for query in queries:
        if len(query) > 256:
            errors.append(f"查询超过 256 字符（{len(query)}）")
            print(f"  跳过超长查询：{query}", file=sys.stderr)
            continue
        print(f"  {query}", file=sys.stderr)
        try:
            repos, _total = client.search(query, per_page=per_page)
            found.extend(repos)
        except SearchError as exc:
            errors.append(str(exc))
            print(f"  失败：{exc}", file=sys.stderr)
    return found, errors


def scan_category(
    client: GitHubSearch,
    category: dict,
    utc_today: date,
) -> dict:
    new_start = utc_today - timedelta(days=category["new_days"])
    rising_start = utc_today - timedelta(days=ESTABLISHED_AGE_DAYS)
    rising_end = new_start - timedelta(days=1)
    active_start = utc_today - timedelta(days=ACTIVE_DAYS)
    terms = category["match_terms"]

    new_extra = f"created:>={iso(new_start)} stars:>={category['new_min_stars']}"
    rising_extra = (
        f"created:{iso(rising_start)}..{iso(rising_end)} "
        f"stars:>={category['rising_min_stars']}"
    )
    established_extra = (
        f"pushed:>={iso(active_start)} created:<{iso(rising_start)} "
        f"stars:>={category['established_min_stars']}"
    )

    new_queries = [keyword_query(group, new_extra) for group in category["keyword_groups"]]
    rising_keyword_queries = [
        keyword_query(group, rising_extra) for group in category["keyword_groups"]
    ]
    rising_topic_queries = [
        topic_query(topic, rising_extra) for topic in category["established_topics"]
    ]
    established_keyword_queries = [
        keyword_query(group, established_extra) for group in category["established_groups"]
    ]
    established_topic_queries = [
        topic_query(topic, established_extra) for topic in category["established_topics"]
    ]

    result: dict = {
        "title": category["title"],
        "blurb": category["blurb"],
        "windows": {
            "new_days": category["new_days"],
            "active_days": ACTIVE_DAYS,
            "established_age_days": ESTABLISHED_AGE_DAYS,
        },
        "queries": [
            *new_queries,
            *rising_keyword_queries,
            *rising_topic_queries,
            *established_keyword_queries,
            *established_topic_queries,
        ],
        "bucket_errors": {"new": [], "rising": [], "established": []},
        "new": [],
        "rising": [],
        "established": [],
    }

    print(f"扫描 {category['title']}", file=sys.stderr)
    fresh, new_errors = run_queries(client, new_queries)
    result["bucket_errors"]["new"] = new_errors
    result["new"] = take_unique(fresh, NEW_LIMIT, set(), terms)

    rising_from_keywords, rising_errors = run_queries(client, rising_keyword_queries)
    rising_from_topics, topic_errors = run_queries(client, rising_topic_queries)
    result["bucket_errors"]["rising"] = rising_errors + topic_errors
    blocked = {repo.full_name for repo in result["new"]}
    rising_kept = [repo for repo in rising_from_keywords if mentions(repo, terms)]
    result["rising"] = take_unique(rising_kept + rising_from_topics, RISING_LIMIT, blocked)

    established_from_keywords, established_errors = run_queries(
        client, established_keyword_queries, per_page=40
    )
    established_from_topics, established_topic_errors = run_queries(
        client, established_topic_queries, per_page=20
    )
    result["bucket_errors"]["established"] = established_errors + established_topic_errors
    blocked = {repo.full_name for repo in result["new"] + result["rising"]}
    established_kept = [repo for repo in established_from_keywords if mentions(repo, terms)]
    result["established"] = take_unique(
        established_kept + established_from_topics,
        ESTABLISHED_LIMIT,
        blocked,
    )
    return result


def cell(text: str, limit: int = 72) -> str:
    cleaned = re.sub(r"\s+", " ", text or "").strip().replace("|", "\\|")
    if not cleaned:
        return "—"
    if len(cleaned) > limit:
        return cleaned[: limit - 1] + "…"
    return cleaned


def repo_rows(repos: list[Repo], seen: dict[str, str], badge: bool) -> list[str]:
    rows = [
        "| 仓库 | 星标 | 语言 | 创建 | 最近推送 | 简介 |",
        "| --- | ---: | --- | --- | --- | --- |",
    ]
    for repo in repos:
        mark = "🆕 " if badge and repo.full_name not in seen else ""
        name = f"{mark}[{repo.full_name}]({repo.url})"
        language = cell(repo.language or "—", 24)
        rows.append(
            "| "
            + " | ".join(
                [
                    name,
                    f"{repo.stars:,}",
                    language,
                    repo.created or "—",
                    repo.pushed or "—",
                    cell(repo.description),
                ]
            )
            + " |"
        )
    return rows


def render_report(
    sections: list[dict],
    local_now: datetime,
    seen: dict[str, str],
    first_run: bool,
    authed: bool,
) -> str:
    badge = not first_run
    lines = [
        f"# GitHub 热门库日报 · {local_now.strftime('%Y-%m-%d')}",
        "",
        f"生成时间：{local_now.strftime('%Y-%m-%d %H:%M %Z')}",
        "",
        "每个方向三块：",
        "",
        "- **新出现**：最近这段时间新建、星标靠前的仓库。",
        "- **近一年崛起**：创建还不满一年，但已经不在「新出现」那一档里。",
        "- **长期高星库**：创建超过一年，并且最近两周还有推送。",
        "",
    ]
    if badge:
        lines.append("相比上次扫描第一次进入名单的仓库标了 🆕。")
        lines.append("")
    else:
        lines.append("这是第一次扫描，所以没有标 🆕。从下次开始，新进入名单的仓库会标出来。")
        lines.append("")

    counts = []
    for section in sections:
        new_n = len(section["new"])
        rising_n = len(section["rising"])
        est_n = len(section["established"])
        fresh = 0
        if badge:
            fresh = sum(
                1
                for repo in section["new"] + section["rising"] + section["established"]
                if repo.full_name not in seen
            )
        counts.append(
            f"- {section['title']}：新品 {new_n}，崛起 {rising_n}，高星 {est_n}"
            + (f"，其中新上榜 {fresh}" if badge else "")
        )
    lines.extend(counts)
    lines.append("")

    for section in sections:
        windows = section["windows"]
        lines.append(f"## {section['title']}")
        lines.append("")
        lines.append(section["blurb"])
        lines.append("")
        flat_errors = [
            error
            for bucket in ("new", "rising", "established")
            for error in section["bucket_errors"][bucket]
        ]
        if flat_errors:
            for error in flat_errors:
                lines.append(f"> 有请求失败：{cell(error, 180)}")
            lines.append("")

        blocks = [
            (
                "new",
                f"### 近 {windows['new_days']} 天新出现",
                section["new"],
                "这次没有扫到达到星标门槛的新仓库。",
            ),
            (
                "rising",
                "### 近一年崛起",
                section["rising"],
                "这次没有扫到这一档的仓库。",
            ),
            (
                "established",
                f"### 创建超过一年、近 {windows['active_days']} 天还有更新的高星库",
                section["established"],
                "这次没有扫到最近有推送的高星库。",
            ),
        ]
        for bucket, title, repos, empty in blocks:
            lines.append(title)
            lines.append("")
            if repos:
                lines.extend(repo_rows(repos, seen, badge))
            elif section["bucket_errors"][bucket]:
                lines.append("这一档的请求没有成功。")
            else:
                lines.append(empty)
            lines.append("")

    lines.append("## 检索条件")
    lines.append("")
    lines.append(
        "数据来自 GitHub Search API，按星标降序。"
        + ("本次使用了 token。" if authed else "本次未配置 token，走的是匿名额度（搜索大约每分钟 10 次）。")
    )
    lines.append("")
    for section in sections:
        lines.append(f"### {section['title']}")
        lines.append("")
        for query in section["queries"]:
            lines.append(f"- `{query}`")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_reports(markdown: str, sections: list[dict], local_today: date) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    dated = REPORT_DIR / f"{iso(local_today)}.md"
    latest = REPORT_DIR / "latest.md"
    dated.write_text(markdown, encoding="utf-8")
    latest.write_text(markdown, encoding="utf-8")

    payload = {
        "date": iso(local_today),
        "categories": [
            {
                "id": section["title"],
                "new": [repo.full_name for repo in section["new"]],
                "rising": [repo.full_name for repo in section["rising"]],
                "established": [repo.full_name for repo in section["established"]],
            }
            for section in sections
        ],
    }
    (REPORT_DIR / "latest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    prune_reports(local_today)
    return dated


def prune_reports(local_today: date) -> None:
    cutoff = local_today - timedelta(days=KEEP_REPORT_DAYS)
    for path in REPORT_DIR.glob("????-??-??.md"):
        try:
            stamped = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if stamped < cutoff:
            path.unlink()


def displayed_names(sections: list[dict]) -> list[str]:
    names: list[str] = []
    for section in sections:
        for bucket in ("new", "rising", "established"):
            names.extend(repo.full_name for repo in section[bucket])
    return names


def print_summary(sections: list[dict], path: Path, first_run: bool, seen: dict[str, str]) -> None:
    print(f"报告已写入 {path}")
    print(f"最新一份 {REPORT_DIR / 'latest.md'}")
    for section in sections:
        names = [
            repo.full_name
            for repo in section["new"] + section["rising"] + section["established"]
        ]
        fresh = [name for name in names if name not in seen]
        extra = ""
        if not first_run:
            extra = f"，新上榜 {len(fresh)}"
        print(
            f"- {section['title']}：新品 {len(section['new'])}，"
            f"崛起 {len(section['rising'])}，高星 {len(section['established'])}{extra}"
        )
        for bucket in ("new", "rising", "established"):
            for error in section["bucket_errors"][bucket]:
                print(f"  失败：{error}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="扫描 GitHub 上 AI、网络工程、量化交易相关热门仓库")
    parser.add_argument(
        "--category",
        choices=[item["id"] for item in CATEGORIES],
        action="append",
        help="只扫某一个方向，可以重复传入。默认三个都扫。",
    )
    return parser.parse_args()


def main() -> int:
    validate_categories()
    args = parse_args()
    selected = CATEGORIES
    if args.category:
        wanted = set(args.category)
        selected = [item for item in CATEGORIES if item["id"] in wanted]

    token = load_token()
    client = GitHubSearch(token)
    local_now = datetime.now().astimezone()
    utc_today = datetime.now(timezone.utc).date()
    state = load_state()
    seen = dict(state.get("seen") or {})
    first_run = not STATE_PATH.is_file()

    print(
        "使用 token" if token else "未配置 GITHUB_TOKEN，按匿名额度限速",
        file=sys.stderr,
    )

    sections = [scan_category(client, category, utc_today) for category in selected]

    def section_empty(section: dict) -> bool:
        has_repos = bool(section["new"] or section["rising"] or section["established"])
        has_errors = any(section["bucket_errors"].values())
        return has_errors and not has_repos

    if sections and all(section_empty(section) for section in sections):
        print("扫描失败，没有写成报告。", file=sys.stderr)
        for section in sections:
            for bucket in ("new", "rising", "established"):
                for error in section["bucket_errors"][bucket]:
                    print(f"{section['title']}: {error}", file=sys.stderr)
        return 1

    markdown = render_report(sections, local_now, seen, first_run, bool(token))
    path = write_reports(markdown, sections, local_now.date())

    today = iso(local_now.date())
    for name in displayed_names(sections):
        seen.setdefault(name, today)
    save_state(seen, local_now.date())
    print_summary(sections, path, first_run, state.get("seen") or {})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
