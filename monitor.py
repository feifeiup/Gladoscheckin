"""GitHub Actions entry points. Only sanitized CSV crosses job boundaries."""

import csv
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from insight import BEIJING, PAUSE, bonus, max_host, notify, observe, reason

HISTORY = Path("monitor-data/history.csv")
FIELDS = ("beijing", "index", "bonus", "source", "decision", "delivery")
LOCKED = {"pending", "accepted", "unknown"}


def output(name, value):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        print(f"{name}={value}", file=stream)


def latest(artifacts, repo_id, branch):
    candidates = []
    for item in artifacts:
        if item["name"] not in ("insight-history", "insight-final") or item["expired"]:
            continue
        run = item["workflow_run"]
        if (run["head_repository_id"] == run["repository_id"] == repo_id
                and run["head_branch"] == branch):
            candidates.append(item)
    return max(candidates, key=lambda a: (a["created_at"], a["id"]), default=None)


def locate():
    # Only numeric IDs and two literal names can reach workflow outputs.
    raw = subprocess.check_output(
        ["gh", "api", "repos/{owner}/{repo}/actions/artifacts?per_page=100"],
        stderr=subprocess.DEVNULL, timeout=25,
    )
    item = latest(json.loads(raw)["artifacts"], int(os.environ["GITHUB_REPOSITORY_ID"]),
                  os.environ["GITHUB_REF_NAME"])
    if item:
        output("run", int(item["workflow_run"]["id"]))
        output("name", item["name"])
    elif os.environ["MODE"] != "setup":
        raise ValueError("missing history")


def read_history(path):
    if path.stat().st_size > 4_000_000:
        raise ValueError("oversize history")
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        rows = list(reader)
        if reader.fieldnames != list(FIELDS) or not rows:
            raise ValueError("invalid history")
    for row in rows:
        at = datetime.fromisoformat(row["beijing"])
        if (at.tzinfo != BEIJING or at.isoformat(timespec="seconds") != row["beijing"]
                or row["source"] not in PAUSE | {"ok", "unavailable"}
                or row["decision"] not in {"setup", "wait", "duplicate", "target", "fallback"}
                or row["delivery"] not in LOCKED | {"none", "rejected", "blocked", "expired"}
                or None in row):
            raise ValueError("invalid entry")
        if row["source"] == "ok":
            score = int(row["index"])
            if not 0 <= score <= 9999 or row["index"] != str(score) or row["bonus"] != str(bonus(score)):
                raise ValueError("invalid sample")
        elif row["index"] or row["bonus"]:
            raise ValueError("unexpected score")
    return rows


