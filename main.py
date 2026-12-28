"""Deterministic JSON CLI for the cloud-native technical blog workflow."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import redirect_stdout
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from config import settings
from src.cloud.context import build_cloud_context, scan_existing_blog_posts
from src.cloud.history import known_entries, load_history, normalize_url, record_run
from src.cloud.post_prep import PostPrepError, prepare_post
from src.cloud.validator import validate_cloud_bundle
from src.collector.orchestrator import TrendOrchestrator
from src.editorial.brief import build_brief
from src.editorial.models import (
    CuratedTopic,
    ResearchBlocked,
    ResearchPacket,
    UserContext,
    canonical_topic_url,
)
from src.research.fetch import fetch_source
from src.research.packet import build_packet, select_proposed_evidence


def _default_history_path() -> Path:
    return Path(getattr(settings, "history_state_path", Path("state/cloud_history.json")))


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def _render_packet_markdown(result: ResearchPacket | ResearchBlocked) -> str:
    if isinstance(result, ResearchBlocked):
        lines = [
            "# NEEDS_RESEARCH",
            "",
            *[f"- {reason}" for reason in result.reasons],
        ]
        evidence = result.packet
    else:
        lines = [
            "# Research Packet",
            "",
            f"- Question: {result.question}",
            f"- Topic ID: {result.topic_id}",
        ]
        evidence = result

    lines.extend(["", "## Sources", ""])
    for source in result.sources:
        lines.append(
            f"- {source.url} ({source.role}) SHA-256: {source.sha256}; "
            f"snapshot: {source.snapshot_path}; error: {source.error or 'none'}"
        )

    if evidence is not None:
        lines.extend(["", "## Evidence Claims", ""])
        for idx, claim in enumerate(evidence.claims, 1):
            refs = "; ".join(
                f"{ref.url} [{ref.location}] SHA-256: {ref.sha256}" for ref in claim.source_refs
            )
            lines.append(f"### E{idx} ({claim.kind.value}, {claim.status})")
            lines.append("")
            lines.append(claim.text)
            if claim.metric_context is not None:
                mc = claim.metric_context
                lines.append("")
                lines.append(
                    f"- Metric: {mc.value} {mc.unit} | target={mc.target} | "
                    f"baseline={mc.baseline} | conditions={mc.conditions}"
                )
            lines.append("")
            lines.append(f"Refs: {refs}")
            lines.append("")
        if evidence.gaps:
            lines.extend(["## Gaps", "", *[f"- {gap}" for gap in evidence.gaps]])

    return "\n".join(lines).rstrip() + "\n"


def _cmd_context(args: argparse.Namespace) -> int:
    with redirect_stdout(sys.stderr):
        payload = build_cloud_context(
            vault_path=args.vault,
            blog_repo=args.blog_repo,
            history_path=args.history,
            days=args.days,
        )
    _emit(payload)
    return 0


def _cmd_collect(args: argparse.Namespace) -> int:
    with redirect_stdout(sys.stderr):
        raw_items = asyncio.run(
            TrendOrchestrator().collect_all(limit_per_source=args.limit_per_source)
        )
        history = load_history(args.history)
        dedup_urls, dedup_titles = known_entries(history)
        for post in scan_existing_blog_posts(args.blog_repo):
            title = post.get("title", "").strip().casefold()
            if title:
                dedup_titles.add(title)
            src_url = normalize_url(str(post.get("source_url") or ""))
            if src_url:
                dedup_urls.add(src_url)
            dedup_urls.update(normalize_url(u) for u in post.get("source_urls", []) if u)

    kept: list[dict[str, Any]] = []
    filtered: list[dict[str, Any]] = []
    for item in raw_items:
        item_dict = item.model_dump(mode="json")
        norm_url = normalize_url(item.url)
        norm_title = item.title.strip().casefold()
        if norm_url in dedup_urls or norm_title in dedup_titles:
            filtered.append(item_dict)
        else:
            kept.append(item_dict)

    _emit(
        {
            "success": True,
            "collected_count": len(kept),
            "filtered_count": len(filtered),
            "items": kept,
            "filtered_out": filtered,
        }
    )
    return 0


def _cmd_snapshot(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    sources_dir = out_dir / "sources"
    packets_dir = out_dir / "packets"

    urls_to_fetch: list[str] = []
    seen_urls: set[str] = set()
    for raw_url in [args.url, *(args.extra_url or [])]:
        canon = canonical_topic_url(raw_url)
        if canon not in seen_urls:
            seen_urls.add(canon)
            urls_to_fetch.append(canon)

    with redirect_stdout(sys.stderr):
        sources = [fetch_source(u, snapshot_dir=sources_dir) for u in urls_to_fetch]
        topic = CuratedTopic(
            rank=1,
            title=args.title,
            url=urls_to_fetch[0],
            source="snapshot",
            one_line_summary=args.title,
            relevance_reason=args.question,
            suggested_angle=args.question,
        )
        result = build_packet(topic, sources, artifact_dir=packets_dir)

    packet_json_path = out_dir / "packet.json"
    packet_md_path = out_dir / "packet.md"
    packet_json_path.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
    packet_md_path.write_text(_render_packet_markdown(result), encoding="utf-8")

    if isinstance(result, ResearchBlocked):
        _emit(
            {
                "success": False,
                "status": "NEEDS_RESEARCH",
                "packet_path": str(packet_json_path),
                "packet_md_path": str(packet_md_path),
                "claim_count": len(result.packet.claims) if result.packet else 0,
                "source_count": len(result.sources),
                "reasons": list(result.reasons),
            }
        )
        return 1

    brief_check = build_brief(result, UserContext())
    brief_ready = not isinstance(brief_check, ResearchBlocked)
    brief_reasons = list(brief_check.reasons) if isinstance(brief_check, ResearchBlocked) else []

    _emit(
        {
            "success": True,
            "status": "OK",
            "topic_id": result.topic_id,
            "packet_path": str(packet_json_path),
            "packet_md_path": str(packet_md_path),
            "claim_count": len(result.claims),
            "source_count": len(result.sources),
            "gaps": list(result.gaps),
            "reasons": [],
            "brief_ready": brief_ready,
            "brief_reasons": brief_reasons,
        }
    )
    return 0



def _cmd_select_evidence(args: argparse.Namespace) -> int:
    """Use the existing literal grounded selector without deleting the full packet."""
    bundle = args.bundle
    packet_path = bundle / "packet.json"
    full_path = bundle / "packet.full.json"
    if full_path.exists():
        raise ValueError("evidence already selected; create a fresh snapshot bundle for another attempt")
    if (bundle / "draft.json").exists() or (bundle / "verdicts.json").exists():
        raise ValueError("select evidence before drafting or independent review")
    raw = packet_path.read_bytes()
    packet = ResearchPacket.model_validate_json(raw)
    proposals = json.loads(args.proposals.read_text(encoding="utf-8"))
    if any(claim.status == "disputed" for claim in packet.claims):
        raise ValueError("cannot select away disputed source claims")
    try:
        selected = select_proposed_evidence(packet, proposals)
    except StopIteration as error:
        raise ValueError("proposed evidence source not found") from error
    brief = build_brief(selected, UserContext())
    if isinstance(brief, ResearchBlocked):
        _emit({"success": False, "status": "NEEDS_RESEARCH", "reasons": list(brief.reasons)})
        return 1
    # The full exact snapshot packet remains available for independent audit.
    with full_path.open("xb") as handle:
        handle.write(raw)
    packet_path.write_text(selected.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (bundle / "packet.md").write_text(_render_packet_markdown(selected), encoding="utf-8")
    _emit({"success": True, "status": "OK", "brief_ready": True,
           "claim_count": len(selected.claims), "full_claim_count": len(packet.claims),
           "full_packet_path": str(full_path), "packet_path": str(packet_path)})
    return 0

def _cmd_validate(args: argparse.Namespace) -> int:
    vault_path = args.vault if args.vault is not None else settings.obsidian_vault_path
    with redirect_stdout(sys.stderr):
        report = validate_cloud_bundle(args.bundle, vault_path=vault_path)
    _emit(report)
    return 0 if report.get("passed") else 1


def _cmd_prepare_post(args: argparse.Namespace) -> int:
    vault_path = args.vault if args.vault is not None else settings.obsidian_vault_path
    with redirect_stdout(sys.stderr):
        result = prepare_post(
            args.bundle,
            args.blog_repo,
            args.slug,
            vault_path=vault_path,
            post_format=args.format,
        )
    _emit(result)
    return 0


def _cmd_history_record(args: argparse.Namespace) -> int:
    try:
        datetime.strptime(args.date, "%Y-%m-%d")
    except ValueError as error:
        raise ValueError(f"invalid --date '{args.date}': expected YYYY-MM-DD") from error

    candidates: Any = None
    if args.candidates_json is not None:
        candidates = json.loads(Path(args.candidates_json).read_text(encoding="utf-8"))

    entry: dict[str, Any] = {
        "date": args.date,
        "title": args.title,
        "url": args.url,
        "slug": args.slug,
        "status": args.status,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    if args.pr_url:
        entry["pr_url"] = args.pr_url
    if args.pr_number is not None:
        entry["pr_number"] = args.pr_number
    if candidates is not None:
        entry["candidates"] = candidates

    updated = record_run(args.history, entry)
    _emit(
        {
            "success": True,
            "history_path": str(args.history),
            "run_count": len(updated["runs"]),
            "entry": entry,
        }
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Cloud-native deterministic blog CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_context = subparsers.add_parser("context", help="Scan Vault, blog posts, and history")
    p_context.add_argument("--vault", type=Path, default=None)
    p_context.add_argument("--blog-repo", type=Path, default=None)
    p_context.add_argument("--history", type=Path, default=None)
    p_context.add_argument("--days", type=int, default=30)

    p_collect = subparsers.add_parser("collect", help="Collect and deduplicate tech trends")
    p_collect.add_argument("--limit-per-source", type=int, default=10)
    p_collect.add_argument("--history", type=Path, default=None)
    p_collect.add_argument("--blog-repo", type=Path, default=None)

    p_snapshot = subparsers.add_parser("snapshot", help="Fetch sources and build ResearchPacket")
    p_snapshot.add_argument("--url", required=True)
    p_snapshot.add_argument("--title", required=True)
    p_snapshot.add_argument("--question", required=True)
    p_snapshot.add_argument("--out", type=Path, required=True)
    p_snapshot.add_argument("--extra-url", action="append", default=[])

    p_select = subparsers.add_parser("select-evidence", help="Select exact located claims while retaining full packet")
    p_select.add_argument("--bundle", type=Path, required=True)
    p_select.add_argument("--proposals", type=Path, required=True)

    p_validate = subparsers.add_parser("validate", help="Validate draft bundle against policy")
    p_validate.add_argument("--bundle", type=Path, required=True)
    p_validate.add_argument("--vault", type=Path, default=None)

    p_prepare = subparsers.add_parser("prepare-post", help="Write validated Jekyll or Astro post")
    p_prepare.add_argument("--bundle", type=Path, required=True)
    p_prepare.add_argument("--blog-repo", type=Path, required=True)
    p_prepare.add_argument("--slug", required=True)
    p_prepare.add_argument("--vault", type=Path, default=None)
    p_prepare.add_argument("--format", choices=("auto", "astro", "jekyll"), default="auto")

    p_hist = subparsers.add_parser("history-record", help="Record a cloud run in history JSON")
    p_hist.add_argument("--history", type=Path, default=None)
    p_hist.add_argument("--date", required=True)
    p_hist.add_argument("--title", required=True)
    p_hist.add_argument("--url", required=True)
    p_hist.add_argument("--slug", required=True)
    p_hist.add_argument("--pr-url", default=None)
    p_hist.add_argument("--pr-number", type=int, default=None)
    p_hist.add_argument(
        "--status",
        choices=("draft_pr", "skipped", "rejected"),
        default="draft_pr",
    )
    p_hist.add_argument("--candidates-json", type=Path, default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    # Resolve settings-based defaults at invocation time (supports runtime monkeypatching).
    if args.command == "context":
        if args.vault is None:
            args.vault = settings.obsidian_vault_path
        if args.blog_repo is None:
            args.blog_repo = settings.blog_repo_path
        if args.history is None:
            args.history = _default_history_path()
    elif args.command == "collect":
        if args.history is None:
            args.history = _default_history_path()
        if args.blog_repo is None:
            args.blog_repo = settings.blog_repo_path
    elif args.command == "history-record":
        if args.history is None:
            args.history = _default_history_path()

    try:
        if args.command == "context":
            return _cmd_context(args)
        if args.command == "collect":
            return _cmd_collect(args)
        if args.command == "snapshot":
            return _cmd_snapshot(args)
        if args.command == "select-evidence":
            return _cmd_select_evidence(args)
        if args.command == "validate":
            return _cmd_validate(args)
        if args.command == "prepare-post":
            return _cmd_prepare_post(args)
        if args.command == "history-record":
            return _cmd_history_record(args)
        raise ValueError(f"unknown command: {args.command}")
    except PostPrepError as error:
        payload: dict[str, Any] = {"success": False, "error": str(error)}
        if error.validation is not None:
            payload["validation"] = error.validation
        _emit(payload)
        return 1
    except (ValueError, OSError, KeyError, TypeError, json.JSONDecodeError) as error:
        _emit({"success": False, "error": str(error)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
