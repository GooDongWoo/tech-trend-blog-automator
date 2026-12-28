"""Fail-closed bundle validator and private Vault leakage detector."""
from __future__ import annotations

from datetime import date, datetime
import json
from pathlib import Path
import re
from typing import Any

from pydantic import ValidationError

from src.editorial.brief import build_brief, load_policy
from src.editorial.grounding import GroundingReview, Judgment, claim_bindings, digest, evidence_digest
from src.editorial.models import DraftText, ResearchBlocked, ResearchPacket, UserContext
from src.editorial.validate import parse_frontmatter, validate_draft

_OBSIDIAN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("obsidian_vault_name", re.compile(r"ObsidianVault", re.IGNORECASE)),
    ("obsidian_daily_path", re.compile(r"10_Daily[/\\]")),
    ("obsidian_projects_path", re.compile(r"20_Projects[/\\]")),
    ("obsidian_wiki_path", re.compile(r"40_Resources[/\\]42_기술_학습_위키(?:[/\\]|$|\b)")),
    ("diary_filename", re.compile(r"(?<![A-Za-z0-9_-])\d{4}-\d{2}-\d{2}\.md(?![A-Za-z0-9_-])")),
    ("obsidian_wikilink", re.compile(r"\[\[[^\]\r\n]+\]\]")),
)


def check_private_vault_leakage(text: str, vault_path: Path | None = None) -> list[dict[str, str]]:
    """Detect absolute Vault paths, private Vault folders, diary filenames, and wikilinks."""
    if not text:
        return []

    findings: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def record(kind: str, matched: str, detail: str) -> None:
        key = (kind, matched)
        if key in seen:
            return
        seen.add(key)
        findings.append(
            {
                "code": "private_vault_leakage",
                "kind": kind,
                "match": matched,
                "detail": detail,
            }
        )

    if vault_path is not None:
        candidates = {
            str(vault_path),
            str(vault_path.resolve()),
            vault_path.as_posix(),
            vault_path.resolve().as_posix(),
        }
        lowered = text.casefold()
        for raw_candidate in sorted(candidates):
            cleaned = raw_candidate.strip()
            if len(cleaned) >= 4 and cleaned.casefold() in lowered:
                record("vault_absolute_path", cleaned, "Public draft contains configured Obsidian vault path")

    for kind, pattern in _OBSIDIAN_PATTERNS:
        for match in pattern.finditer(text):
            record(kind, match.group(0), f"Public draft contains private Obsidian marker ({kind})")

    # A second, conservative exact-content guard for the supplied read-only snapshot.
    # Do not store/expose the matching private text or filenames in findings.
    if vault_path is not None and vault_path.is_dir():
        normalized_text = " ".join(text.casefold().split())
        for path in vault_path.rglob("*.md"):
            if path.is_symlink() or any(part.startswith(".") for part in path.relative_to(vault_path).parts):
                continue
            try:
                if path.stat().st_size > 1_000_000:
                    continue
                private = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if path.name.casefold() in normalized_text and len(path.name) >= 8:
                record("private_filename", "[redacted]", "Public draft matches a private note filename")
            for line in private.splitlines():
                phrase = " ".join(line.casefold().split())
                if len(phrase) >= 40 and not phrase.startswith(("https://", "http://", "!", "```")) and phrase in normalized_text:
                    record("private_text", "[redacted]", "Public draft contains a verbatim private note passage")
                    break

    return findings