def save(rows, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def prepare(rows, at, setup):
    day = at.date().isoformat()
    cutoff = (at.date() - timedelta(days=364)).isoformat()
    rows = [row for row in rows if row["beijing"][:10] >= cutoff]
    previous = rows[-1] if rows else {}
    if not setup and previous.get("source") in PAUSE:
        source, score = previous["source"], None
        print("指数采集已暂停，检查后手动运行 setup。")
    else:
        source, score = observe()
    triggered = reason(at.hour, score, at.minute)
    delivery = "none"
    if setup:
        triggered = "setup"
    elif any(r["beijing"][:10] == day and r["delivery"] in LOCKED for r in rows):
        triggered = "duplicate"
    elif previous.get("delivery") in ("rejected", "blocked"):
        delivery = "blocked"
    elif triggered in ("target", "fallback"):
        delivery = "pending"
    rows.append({
        "beijing": at.isoformat(timespec="seconds"),
        "index": "" if score is None else str(score),
        "bonus": "" if score is None else str(bonus(score)),
        "source": source, "decision": triggered, "delivery": delivery,
    })
    return rows


def should_sample_slot(raw_slot, now, rows):
    """Accept a current Cron slot once, using the actual timestamps in history."""
    if not re.fullmatch(r"[0-9]{10}", raw_slot):
        raise ValueError("invalid cron slot")
    slot = datetime.fromtimestamp(int(raw_slot), BEIJING)
    if not (7 <= slot.hour <= 23 and slot.minute in (17, 47) and slot.second == 0):
        raise ValueError("invalid cron slot")
    timestamp = slot.isoformat(timespec="seconds")
    if not timedelta(0) <= now - slot < timedelta(minutes=30):
        print(f"计划时点 {timestamp} 已过期或尚未到达，跳过采集。")
        return False
    if any(timestamp <= row["beijing"] and row["decision"] != "setup" for row in rows):
        print(f"计划时点 {timestamp} 已采集，跳过重复触发。")
        return False
    print(f"计划时点 {timestamp}，采集延迟 {int((now - slot).total_seconds())} 秒。")
    return True


def sample():
    setup = os.environ["MODE"] == "setup"
    if os.environ.get("PREVIOUS_RUN"):
        rows = read_history(HISTORY)
    elif setup:
        rows = []
    else:
        raise ValueError("setup required")
    now = datetime.now(BEIJING)
    raw_slot = os.getenv("CRON_SLOT")
    if raw_slot and not should_sample_slot(raw_slot, now, rows):
        return
    rows = prepare(rows, now, setup)
    save(rows, HISTORY)
    current = rows[-1]
    print(f"采集 {current['source']}，决策 {current['decision']}，通知 {current['delivery']}")
    output("saved", 1)
    output("send", int(current["delivery"] == "pending"))
    output("new_error", int(current["source"] != "ok" and
                            (setup or len(rows) < 2 or current["source"] != rows[-2]["source"])))


def deliver(row, now, key):
    if row["delivery"] != "pending" or row["decision"] not in {"target", "fallback"}:
        raise ValueError("no reservation")
    at = datetime.fromisoformat(row["beijing"])
    if now.date() != at.date() or not timedelta(0) <= now - at < timedelta(minutes=5):
        return "expired"
    score = int(row["index"]) if row["index"] else None
    return notify(key, at, score, row["decision"])


def report(rows):
    """Compare time slots using observed samples only, without assuming check-in."""
    print("北京时间  有效/总样本  最低指数  平均加分  +9占比  至少+7占比")
    for hour in range(24):
        group = [r for r in rows if int(r["beijing"][11:13]) == hour]
        if not group:
            continue
        scores = [int(r["index"]) for r in group if r["source"] == "ok"]
        n = len(scores)
        counts = f"{hour:02d}:00     {n:4}/{len(group):<4}"
        if not scores:
            print(counts, "  无有效数据")
            continue
        points = [bonus(s) for s in scores]
        print(f"{counts}   {min(scores):5}     {sum(points)/n:5.2f}    "
              f"{points.count(9)/n:5.1%}    {sum(p >= 7 for p in points)/n:5.1%}")


def main(command):
    if command == "locate":
        locate()
    elif command == "sample":
        sample()
    elif command == "report":
        report(read_history(Path(sys.argv[2])))
    elif command == "key":
        if not max_host(os.getenv("SERVERCHAN_MAX_SENDKEY", "").strip()):
            print("请在 Actions Secrets 配置新版 SERVERCHAN_MAX_SENDKEY。")
            return 1
        print("Max Key 格式正确，未发送测试消息。")
    elif command == "send":
        rows = read_history(HISTORY)
        key = os.getenv("SERVERCHAN_MAX_SENDKEY", "").strip()
        result = deliver(rows[-1], datetime.now(BEIJING), key)
        rows[-1]["delivery"] = result
        save(rows, HISTORY)
        print(f"Max 受理状态 {result}")
        if result != "accepted":
            return 1
    else:
        raise ValueError("unknown command")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1]))
    except Exception:
        # Exceptions may contain HTTP headers, environment values, or signed URLs.
        print("运行失败。请核查 Actions 读取权限、历史产物完整性及 setup 初始化状态。")
        sys.exit(1)
