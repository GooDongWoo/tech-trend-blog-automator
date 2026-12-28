"""Build bounded local context (Vault summary, existing Jekyll posts, run history)."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import re
from typing import Any

import yaml

from src.cloud.history import known_entries, load_history, normalize_url
from src.profiler.daily_scanner import DailyScanner

_POST_FILENAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(.+)\.md$")


def _extract_frontmatter_dict(text: str) -> dict[str, Any]:
    normalized = re.sub(r"\r\n?", "\n", text)
    if not normalized.startswith("---\n"):
        return {}
    end = normalized.find("\n---", 4)
    if end == -1:
        return {}
    try:
        data = yaml.safe_load(normalized[4:end])
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _format_date(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value).strip() if value is not None else ""


def scan_existing_blog_posts(blog_repo: Path) -> list[dict[str, Any]]:
    """Read published/draft metadata from both Jekyll and Astro content layouts."""
    posts_dir = Path(blog_repo) / "_posts"
    astro_dir = Path(blog_repo) / "src" / "content" / "blog"
    paths = list(posts_dir.glob("*.md")) + list(astro_dir.glob("*/index.md"))

    posts: list[dict[str, Any]] = []
    for path in sorted(paths, key=lambda p: p.as_posix(), reverse=True):
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        meta = _extract_frontmatter_dict(content)
        name = path.parent.name + ".md" if path.parent.parent == astro_dir else path.name
        match = _POST_FILENAME_RE.match(name)
        filename_date = match.group(1) if match else ""
        slug = match.group(2) if match else Path(name).stem

        entry: dict[str, Any] = {
            "title": str(meta.get("title") or "").strip(),
            "date": _format_date(meta.get("date")) or filename_date,
            "slug": slug,
            "filename": path.relative_to(blog_repo).as_posix() if path.parent.parent == astro_dir else path.name,
        }
        source_url = meta.get("source_url") or meta.get("original_url")
        if isinstance(source_url, str) and source_url.strip():
            entry["source_url"] = source_url.strip()
        # Existing Astro posts may not carry source_url; evidence links are
        # public source references and must also participate in deduplication.
        urls = re.findall(r"\[E\d+\]\(<?(https?://[^\s)>]+)>?\)", content)
        entry["source_urls"] = sorted(set(urls))
        posts.append(entry)
    return posts


def build_cloud_context(
    *,
    vault_path: Path,
    blog_repo: Path,
    history_path: Path,
    days: int = 30,
) -> dict[str, Any]:
    """Assemble JSON-ready context from Vault (read-only), Jekyll `_posts/`, and history."""
    vault = Path(vault_path)
    repo = Path(blog_repo)
    hist_path = Path(history_path)
    diagnostics: list[str] = []

    if not vault.exists():
        diagnostics.append("vault_path_missing")
    vault_summary = DailyScanner(vault).scan_summary(days=days)

    if not (repo / "_posts").is_dir() and not (repo / "src/content/blog").is_dir():
        diagnostics.append("blog_posts_dir_missing")
    existing_posts = scan_existing_blog_posts(repo)

    if not hist_path.exists():
        diagnostics.append("history_file_missing")
    history = load_history(hist_path)

    dedup_urls, dedup_titles = known_entries(history)
    for post in existing_posts:
        title = post.get("title", "").strip().casefold()
        if title:
            dedup_titles.add(title)
        source_url = normalize_url(str(post.get("source_url") or ""))
        if source_url:
            dedup_urls.add(source_url)
        dedup_urls.update(normalize_url(u) for u in post.get("source_urls", []) if u)

    return {
        "vault": vault_summary,
        "existing_posts": existing_posts,
        "history": history,
        "dedup_urls": sorted(dedup_urls),
        "dedup_titles": sorted(dedup_titles),
        "diagnostics": diagnostics,
    }
