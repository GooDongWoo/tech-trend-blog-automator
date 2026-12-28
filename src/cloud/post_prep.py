"""Prepare validated Jekyll or Astro markdown files atomically with LF endings."""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import os
from pathlib import Path
import re
import tempfile
from typing import Any

import yaml

from src.cloud.validator import check_private_vault_leakage, validate_cloud_bundle
from src.editorial.models import DraftText

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class PostPrepError(ValueError):
    """Raised when Jekyll post preparation is blocked by validation or path checks."""

    def __init__(self, message: str, *, validation: dict[str, Any] | None = None):
        super().__init__(message)
        self.validation = validation


def validate_slug(slug: str) -> str:
    """Strictly validate an ASCII kebab-case Jekyll post slug (3..80 chars)."""
    if not isinstance(slug, str) or not (3 <= len(slug) <= 80) or not _SLUG_RE.fullmatch(slug):
        raise PostPrepError(
            "invalid slug: must match ^[a-z0-9]+(?:-[a-z0-9]+)*$ with length 3..80"
        )
    return slug


def _extract_iso_date(frontmatter: dict[str, Any]) -> str:
    raw = frontmatter.get("date")
    if isinstance(raw, datetime):
        return raw.strftime("%Y-%m-%d")
    if isinstance(raw, date):
        return raw.strftime("%Y-%m-%d")
    if isinstance(raw, str):
        parsed = datetime.fromisoformat(raw)
        return parsed.strftime("%Y-%m-%d")
    raise PostPrepError("validated frontmatter missing parseable date")


def _atomic_write_lf(target_path: Path, text: str) -> bytes:
    canonical = re.sub(r"\r\n?", "\n", text).rstrip("\n") + "\n"
    raw_bytes = canonical.encode("utf-8")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target_path.parent,
            prefix=f".{target_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(raw_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return raw_bytes


def prepare_jekyll_post(
    bundle_dir: Path,
    blog_repo: Path,
    slug: str,
    *,
    vault_path: Path | None = None,
) -> dict[str, Any]:
    """Re-validate bundle, verify slug/path safety, and write `<blog_repo>/_posts/YYYY-MM-DD-<slug>.md`."""
    validate_slug(slug)

    bundle = Path(bundle_dir)
    report = validate_cloud_bundle(bundle, vault_path=vault_path)
    if not report.get("passed"):
        raise PostPrepError(
            f"bundle failed validation ({report.get('status')})",
            validation=report,
        )

    frontmatter = report.get("frontmatter")
    if not isinstance(frontmatter, dict):
        raise PostPrepError("validated bundle missing parsed frontmatter", validation=report)

    date_str = _extract_iso_date(frontmatter)
    blog_root = Path(blog_repo).resolve()
    posts_dir = (blog_root / "_posts").resolve()
    target_path = (posts_dir / f"{date_str}-{slug}.md").resolve()

    if not target_path.is_relative_to(blog_root) or not target_path.is_relative_to(posts_dir):
        raise PostPrepError("target post path escapes blog repository")

    draft = DraftText.model_validate_json((bundle / "draft.json").read_text(encoding="utf-8"))
    raw_bytes = _atomic_write_lf(target_path, draft.content)
    digest_hex = hashlib.sha256(raw_bytes).hexdigest()

    return {
        "success": True,
        "post_path": str(target_path),
        "relative_path": target_path.relative_to(blog_root).as_posix(),
        "sha256": digest_hex,
        "title": str(frontmatter["title"]),
        "date": date_str,
    }


def prepare_astro_post(
    bundle_dir: Path,
    blog_repo: Path,
    slug: str,
    *,
    vault_path: Path | None = None,
) -> dict[str, Any]:
    """Convert only validated metadata, preserve body, and stage a hidden Astro draft."""
    validate_slug(slug)
    bundle = Path(bundle_dir)
    report = validate_cloud_bundle(bundle, vault_path=vault_path)
    if not report.get("passed") or report.get("status") != "PASS" or report.get("privacy_issues"):
        raise PostPrepError(f"bundle failed validation ({report.get('status')})", validation=report)

    meta = report.get("frontmatter")
    if not isinstance(meta, dict):
        raise PostPrepError("validated bundle missing parsed frontmatter")
    date_str = _extract_iso_date(meta)
    root = Path(blog_repo).resolve()
    base = root / "src" / "content" / "blog"
    if not base.is_dir() or not base.resolve().is_relative_to(root):
        raise PostPrepError("Astro blog directory missing or unsafe")
    target = base / f"{date_str}-{slug}" / "index.md"
    if not target.resolve().is_relative_to(base.resolve()) or target.parent.is_symlink() or target.is_symlink():
        raise PostPrepError("target post path escapes Astro blog directory")
    if vault_path is not None and target.resolve().is_relative_to(Path(vault_path).resolve()):
        raise PostPrepError("refusing to write inside Vault")
    if target.exists():
        raise PostPrepError("Astro draft already exists; use a fresh staging checkout for revisions")

    draft = DraftText.model_validate_json((bundle / "draft.json").read_text(encoding="utf-8"))
    # Summary is a neutral deterministic label, not a new unreviewed claim.
    astro_meta = {
        "title": str(meta["title"]),
        "summary": str(meta["title"]) + " — 기술 분석",
        "date": date_str,
        "tags": list(meta.get("tags", [])),
        "draft": True,
    }
    header = yaml.safe_dump(astro_meta, allow_unicode=True, sort_keys=False).rstrip()
    # Preserve the exact validated Markdown body, not a second LLM rendition.
    body = draft.content[len(draft.frontmatter):]
    if not draft.content.startswith(draft.frontmatter):
        raise PostPrepError("draft rendering does not start with validated frontmatter")
    output = "---\n" + header + "\n---" + body
    if check_private_vault_leakage(output, vault_path):
        raise PostPrepError("transformed Astro post failed privacy check")
    raw = _atomic_write_lf(target, output)
    return {
        "success": True, "post_path": str(target),
        "relative_path": target.relative_to(root).as_posix(),
        "sha256": hashlib.sha256(raw).hexdigest(), "title": str(meta["title"]),
        "date": date_str, "format": "astro", "draft": True,
    }


def prepare_post(bundle_dir: Path, blog_repo: Path, slug: str, *,
                 vault_path: Path | None = None, post_format: str = "auto") -> dict[str, Any]:
    """Select the renderer; existing Jekyll-only workflows remain compatible."""
    root = Path(blog_repo)
    if post_format == "auto":
        astro = (root / "src" / "content" / "blog").is_dir()
        jekyll = (root / "_posts").is_dir()
        if astro and jekyll:
            raise PostPrepError("ambiguous blog layout: explicitly select --format")
        post_format = "astro" if astro else "jekyll"
    if post_format == "astro":
        return prepare_astro_post(bundle_dir, root, slug, vault_path=vault_path)
    if post_format == "jekyll":
        return prepare_jekyll_post(bundle_dir, root, slug, vault_path=vault_path)
    raise PostPrepError("unknown blog format")
