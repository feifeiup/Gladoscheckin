"""One read-only observation and an optional ServerChan Max reminder."""

import http.client
import json
import os
import re
from bisect import bisect_right
from datetime import date, timedelta, timezone

BEIJING = timezone(timedelta(hours=8))
BOUNDS = (90, 95, 100, 110, 131)
POINTS = (9, 7, 5, 3, 2, 1)
LABELS = ("<90", "90-94", "95-99", "100-109", "110-130", ">130")
# (北京起始分钟（自零点起）, 最低 Cable Bonus)，0 表示无需指数的兜底
WINDOWS = ((7 * 60, 9), (18 * 60, 7), (21 * 60, 5), (22 * 60 + 30, 0))
PAUSE = {"config", "denied", "limited", "invalid", "rules"}
NETWORK_PAGE = "https://glados.space/console/network"
CHECKIN_PAGE = "https://glados.space/console/checkin"


def bonus(score):
    return POINTS[bisect_right(BOUNDS, score)]


def reason(hour, score, minute=0):
    for start, minimum in reversed(WINDOWS):
        if hour * 60 + minute >= start:
            if minimum == 0:
                return "fallback"
            if score is not None and bonus(score) >= minimum:
                return "target"
            break
    return "wait"


def request(host, path, headers, payload=None):
    # HTTPSConnection never follows redirects or retries a POST.
    connection = http.client.HTTPSConnection(host, timeout=15)
    try:
        body = None if payload is None else json.dumps(payload).encode()
        connection.request("GET" if body is None else "POST", path, body, headers)
        response = connection.getresponse()
        if response.status != 200:
            return response.status, None
        raw = response.read(1_048_577)
        if len(raw) > 1_048_576 or response.headers.get_content_type() != "application/json":
            return 200, None
        try:
            return 200, json.loads(raw)
        except (ValueError, RecursionError):
            return 200, None
    except (OSError, http.client.HTTPException, ValueError):
        return 0, None
    finally:
        connection.close()


def parse_insight(status, result):
    if status == 429:
        return "limited", None
    if status == 0 or 500 <= status < 600:
        return "unavailable", None
    if status != 200:
        return "denied", None
    if not isinstance(result, dict) or type(result.get("code")) is not int:
        return "invalid", None
    if result["code"] != 0:
        return "denied", None
    data = result.get("data")
    if not isinstance(data, dict):
        return "invalid", None
    if data.get("ready") is False:
        return "unavailable", None
    current = data.get("current")
    if data.get("ready") is not True or not isinstance(current, dict):
        return "invalid", None
    score = current.get("score")
    if type(score) is not int or not 0 <= score <= 9999:
        return "invalid", None
    tiers = data.get("tiers")
    if not isinstance(tiers, list) or len(tiers) != len(POINTS):
        return "rules", None
    for tier, label, points in zip(tiers, LABELS, POINTS):
        if not isinstance(tier, dict) or not isinstance(tier.get("label"), str):
            return "rules", None
        normalized = re.sub(r"\s+", "", tier["label"]).replace("–", "-")
        if normalized != label or type(tier.get("points")) is not int or tier["points"] != points:
            return "rules", None
    return "ok", score


def observe():
    raw = os.getenv("GLADOS_MONITOR_COOKIE", "").strip()
    ua = os.getenv("GLADOS_MONITOR_UA", "").strip()
    if not re.fullmatch(r"[ -~]+", ua) or not re.fullmatch(r"[ -~]+", raw):
        return "config", None
    parts = {}
    for item in re.sub(r"^cookie:\s*", "", raw, flags=re.I).split(";"):
        name, _, value = item.strip().partition("=")
        if name in ("gld:sess", "gld:sess.sig"):
            if name in parts or not value or "&" in value:
                return "config", None
            parts[name] = value
    if len(parts) != 2:
        return "config", None
    headers = {
        "Cookie": "; ".join(f"{k}={v}" for k, v in parts.items()),
        "User-Agent": ua, "Referer": NETWORK_PAGE, "Accept": "application/json",
    }
    return parse_insight(*request("glados.space", "/api/user/network-insight", headers))


def max_host(key):
    match = re.fullmatch(r"scx-([0-9]{1,20})-[A-Za-z0-9]{24}", key)
    return f"{match[1]}.max.ft07.com" if match else None


# Update this non-secret date when rotating the Cloudflare dispatch token.
DISPATCH_EXPIRY = date(2027, 1, 16)


def dispatch_notice(at):
    if os.getenv("GITHUB_REPOSITORY", "").lower() != "feifeiup/gladoscheckin":
        return ""
    days = (DISPATCH_EXPIRY - at.astimezone(BEIJING).date()).days
    if 0 <= days <= 7:
        return f"调度令牌预计 {DISPATCH_EXPIRY} 到期，请及时更新。"
    return ""


def notify(key, at, score, trigger):
    host = max_host(key)
    if not host:
        return "rejected"
    title = "GLaDOS · 晚间签到提醒" if trigger == "fallback" else "GLaDOS · 现在适合签到"
    detail = ("暂时无法获取指数，请直接查看官网。"
              if score is None else f"指数 {score}，预计 Cable Bonus +{bonus(score)} 分。")
    short = f"北京时间 {at:%H:%M}，{detail}请手动签到，已签可忽略。"
    short += dispatch_notice(at)
    payload = {
        "title": title, "short": short,
        "desp": f"{short}\n\n[打开官网手动签到]({CHECKIN_PAGE}) · [查看实时指数]({NETWORK_PAGE})"
                "\n\n实际奖励以签到时官网结算为准。",
    }
    status, result = request(host, "/v1/send", {
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
    }, payload)
    if status in (400, 401, 403, 429):
        return "rejected"
    if status == 200 and isinstance(result, dict) and "error" not in result:
        pushid = result.get("pushid")
        if (isinstance(pushid, str) and re.fullmatch(r"[0-9]+", pushid)
                and result.get("message_id") == pushid and result.get("code", 0) == 0):
            return "accepted"
    return "unknown"