def _serialize_frontmatter(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if data is None:
        return None
    serialized: dict[str, Any] = {}
    for key, value in data.items():
        if isinstance(value, (datetime, date)):
            serialized[key] = value.isoformat()
        elif isinstance(value, list):
            serialized[key] = [
                item.isoformat() if isinstance(item, (datetime, date)) else item for item in value
            ]
        else:
            serialized[key] = value
    return serialized


def _load_grounding(verdicts_path: Path, draft: DraftText, packet: ResearchPacket) -> GroundingReview | None:
    """Parse optional `verdicts.json` into a content-bound `GroundingReview`."""
    if not verdicts_path.exists():
        if draft.grounding_review is not None:
            return GroundingReview.model_validate(draft.grounding_review)
        return None

    raw = json.loads(verdicts_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and {"content_sha256", "evidence_sha256", "claim_sha256", "judgments"} <= set(raw):
        return GroundingReview.model_validate(raw)

    judgments: list[Judgment] = []
    if isinstance(raw, dict) and "judgments" in raw and isinstance(raw["judgments"], list):
        items = raw["judgments"]
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("verdict entry must be an object")
            cid = item.get("id") or item.get("claim_id")
            judgments.append(Judgment(id=str(cid), verdict=item["verdict"]))
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("verdict entry must be an object")
            cid = item.get("id") or item.get("claim_id")
            if not cid or "verdict" not in item:
                raise ValueError("verdict entry requires id/claim_id and verdict")
            judgments.append(Judgment(id=str(cid), verdict=item["verdict"]))
    elif isinstance(raw, dict):
        for cid, verdict in raw.items():
            if isinstance(verdict, dict) and "verdict" in verdict:
                judgments.append(Judgment(id=str(cid), verdict=verdict["verdict"]))
            else:
                judgments.append(Judgment(id=str(cid), verdict=verdict))
    else:
        raise ValueError("unsupported verdicts.json format")

    return GroundingReview(
        content_sha256=digest(draft.content),
        evidence_sha256=evidence_digest(packet),
        claim_sha256=claim_bindings(draft),
        judgments=tuple(judgments),
    )


def _check_draft_md(draft_md_path: Path, draft: DraftText) -> tuple[list[dict[str, Any]], str]:
    """Verify optional `draft.md` parses Jekyll frontmatter and matches `draft.json`."""
    issues: list[dict[str, Any]] = []
    raw_text = draft_md_path.read_text(encoding="utf-8")
    normalized = re.sub(r"\r\n?", "\n", raw_text).strip()

    if not normalized.startswith("---\n"):
        issues.append(
            {
                "code": "draft_md_invalid_frontmatter",
                "section_id": "frontmatter",
                "sentence": "",
                "detail": "draft.md missing opening Jekyll frontmatter delimiter",
                "check": "static",
            }
        )
        return issues, raw_text

    closing = normalized.find("\n---", 4)
    if closing == -1:
        issues.append(
            {
                "code": "draft_md_invalid_frontmatter",
                "section_id": "frontmatter",
                "sentence": "",
                "detail": "draft.md missing closing Jekyll frontmatter delimiter",
                "check": "static",
            }
        )
        return issues, raw_text

    fm_block = normalized[: closing + 4]
    try:
        parse_frontmatter(fm_block)
    except ValueError as error:
        issues.append(
            {
                "code": "draft_md_invalid_frontmatter",
                "section_id": "frontmatter",
                "sentence": "",
                "detail": str(error),
                "check": "static",
            }
        )

    expected = re.sub(r"\r\n?", "\n", draft.content).strip()
    if normalized != expected:
        issues.append(
            {
                "code": "draft_md_mismatch",
                "section_id": None,
                "sentence": "",
                "detail": "draft.md does not match rendered draft.json frontmatter and section bodies",
                "check": "static",
            }
        )
    return issues, raw_text


def validate_cloud_bundle(bundle_dir: Path, *, vault_path: Path | None = None) -> dict[str, Any]:
    """Validate a local draft bundle (`packet.json`, `draft.json`, optional `draft.md`/`verdicts.json`)."""
    bundle = Path(bundle_dir)
    try:
        policy_version, _ = load_policy()
    except (OSError, ValueError):
        policy_version = "unknown"

    packet_path = bundle / "packet.json"
    if not packet_path.is_file():
        return {
            "passed": False,
            "status": "NEEDS_RESEARCH",
            "issues": [
                {
                    "code": "packet_missing",
                    "section_id": None,
                    "sentence": "",
                    "detail": f"Missing packet.json in {bundle}",
                    "check": "grounding",
                }
            ],
            "privacy_issues": [],
            "policy_version": policy_version,
            "frontmatter": None,
        }

    try:
        packet_raw = json.loads(packet_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return {
            "passed": False,
            "status": "NEEDS_RESEARCH",
            "issues": [
                {
                    "code": "packet_invalid",
                    "section_id": None,
                    "sentence": "",
                    "detail": str(error),
                    "check": "grounding",
                }
            ],
            "privacy_issues": [],
            "policy_version": policy_version,
            "frontmatter": None,
        }

    if isinstance(packet_raw, dict) and packet_raw.get("status") == "NEEDS_RESEARCH":
        reasons = list(packet_raw.get("reasons") or ["research_blocked"])
        return {
            "passed": False,
            "status": "NEEDS_RESEARCH",
            "reasons": reasons,
            "issues": [
                {
                    "code": "research_blocked",
                    "section_id": None,
                    "sentence": "",
                    "detail": reason,
                    "check": "grounding",
                }
                for reason in reasons
            ],
            "privacy_issues": [],
            "policy_version": policy_version,
            "frontmatter": None,
        }

    try:
        packet = ResearchPacket.model_validate(packet_raw)
    except ValidationError as error:
        return {
            "passed": False,
            "status": "NEEDS_RESEARCH",
            "issues": [
                {
                    "code": "packet_invalid",
                    "section_id": None,
                    "sentence": "",
                    "detail": str(error),
                    "check": "grounding",
                }
            ],
            "privacy_issues": [],
            "policy_version": policy_version,
            "frontmatter": None,
        }

    brief = build_brief(packet, UserContext())
    if isinstance(brief, ResearchBlocked):
        reasons = list(brief.reasons)
        return {
            "passed": False,
            "status": "NEEDS_RESEARCH",
            "reasons": reasons,
            "issues": [
                {
                    "code": "research_not_ready",
                    "section_id": None,
                    "sentence": "",
                    "detail": reason,
                    "check": "grounding",
                }
                for reason in reasons
            ],
            "privacy_issues": [],
            "policy_version": policy_version,
            "frontmatter": None,
        }

    draft_path = bundle / "draft.json"
    if not draft_path.is_file():
        return {
            "passed": False,
            "status": "NEEDS_REVISION",
            "issues": [
                {
                    "code": "draft_missing",
                    "section_id": None,
                    "sentence": "",
                    "detail": f"Missing draft.json in {bundle}",
                    "check": "static",
                }
            ],
            "privacy_issues": [],
            "policy_version": policy_version,
            "frontmatter": None,
        }

    try:
        draft = DraftText.model_validate_json(draft_path.read_text(encoding="utf-8"))
    except (OSError, ValidationError, ValueError) as error:
        return {
            "passed": False,
            "status": "NEEDS_REVISION",
            "issues": [
                {
                    "code": "draft_invalid",
                    "section_id": None,
                    "sentence": "",
                    "detail": str(error),
                    "check": "static",
                }
            ],
            "privacy_issues": [],
            "policy_version": policy_version,
            "frontmatter": None,
        }

    issues: list[dict[str, Any]] = []
    grounding: GroundingReview | None = None
    verdicts_path = bundle / "verdicts.json"
    try:
        grounding = _load_grounding(verdicts_path, draft, packet)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
        issues.append(
            {
                "code": "invalid_verdicts_file",
                "section_id": None,
                "sentence": "",
                "detail": str(error),
                "check": "grounding",
            }
        )

    report = validate_draft(draft, packet, brief, grounding=grounding)
    issues.extend(item.model_dump(mode="json") for item in report.issues)

    frontmatter_data: dict[str, Any] | None = None
    try:
        frontmatter_data = parse_frontmatter(draft.frontmatter)
    except ValueError:
        frontmatter_data = None
        if not any(item.get("code") == "invalid_frontmatter" for item in issues):
            issues.append(
                {
                    "code": "invalid_frontmatter",
                    "section_id": "frontmatter",
                    "sentence": "",
                    "detail": "frontmatter failed Jekyll validation",
                    "check": "static",
                }
            )

    privacy_surfaces = [draft.frontmatter, draft.content]
    draft_md_path = bundle / "draft.md"
    if draft_md_path.is_file():
        md_issues, md_raw = _check_draft_md(draft_md_path, draft)
        issues.extend(md_issues)
        privacy_surfaces.append(md_raw)

    privacy_issues = check_private_vault_leakage("\n\n".join(privacy_surfaces), vault_path=vault_path)
    passed = not issues and not privacy_issues
    return {
        "passed": passed,
        "status": "PASS" if passed else "NEEDS_REVISION",
        "issues": issues,
        "privacy_issues": privacy_issues,
        "policy_version": policy_version,
        "frontmatter": _serialize_frontmatter(frontmatter_data),
    }
