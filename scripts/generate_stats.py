"""Generate dark-mode GitHub profile statistics and language breakdown SVGs."""

from __future__ import annotations

import html
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Official GitHub Linguist colors for common languages
LANGUAGE_COLORS: dict[str, str] = {
    "TypeScript": "#3178c6",
    "JavaScript": "#f1e05a",
    "Python": "#3572A5",
    "Go": "#00ADD8",
    "PHP": "#4F5D95",
    "HTML": "#e34c26",
    "CSS": "#663399",
    "SCSS": "#c6538c",
    "Shell": "#89e051",
    "Dockerfile": "#384d54",
    "Blade": "#f7523f",
    "SQL": "#e38c00",
    "TSX": "#3178c6",
    "Vue": "#41b883",
    "Java": "#b07219",
    "C#": "#178600",
    "Rust": "#dea584",
    "Other": "#8b949e",
}

THEME = {
    "bg": "#0d1117",
    "border": "#30363d",
    "text": "#e6edf3",
    "muted": "#8b949e",
    "accent": "#58a6ff",
    "track": "#21262d",
}

GRAPHQL_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    login
    publicRepos: repositories(privacy: PUBLIC, ownerAffiliations: OWNER) {
      totalCount
    }
    pullRequests {
      totalCount
    }
    issues {
      totalCount
    }
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      restrictedContributionsCount
      contributionCalendar {
        weeks {
          contributionDays {
            date
            contributionCount
          }
        }
      }
    }
    repositories(first: 100, ownerAffiliations: OWNER, isFork: false, orderBy: {field: PUSHED_AT, direction: DESC}) {
      nodes {
        name
        isArchived
        stargazerCount
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
  }
}
"""


def http_json(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, payload: dict[str, Any] | None = None) -> Any:
    """Send an HTTP request and parse the JSON response."""
    req_headers = {
        "User-Agent": "github-profile-stats-generator",
        "Accept": "application/json",
    }
    if headers:
        req_headers.update(headers)

    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    if data is not None:
        req_headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_via_graphql(username: str, token: str) -> dict[str, Any]:
    """Fetch complete profile metrics via GitHub GraphQL API."""
    now = datetime.now(timezone.utc)
    one_year_ago = now - timedelta(days=365)
    thirty_days_ago = (now - timedelta(days=30)).date()

    response = http_json(
        "https://api.github.com/graphql",
        method="POST",
        headers={"Authorization": f"bearer {token}"},
        payload={
            "query": GRAPHQL_QUERY,
            "variables": {
                "login": username,
                "from": one_year_ago.isoformat(),
                "to": now.isoformat(),
            },
        },
    )

    if "errors" in response and not response.get("data"):
        raise RuntimeError(f"GraphQL error: {response['errors']}")

    user = response["data"]["user"]
    if not user:
        raise RuntimeError(f"GitHub user '{username}' not found.")

    contrib = user["contributionsCollection"]
    commits_12m = int(contrib["totalCommitContributions"]) + int(contrib["restrictedContributionsCount"])

    contribs_30d = 0
    for week in contrib["contributionCalendar"]["weeks"]:
        for day in week["contributionDays"]:
            day_date = datetime.strptime(day["date"], "%Y-%m-%d").date()
            if day_date >= thirty_days_ago:
                contribs_30d += int(day["contributionCount"])

    stars = 0
    lang_bytes: dict[str, int] = {}
    lang_colors: dict[str, str] = {}

    for repo in user["repositories"]["nodes"]:
        if repo.get("isArchived"):
            continue
        stars += int(repo.get("stargazerCount", 0))
        for edge in repo["languages"]["edges"]:
            name = edge["node"]["name"]
            size = int(edge["size"])
            if size <= 0:
                continue
            lang_bytes[name] = lang_bytes.get(name, 0) + size
            if edge["node"].get("color"):
                lang_colors[name] = edge["node"]["color"]

    return {
        "username": user["login"],
        "commits_12m": commits_12m,
        "contribs_30d": contribs_30d,
        "public_repos": int(user["publicRepos"]["totalCount"]),
        "prs_and_issues": int(user["pullRequests"]["totalCount"]) + int(user["issues"]["totalCount"]),
        "stars": stars,
        "lang_bytes": lang_bytes,
        "lang_colors": lang_colors,
    }


def fetch_via_rest(username: str) -> dict[str, Any]:
    """Fallback using public GitHub REST API when no token is provided locally."""
    user = http_json(f"https://api.github.com/users/{urllib.parse.quote(username)}")
    repos = http_json(f"https://api.github.com/users/{urllib.parse.quote(username)}/repos?per_page=100&type=owner")

    stars = 0
    lang_bytes: dict[str, int] = {}
    for repo in repos:
        if repo.get("fork") or repo.get("archived"):
            continue
        stars += int(repo.get("stargazers_count", 0))
        langs = http_json(repo["languages_url"])
        for name, size in langs.items():
            lang_bytes[name] = lang_bytes.get(name, 0) + int(size)

    # Estimate recent public commits/events in last 30 days
    events = http_json(f"https://api.github.com/users/{urllib.parse.quote(username)}/events/public?per_page=100")
    now = datetime.now(timezone.utc)
    cutoff_30d = now - timedelta(days=30)
    commits_recent = 0
    contribs_30d = 0
    for ev in events:
        created = datetime.strptime(ev["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        ev_type = ev.get("type")
        if ev_type == "PushEvent":
            size = int(ev.get("payload", {}).get("size", 1))
            commits_recent += size
            if created >= cutoff_30d:
                contribs_30d += size
        elif created >= cutoff_30d and ev_type in {"PullRequestEvent", "IssuesEvent", "CreateEvent"}:
            contribs_30d += 1

    prs_and_issues = 0
    try:
        search = http_json(f"https://api.github.com/search/issues?q={urllib.parse.quote(f'author:{username}')}&per_page=1")
        prs_and_issues = int(search.get("total_count", 0))
    except urllib.error.URLError:
        prs_and_issues = 0

    return {
        "username": user["login"],
        "commits_12m": commits_recent,
        "contribs_30d": contribs_30d,
        "public_repos": int(user.get("public_repos", 0)),
        "prs_and_issues": prs_and_issues,
        "stars": stars,
        "lang_bytes": lang_bytes,
        "lang_colors": {},
    }


def compute_top_languages(
    lang_bytes: dict[str, int],
    lang_colors: dict[str, str],
    max_items: int = 5,
) -> list[tuple[str, float, str]]:
    """Convert raw language byte counts into sorted (name, percentage, color) tuples."""
    total = sum(lang_bytes.values())
    if total <= 0:
        return [("Other", 100.0, LANGUAGE_COLORS["Other"])]

    sorted_langs = sorted(lang_bytes.items(), key=lambda item: item[1], reverse=True)
    top = sorted_langs[:max_items]
    rest_bytes = sum(size for _, size in sorted_langs[max_items:])

    result: list[tuple[str, float, str]] = []
    for name, size in top:
        pct = (size / total) * 100.0
        color = lang_colors.get(name) or LANGUAGE_COLORS.get(name, LANGUAGE_COLORS["Other"])
        result.append((name, pct, color))

    if rest_bytes > 0:
        result.append(("Other", (rest_bytes / total) * 100.0, LANGUAGE_COLORS["Other"]))

    return result


def build_stats_svg(stats: dict[str, Any], updated_str: str) -> str:
    """Render the GitHub activity summary card SVG."""
    width = 460
    height = 220

    rows = [
        ("Commits (últimos 12 meses)", f"{stats['commits_12m']:,}".replace(",", "."), "M8 1.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13ZM0 8a8 8 0 1 1 16 0A8 8 0 0 1 0 8Zm8-3.5a.75.75 0 0 1 .75.75v2.99l1.96 1.18a.75.75 0 1 1-.77 1.29L7.6 9.31A.75.75 0 0 1 7.25 8.67V5.25A.75.75 0 0 1 8 4.5Z"),
        ("Contribuições (últimos 30 dias)", f"{stats['contribs_30d']:,}".replace(",", "."), "M9.5 2.75a.75.75 0 0 0-1.5 0v1.5a.75.75 0 0 0 1.5 0v-1.5Zm3.72 1.53a.75.75 0 0 0-1.06-1.06l-1.06 1.06a.75.75 0 1 0 1.06 1.06l1.06-1.06ZM6.9 4.28a.75.75 0 0 0-1.06-1.06L4.78 4.28a.75.75 0 1 0 1.06 1.06L6.9 4.28ZM8 6.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7Z"),
        ("Repositórios públicos", f"{stats['public_repos']:,}".replace(",", "."), "M2 2.5A2.5 2.5 0 0 1 4.5 0h8.75a.75.75 0 0 1 .75.75v12.5a.75.75 0 0 1-.75.75h-2.5a.75.75 0 0 1 0-1.5h1.75v-2h-8a1 1 0 0 0-.714 1.7.75.75 0 1 1-1.072 1.05A2.495 2.495 0 0 1 2 11.5Zm10.5-1h-8a1 1 0 0 0-1 1v6.708A2.486 2.486 0 0 1 4.5 9h8Z"),
        ("PRs & Issues", f"{stats['prs_and_issues']:,}".replace(",", "."), "M1.5 3.25a2.25 2.25 0 1 1 3 2.122v5.256a2.251 2.251 0 1 1-1.5 0V5.372A2.25 2.25 0 0 1 1.5 3.25Zm5.677-.177L9.573.677A.25.25 0 0 1 10 .854V2.5h1A2.5 2.5 0 0 1 13.5 5v5.628a2.251 2.251 0 1 1-1.5 0V5a1 1 0 0 0-1-1h-1v1.646a.25.25 0 0 1-.427.177L7.177 3.427a.25.25 0 0 1 0-.354Z"),
        ("Estrelas recebidas", f"{stats['stars']:,}".replace(",", "."), "M8 .25a.75.75 0 0 1 .673.418l1.882 3.815 4.21.612a.75.75 0 0 1 .416 1.279l-3.046 2.97.719 4.192a.751.751 0 0 1-1.088.791L8 12.347l-3.766 1.98a.75.75 0 0 1-1.088-.79l.72-4.194L.818 6.374a.75.75 0 0 1 .416-1.28l4.21-.611L7.327.668A.75.75 0 0 1 8 .25Z"),
    ]

    row_elements: list[str] = []
    start_y = 62
    step_y = 26
    for idx, (label, value, icon_path) in enumerate(rows):
        y = start_y + idx * step_y
        row_elements.append(
            f'  <g transform="translate(24, {y - 12})">\n'
            f'    <svg width="16" height="16" viewBox="0 0 16 16" fill="{THEME["accent"]}">'
            f'<path d="{icon_path}"/></svg>\n'
            f'  </g>\n'
            f'  <text x="50" y="{y}" class="label">{html.escape(label)}</text>\n'
            f'  <text x="{width - 24}" y="{y}" text-anchor="end" class="value">{html.escape(value)}</text>'
        )

    username = html.escape(stats["username"])
    return (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Estatísticas do GitHub">\n'
        f'  <style>\n'
        f'    .title {{ font: 600 16px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {THEME["text"]}; }}\n'
        f'    .label {{ font: 400 13px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {THEME["muted"]}; }}\n'
        f'    .value {{ font: 700 13px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {THEME["text"]}; }}\n'
        f'    .footer {{ font: 400 11px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {THEME["muted"]}; }}\n'
        f'  </style>\n'
        f'  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" fill="{THEME["bg"]}" stroke="{THEME["border"]}"/>\n'
        f'  <text x="24" y="34" class="title">Atividade no GitHub</text>\n'
        + "\n".join(row_elements)
        + f'\n  <line x1="24" y1="{height - 34}" x2="{width - 24}" y2="{height - 34}" stroke="{THEME["border"]}" stroke-width="1"/>\n'
        f'  <text x="24" y="{height - 15}" class="footer">@{username} • Atualizado em {html.escape(updated_str)}</text>\n'
        f'</svg>\n'
    )


def build_langs_svg(languages: list[tuple[str, float, str]], updated_str: str) -> str:
    """Render the top languages progress bar and legend SVG."""
    width = 460
    height = 220
    bar_x = 24
    bar_y = 54
    bar_width = width - 48
    bar_height = 10

    bar_segments: list[str] = []
    cursor = float(bar_x)
    for idx, (name, pct, color) in enumerate(languages):
        seg_w = (pct / 100.0) * bar_width
        if idx == len(languages) - 1:
            seg_w = max(0.0, (bar_x + bar_width) - cursor)
        if seg_w > 0:
            bar_segments.append(
                f'    <rect x="{cursor:.2f}" y="{bar_y}" width="{seg_w:.2f}" height="{bar_height}" '
                f'fill="{html.escape(color)}"><title>{html.escape(name)}: {pct:.1f}%</title></rect>'
            )
            cursor += seg_w

    legend_items: list[str] = []
    col_x = [24, 240]
    start_y = 92
    row_h = 28
    for idx, (name, pct, color) in enumerate(languages[:6]):
        col = idx % 2
        row = idx // 2
        x = col_x[col]
        y = start_y + row * row_h
        legend_items.append(
            f'  <circle cx="{x + 5}" cy="{y - 4}" r="5" fill="{html.escape(color)}"/>\n'
            f'  <text x="{x + 18}" y="{y}" class="lang-name">{html.escape(name)}</text>\n'
            f'  <text x="{x + 188}" y="{y}" text-anchor="end" class="lang-pct">{pct:.1f}%</text>'
        )

    return (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Linguagens mais usadas">\n'
        f'  <defs>\n'
        f'    <clipPath id="bar-clip">\n'
        f'      <rect x="{bar_x}" y="{bar_y}" width="{bar_width}" height="{bar_height}" rx="5"/>\n'
        f'    </clipPath>\n'
        f'  </defs>\n'
        f'  <style>\n'
        f'    .title {{ font: 600 16px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {THEME["text"]}; }}\n'
        f'    .lang-name {{ font: 500 13px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {THEME["text"]}; }}\n'
        f'    .lang-pct {{ font: 400 12px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {THEME["muted"]}; }}\n'
        f'    .footer {{ font: 400 11px -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: {THEME["muted"]}; }}\n'
        f'  </style>\n'
        f'  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" fill="{THEME["bg"]}" stroke="{THEME["border"]}"/>\n'
        f'  <text x="24" y="34" class="title">Linguagens mais usadas</text>\n'
        f'  <rect x="{bar_x}" y="{bar_y}" width="{bar_width}" height="{bar_height}" rx="5" fill="{THEME["track"]}"/>\n'
        f'  <g clip-path="url(#bar-clip)">\n'
        + "\n".join(bar_segments)
        + f'\n  </g>\n'
        + "\n".join(legend_items)
        + f'\n  <line x1="24" y1="{height - 34}" x2="{width - 24}" y2="{height - 34}" stroke="{THEME["border"]}" stroke-width="1"/>\n'
        f'  <text x="24" y="{height - 15}" class="footer">Repositórios ativos • Atualizado em {html.escape(updated_str)}</text>\n'
        f'</svg>\n'
    )


def main() -> int:
    username = (
        os.environ.get("GITHUB_REPOSITORY_OWNER")
        or os.environ.get("GH_USERNAME")
        or "Devjody"
    ).strip()
    token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()

    if token:
        stats = fetch_via_graphql(username, token)
    else:
        print("No GH_TOKEN/GITHUB_TOKEN found; using public REST API fallback.", file=sys.stderr)
        stats = fetch_via_rest(username)

    brt_tz = timezone(timedelta(hours=-3))
    updated_str = datetime.now(brt_tz).strftime("%d/%m/%Y")

    languages = compute_top_languages(stats["lang_bytes"], stats["lang_colors"])
    stats_svg = build_stats_svg(stats, updated_str)
    langs_svg = build_langs_svg(languages, updated_str)

    assets_dir = Path(__file__).resolve().parent.parent / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (assets_dir / "github-stats.svg").write_text(stats_svg, encoding="utf-8")
    (assets_dir / "top-langs.svg").write_text(langs_svg, encoding="utf-8")

    print(f"Generated SVGs for @{stats['username']} in {assets_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
