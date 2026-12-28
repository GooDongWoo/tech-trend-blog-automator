"""Offline test suite for the deterministic cloud-native blog CLI toolkit."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

import main as cli_main
from src.cloud.history import known_entries, load_history, record_run
from src.cloud.post_prep import PostPrepError, prepare_jekyll_post
from src.cloud.validator import check_private_vault_leakage, validate_cloud_bundle
from src.collector.base import TrendItem
from src.editorial.models import (
    EvidenceClaim,
    MetricContext,
    ResearchPacket,
    SourceRecord,
    SourceRef,
)
from src.profiler.daily_scanner import DailyScanner


def _make_valid_packet(*, with_metric: bool = False) -> ResearchPacket:
    url = "https://example.invalid/pageindex"
    if with_metric:
        sections = [
            ("API mechanism", "Persist the request before acknowledgement."),
            ("Baseline alternatives", "Baseline: in-memory queue."),
            ("Deployment constraints", "Requires durable storage; unsuitable when writes are unavailable."),
            ("Experimental Setup", "Conditions: 8 workers on NVMe."),
            ("Results", "The latency improved by 25% in durable mode."),
        ]
    else:
        sections = [
            ("API mechanism", "Persist the request before acknowledgement."),
            ("Baseline alternatives", "Compare with the in-memory queue."),
            ("Deployment constraints", "Requires durable storage; unsuitable when writes are unavailable."),
        ]
    text = "\f".join(f"# {heading}\n{body}" for heading, body in sections)
    locations = tuple(f"section:{i}" for i in range(len(sections)))
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    source = SourceRecord(
        url=url,
        title="PageIndex tool library",
        kind="markdown",
        sha256=sha,
        text=text,
        locations=locations,
        fetched_at="2026-10-07T00:00:00Z",
        role="primary",
    )
    claims: list[EvidenceClaim] = []
    for idx, (heading, body) in enumerate(sections):
        metric = None
        if with_metric and heading == "Results":
            metric = MetricContext(
                value=25.0,
                unit="%",
                target="latency",
                baseline="in-memory queue",
                conditions="8 workers on NVMe",
            )
        claims.append(
            EvidenceClaim(
                text=body,
                kind="source_claim",
                metric_context=metric,
                source_refs=(SourceRef(url=url, sha256=sha, location=locations[idx]),),
            )
        )
    return ResearchPacket(
        topic_id="pageindex-fixture",
        question="When should the persistent queue be adopted?",
        sources=(source,),
        claims=tuple(claims),
    )


def _make_valid_draft_dict(*, with_metric_missing_conditions: bool = False) -> dict[str, Any]:
    url = "https://example.invalid/pageindex"

    def fact(sentence: str, eid: str, role: str) -> dict[str, Any]:
        return {
            "sentence": sentence,
            "kind": "source_claim",
            "evidence_ids": [eid],
            "role": role,
        }

    mechanism = f'원문은 “Persist the request before acknowledgement.”라고 설명한다. [E1]({url})'
    if with_metric_missing_conditions:
        alternative = f'원문은 “Baseline: in-memory queue.”라고 설명한다. [E2]({url})'
    else:
        alternative = f'원문은 “Compare with the in-memory queue.”라고 설명한다. [E2]({url})'
    constraint = (
        f'원문은 “Requires durable storage; unsuitable when writes are unavailable.”라고 설명한다. [E3]({url})'
    )
    decision = (
        "추론: durable storage 조건이라면 in-memory queue 대안과 비교해 채택을 고려한다. "
        "writes are unavailable 조건에서는 선택을 바꾼다."
    )
    sections: list[dict[str, Any]] = [
        {
            "id": "flow",
            "text": "어떤 조건에서 선택할까?\n\n" + mechanism,
            "claims": [fact(mechanism, "E1", "mechanism")],
        },
        {
            "id": "compare",
            "text": alternative,
            "claims": [fact(alternative, "E2", "alternative")],
        },
        {
            "id": "conditions",
            "text": constraint,
            "claims": [fact(constraint, "E3", "constraint")],
        },
        {
            "id": "decision",
            "text": decision,
            "claims": [
                {
                    "sentence": decision,
                    "kind": "inference",
                    "evidence_ids": ["E2", "E3"],
                    "role": "decision",
                }
            ],
        },
    ]
    if with_metric_missing_conditions:
        # Cites metric claim E5 without mentioning baseline or conditions in section text.
        metric_sentence = f'원문은 “The latency improved by 25% in durable mode.”라고 보고한다. [E5]({url})'
        sections.append(
            {
                "id": "results",
                "text": metric_sentence,
                "claims": [fact(metric_sentence, "E5", "context")],
            }
        )
    return {
        "frontmatter": (
            '---\nlayout: post\ntitle: "PageIndex 채택 조건"\n'
            'date: "2026-10-07 09:00:00 +0900"\ncategories: [Tech]\ntags: [queue]\n---'
        ),
        "sections": sections,
    }


def _write_bundle(
    bundle_dir: Path,
    packet: ResearchPacket,
    draft_dict: dict[str, Any],
    *,
    write_md: bool = False,
    verdicts: Any = None,
) -> Path:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "packet.json").write_text(packet.model_dump_json(indent=2), encoding="utf-8")
    (bundle_dir / "draft.json").write_text(json.dumps(draft_dict, ensure_ascii=False, indent=2), encoding="utf-8")
    if write_md:
        parts = [draft_dict["frontmatter"], *(s["text"] for s in draft_dict["sections"])]
        (bundle_dir / "draft.md").write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    if verdicts is not None:
        (bundle_dir / "verdicts.json").write_text(json.dumps(verdicts, ensure_ascii=False), encoding="utf-8")
    return bundle_dir


def _run_cli(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, dict[str, Any]]:
    code = cli_main.main(argv)
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    return code, data


# ---------------------------------------------------------------------------
# 1. DailyScanner (30-day default, interest notes, bounded excerpts, read-only)
# ---------------------------------------------------------------------------


def test_daily_scanner_30_days_interest_notes_and_read_only(tmp_path: Path):
    vault = tmp_path / "ObsidianVault"
    daily_dir = vault / "10_Daily" / "2026"
    projects_dir = vault / "20_Projects"
    resources_dir = vault / "40_Resources" / "42_기술_학습_위키"
    inbox_dir = vault / "00_Inbox"
    for d in (daily_dir, projects_dir, resources_dir, inbox_dir):
        d.mkdir(parents=True)

    # Create 35 daily notes to confirm default days=30 cap and descending sort.
    for day in range(1, 36):
        month = 11 if day <= 30 else 12
        dom = day if day <= 30 else day - 30
        note = daily_dir / f"2026-{month:02d}-{dom:02d}.md"
        note.write_text(f"# Daily {day}\n" + ("A" * 900), encoding="utf-8")

    # Active & inactive projects
    (projects_dir / "agent-router.md").write_text(
        "---\nstatus: in-progress\n---\n# Agent Router\n" + ("P" * 900),
        encoding="utf-8",
    )
    (projects_dir / "archived.md").write_text(
        "---\nstatus: done\n---\n# Old Project\n",
        encoding="utf-8",
    )

    # Interest notes & non-interest notes
    (resources_dir / "LLM_최적화_로드맵.md").write_text(
        "---\ntags: [LLM, optimization]\n---\n# KV Cache Optimization\n" + ("K" * 1200),
        encoding="utf-8",
    )
    (inbox_dir / "agent-ideas.md").write_text(
        "# 에이전트 관심 목록\nTool use notes.",
        encoding="utf-8",
    )
    (inbox_dir / "grocery-list.md").write_text(
        "# Shopping\nBuy milk and apples.",
        encoding="utf-8",
    )

    before_snapshot = {
        p.relative_to(vault).as_posix(): p.read_bytes()
        for p in sorted(vault.rglob("*"))
        if p.is_file()
    }

    scanner = DailyScanner(vault)
    recent = scanner.get_recent_daily_notes()
    assert len(recent) == 30
    assert recent[0]["date"] == "2026-12-05"
    assert recent[-1]["date"] == "2026-11-06"

    summary = scanner.scan_summary()
    assert len(summary["daily_notes"]) == 30
    assert all(len(n["excerpt"]) <= 600 for n in summary["daily_notes"])
    assert len(summary["active_projects"]) == 1
    assert summary["active_projects"][0]["name"] == "agent-router"
    assert len(summary["active_projects"][0]["excerpt"]) <= 600

    interest_paths = {n["relative_path"] for n in summary["interest_notes"]}
    assert "40_Resources/42_기술_학습_위키/LLM_최적화_로드맵.md" in interest_paths
    assert "00_Inbox/agent-ideas.md" in interest_paths
    assert "00_Inbox/grocery-list.md" not in interest_paths
    for note in summary["interest_notes"]:
        assert "path" not in note
        assert len(note["snippet"]) <= 800
        assert not Path(note["relative_path"]).is_absolute()

    assert "2026-12-05.md" in summary["vault_private_markers"]
    assert "10_Daily/2026/2026-12-05.md" in summary["vault_private_markers"]
    assert "20_Projects/agent-router.md" in summary["vault_private_markers"]

    # Strictly read-only: vault files and bytes are completely untouched.
    after_snapshot = {
        p.relative_to(vault).as_posix(): p.read_bytes()
        for p in sorted(vault.rglob("*"))
        if p.is_file()
    }
    assert after_snapshot == before_snapshot


# ---------------------------------------------------------------------------
# 2. `context` CLI (Vault + `_posts/` + history dedup)
# ---------------------------------------------------------------------------


def test_context_cli_extracts_vault_posts_and_history_dedup(tmp_path: Path, capsys):
    vault = tmp_path / "vault"
    (vault / "10_Daily").mkdir(parents=True)
    (vault / "10_Daily" / "2026-12-28.md").write_text("# Daily\nStudied vLLM.", encoding="utf-8")

    blog_repo = tmp_path / "blog"
    posts_dir = blog_repo / "_posts"
    posts_dir.mkdir(parents=True)
    (posts_dir / "2026-12-20-vllm-paged-attention.md").write_text(
        '---\nlayout: post\ntitle: "vLLM PagedAttention 작동 원리"\n'
        'date: "2026-12-20 09:00:00 +0900"\n---\nBody\n',
        encoding="utf-8",
    )

    history_path = tmp_path / "state" / "cloud_history.json"
    record_run(
        history_path,
        {
            "date": "2026-12-27",
            "title": "FlashAttention-3 Review",
            "url": "https://Example.COM/flash-attention/",
            "slug": "flash-attention-3",
            "status": "draft_pr",
        },
    )

    code, data = _run_cli(
        capsys,
        [
            "context",
            "--vault",
            str(vault),
            "--blog-repo",
            str(blog_repo),
            "--history",
            str(history_path),
            "--days",
            "30",
        ],
    )
    assert code == 0
    assert len(data["vault"]["daily_notes"]) == 1
    assert len(data["existing_posts"]) == 1
    assert data["existing_posts"][0]["slug"] == "vllm-paged-attention"
    assert data["existing_posts"][0]["title"] == "vLLM PagedAttention 작동 원리"
    assert "https://example.com/flash-attention" in data["dedup_urls"]
    assert "flashattention-3 review" in data["dedup_titles"]
    assert "vllm pagedattention 작동 원리" in data["dedup_titles"]
    assert data["diagnostics"] == []


def test_context_cli_handles_missing_paths_gracefully(tmp_path: Path, capsys):
    code, data = _run_cli(
        capsys,
        [
            "context",
            "--vault",
            str(tmp_path / "no-vault"),
            "--blog-repo",
            str(tmp_path / "no-blog"),
            "--history",
            str(tmp_path / "no-history.json"),
        ],
    )
    assert code == 0
    assert set(data["diagnostics"]) == {
        "vault_path_missing",
        "blog_posts_dir_missing",
        "history_file_missing",
    }
    assert data["existing_posts"] == []
    assert data["history"] == {"schema_version": 1, "runs": []}


# ---------------------------------------------------------------------------
# 3. `collect` CLI dedup filtering
# ---------------------------------------------------------------------------


def test_collect_cli_deduplicates_against_history_and_blog_posts(tmp_path: Path, monkeypatch, capsys):
    blog_repo = tmp_path / "blog"
    (blog_repo / "_posts").mkdir(parents=True)
    (blog_repo / "_posts" / "2026-12-10-existing-topic.md").write_text(
        '---\nlayout: post\ntitle: "Existing Blog Topic"\ndate: "2026-12-10 09:00:00 +0900"\n---\n',
        encoding="utf-8",
    )

    history_path = tmp_path / "cloud_history.json"
    record_run(
        history_path,
        {
            "date": "2026-12-21",
            "title": "Seen Paper",
            "url": "https://arxiv.org/abs/2601.00001/",
            "slug": "seen-paper",
            "status": "draft_pr",
        },
    )

    async def fake_collect_all(self, limit_per_source: int = 10):
        print("noisy collector stdout should be redirected to stderr")
        return [
            TrendItem(title="Seen URL Different Title", url="https://arxiv.org/abs/2601.00001", source="arXiv"),
            TrendItem(title="existing blog topic", url="https://example.invalid/new-url", source="HackerNews"),
            TrendItem(title="Brand New Systems Paper", url="https://example.invalid/brand-new", source="GeekNews"),
        ]

    monkeypatch.setattr(cli_main.TrendOrchestrator, "collect_all", fake_collect_all)

    code, data = _run_cli(
        capsys,
        [
            "collect",
            "--limit-per-source",
            "5",
            "--history",
            str(history_path),
            "--blog-repo",
            str(blog_repo),
        ],
    )
    assert code == 0
    assert data["success"] is True
    assert data["collected_count"] == 1
    assert data["filtered_count"] == 2
    assert data["items"][0]["title"] == "Brand New Systems Paper"


# ---------------------------------------------------------------------------
# 4. `snapshot` CLI offline packet generation
# ---------------------------------------------------------------------------


def test_snapshot_cli_offline_packet_success_and_blocked(tmp_path: Path, monkeypatch, capsys):
    primary_url = "https://github.com/org/pageindex"
    extra_url = "https://example.invalid/notes"
    raw_text = (
        "# API mechanism\n\nPersist the request before acknowledgement.\f"
        "# Baseline alternatives\n\nCompare with the in-memory queue.\f"
        "# Deployment constraints\n\nRequires durable storage; unsuitable when writes are unavailable."
    )
    sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()

    def fake_fetch(url: str, *, snapshot_dir: Path | str):
        snap_dir = Path(snapshot_dir)
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_path = snap_dir / "snap.json"
        snap_path.write_text("{}", encoding="utf-8")
        if url == primary_url:
            return SourceRecord(
                url=primary_url,
                final_url=primary_url,
                fetched_at="2026-12-28T00:00:00Z",
                title="PageIndex tool library",
                kind="markdown",
                sha256=sha,
                text=raw_text,
                locations=("section:1:api-mechanism", "section:2:baseline-alternatives", "section:3:deployment-constraints"),
                snapshot_path=snap_path,
                role="primary",
            )
        extra_text = "# Notes\n\nSecondary context note."
        return SourceRecord(
            url=extra_url,
            final_url=extra_url,
            fetched_at="2026-12-28T00:00:00Z",
            title="Extra notes",
            kind="markdown",
            sha256=hashlib.sha256(extra_text.encode("utf-8")).hexdigest(),
            text=extra_text,
            locations=("section:1:notes",),
            snapshot_path=snap_path,
            role="secondary",
        )

    monkeypatch.setattr(cli_main, "fetch_source", fake_fetch)

    out_dir = tmp_path / "bundle-ok"
    code, data = _run_cli(
        capsys,
        [
            "snapshot",
            "--url",
            primary_url,
            "--extra-url",
            extra_url,
            "--title",
            "PageIndex",
            "--question",
            "When should the persistent queue be adopted?",
            "--out",
            str(out_dir),
        ],
    )
    assert code == 0
    assert data["status"] == "OK"
    assert data["claim_count"] == 3
    assert data["reasons"] == []
    assert data["brief_ready"] is True
    assert (out_dir / "packet.json").is_file()
    assert (out_dir / "packet.md").is_file()
    assert "### E1" in (out_dir / "packet.md").read_text(encoding="utf-8")

    # Blocked source -> NEEDS_RESEARCH + exit 1
    def fake_fetch_failed(url: str, *, snapshot_dir: Path | str):
        return SourceRecord(
            url=url,
            final_url=url,
            fetched_at="2026-12-28T00:00:00Z",
            title=url,
            kind="html",
            error="http_404",
            diagnostics=("HTTP status 404",),
            role="unknown",
        )

    monkeypatch.setattr(cli_main, "fetch_source", fake_fetch_failed)
    blocked_dir = tmp_path / "bundle-blocked"
    code_b, data_b = _run_cli(
        capsys,
        [
            "snapshot",
            "--url",
            "https://example.invalid/missing",
            "--title",
            "Missing",
            "--question",
            "Does it exist?",
            "--out",
            str(blocked_dir),
        ],
    )
    assert code_b == 1
    assert data_b["status"] == "NEEDS_RESEARCH"
    assert "http_404" in data_b["reasons"]
    assert (blocked_dir / "packet.json").is_file()
    assert (blocked_dir / "packet.md").is_file()


# ---------------------------------------------------------------------------
# 5. `validate` CLI (PASS, metric conditions, first-person, private leakage)
# ---------------------------------------------------------------------------


def test_validate_cli_valid_draft_passes_with_md_and_verdicts(tmp_path: Path, capsys):
    packet = _make_valid_packet()
    draft = _make_valid_draft_dict()
    verdicts = {
        "flow:0": "supported",
        "compare:0": "supported",
        "conditions:0": "supported",
        "decision:0": "supported",
    }
    bundle = _write_bundle(tmp_path / "valid", packet, draft, write_md=True, verdicts=verdicts)

    code, data = _run_cli(capsys, ["validate", "--bundle", str(bundle)])
    assert code == 0
    assert data["passed"] is True
    assert data["status"] == "PASS"
    assert data["issues"] == []
    assert data["privacy_issues"] == []
    assert data["frontmatter"]["title"] == "PageIndex 채택 조건"


def test_validate_cli_fails_missing_metric_conditions(tmp_path: Path, capsys):
    packet = _make_valid_packet(with_metric=True)
    draft = _make_valid_draft_dict(with_metric_missing_conditions=True)
    bundle = _write_bundle(tmp_path / "missing-cond", packet, draft)

    code, data = _run_cli(capsys, ["validate", "--bundle", str(bundle)])
    assert code == 1
    assert data["passed"] is False
    assert data["status"] == "NEEDS_REVISION"
    codes = {issue["code"] for issue in data["issues"]}
    assert "missing_metric_conditions" in codes


def test_validate_cli_fails_first_person_experience_claim(tmp_path: Path, capsys):
    packet = _make_valid_packet()
    draft = _make_valid_draft_dict()
    draft["sections"][0]["text"] += "\n\n직접 써 보니 성능이 훌륭했다."
    bundle = _write_bundle(tmp_path / "first-person", packet, draft)

    code, data = _run_cli(capsys, ["validate", "--bundle", str(bundle)])
    assert code == 1
    assert data["passed"] is False
    codes = {issue["code"] for issue in data["issues"]}
    assert "invented_experience" in codes


@pytest.mark.parametrize(
    ("leak_snippet", "expected_kind"),
    [
        ("참고: C:\\Users\\dongwoo\\ObsidianVault\\secret", "obsidian_vault_name"),
        ("링크: [[비공개 노트]]", "obsidian_wikilink"),
        ("출처: 10_Daily/2026/2026-12-28.md", "obsidian_daily_path"),
        ("메모: 20_Projects/my-project.md", "obsidian_projects_path"),
        ("위키: 40_Resources/42_기술_학습_위키/llm.md", "obsidian_wiki_path"),
        ("일기: 2026-12-28.md", "diary_filename"),
    ],
)
def test_validate_cli_blocks_private_vault_leakage(
    tmp_path: Path, capsys, leak_snippet: str, expected_kind: str
):
    vault = tmp_path / "MyPrivateVault"
    packet = _make_valid_packet()
    draft = _make_valid_draft_dict()
    draft["sections"][1]["text"] += f"\n\n{leak_snippet}"
    bundle = _write_bundle(tmp_path / f"leak-{expected_kind}", packet, draft)

    code, data = _run_cli(capsys, ["validate", "--bundle", str(bundle), "--vault", str(vault)])
    assert code == 1
    assert data["passed"] is False
    kinds = {issue["kind"] for issue in data["privacy_issues"]}
    assert expected_kind in kinds


def test_check_private_vault_leakage_detects_configured_vault_path(tmp_path: Path):
    vault = tmp_path / "CustomSecretNotes"
    findings = check_private_vault_leakage(f"Read from {vault.as_posix()}/note.md", vault_path=vault)
    assert any(item["kind"] == "vault_absolute_path" for item in findings)


def test_validate_cli_fails_draft_md_mismatch(tmp_path: Path, capsys):
    packet = _make_valid_packet()
    draft = _make_valid_draft_dict()
    bundle = _write_bundle(tmp_path / "mismatch", packet, draft, write_md=True)
    (bundle / "draft.md").write_text(
        (bundle / "draft.md").read_text(encoding="utf-8") + "\nExtra drifted prose.\n",
        encoding="utf-8",
    )

    code, data = _run_cli(capsys, ["validate", "--bundle", str(bundle)])
    assert code == 1
    assert data["passed"] is False
    assert any(issue["code"] == "draft_md_mismatch" for issue in data["issues"])


# ---------------------------------------------------------------------------
# 6. `prepare-post` CLI (valid LF output, bad slug, unvalidated bundle)
# ---------------------------------------------------------------------------


def test_prepare_post_cli_writes_canonical_lf_jekyll_file(tmp_path: Path, capsys):
    packet = _make_valid_packet()
    draft = _make_valid_draft_dict()
    bundle = _write_bundle(tmp_path / "bundle", packet, draft)
    blog_repo = tmp_path / "blog"
    blog_repo.mkdir()

    code, data = _run_cli(
        capsys,
        [
            "prepare-post",
            "--bundle",
            str(bundle),
            "--blog-repo",
            str(blog_repo),
            "--slug",
            "pageindex-durable-queue",
        ],
    )
    assert code == 0
    assert data["success"] is True
    assert data["relative_path"] == "_posts/2026-10-07-pageindex-durable-queue.md"
    assert data["date"] == "2026-10-07"
    assert data["title"] == "PageIndex 채택 조건"

    post_path = Path(data["post_path"])
    assert post_path.is_file()
    raw_bytes = post_path.read_bytes()
    assert b"\r\n" not in raw_bytes
    assert raw_bytes.endswith(b"\n")
    assert hashlib.sha256(raw_bytes).hexdigest() == data["sha256"]


@pytest.mark.parametrize("bad_slug", ["../escape", "BadSlug", "ab", "bad_slug", "a--b", "slug/sub"])
def test_prepare_post_cli_rejects_bad_slug(tmp_path: Path, capsys, bad_slug: str):
    packet = _make_valid_packet()
    draft = _make_valid_draft_dict()
    bundle = _write_bundle(tmp_path / "bundle", packet, draft)
    blog_repo = tmp_path / "blog"
    blog_repo.mkdir()

    code, data = _run_cli(
        capsys,
        [
            "prepare-post",
            "--bundle",
            str(bundle),
            "--blog-repo",
            str(blog_repo),
            "--slug",
            bad_slug,
        ],
    )
    assert code == 1
    assert data["success"] is False
    assert "slug" in data["error"].lower()
    assert not (blog_repo / "_posts").exists()


def test_prepare_post_cli_rejects_unvalidated_bundle(tmp_path: Path, capsys):
    packet = _make_valid_packet()
    draft = _make_valid_draft_dict()
    draft["sections"][0]["text"] += "\n\n직접 배포해 보니 완벽했다."
    bundle = _write_bundle(tmp_path / "bad-bundle", packet, draft)
    blog_repo = tmp_path / "blog"
    blog_repo.mkdir()

    code, data = _run_cli(
        capsys,
        [
            "prepare-post",
            "--bundle",
            str(bundle),
            "--blog-repo",
            str(blog_repo),
            "--slug",
            "valid-slug-name",
        ],
    )
    assert code == 1
    assert data["success"] is False
    assert data["validation"]["passed"] is False
    assert not (blog_repo / "_posts").exists()

    with pytest.raises(PostPrepError):
        prepare_jekyll_post(bundle, blog_repo, "valid-slug-name")


# ---------------------------------------------------------------------------
# 7. `history-record` CLI (atomic append and reload)
# ---------------------------------------------------------------------------


def test_history_record_cli_atomic_append_and_reload(tmp_path: Path, capsys):
    history_path = tmp_path / "state" / "cloud_history.json"
    candidates_path = tmp_path / "candidates.json"
    candidates_path.write_text(
        json.dumps([{"title": "Cand 1", "url": "https://example.invalid/1"}]),
        encoding="utf-8",
    )

    code1, data1 = _run_cli(
        capsys,
        [
            "history-record",
            "--history",
            str(history_path),
            "--date",
            "2026-12-28",
            "--title",
            "PageIndex Queue",
            "--url",
            "https://example.invalid/pageindex",
            "--slug",
            "pageindex-queue",
            "--pr-url",
            "https://github.com/GooDongWoo/blog/pull/12",
            "--pr-number",
            "12",
            "--status",
            "draft_pr",
            "--candidates-json",
            str(candidates_path),
        ],
    )
    assert code1 == 0
    assert data1["success"] is True
    assert data1["run_count"] == 1
    assert data1["entry"]["pr_number"] == 12
    assert len(data1["entry"]["candidates"]) == 1

    code2, data2 = _run_cli(
        capsys,
        [
            "history-record",
            "--history",
            str(history_path),
            "--date",
            "2026-12-29",
            "--title",
            "Skipped Topic",
            "--url",
            "https://example.invalid/skipped",
            "--slug",
            "skipped-topic",
            "--status",
            "skipped",
        ],
    )
    assert code2 == 0
    assert data2["run_count"] == 2

    reloaded = load_history(history_path)
    assert reloaded["schema_version"] == 1
    assert len(reloaded["runs"]) == 2
    urls, titles = known_entries(reloaded)
    assert "https://example.invalid/pageindex" in urls
    assert "https://example.invalid/skipped" in urls
    assert "pageindex queue" in titles
    assert "skipped topic" in titles

    # No leftover temp files in directory
    assert [p.name for p in history_path.parent.iterdir()] == ["cloud_history.json"]

    # Invalid date fails cleanly
    code3, data3 = _run_cli(
        capsys,
        [
            "history-record",
            "--history",
            str(history_path),
            "--date",
            "2026-99-99",
            "--title",
            "Bad Date",
            "--url",
            "https://example.invalid/bad",
            "--slug",
            "bad-date",
        ],
    )
    assert code3 == 1
    assert data3["success"] is False


def test_astro_prepare_preserves_body_and_hides_draft(tmp_path, capsys):
    import yaml
    from src.editorial.models import DraftText
    bundle = _write_bundle(tmp_path / "bundle", _make_valid_packet(), _make_valid_draft_dict())
    blog = tmp_path / "blog"
    (blog / "src/content/blog").mkdir(parents=True)
    code, data = _run_cli(capsys, ["prepare-post", "--bundle", str(bundle),
        "--blog-repo", str(blog), "--slug", "queue-decision"])
    assert code == 0
    assert data["relative_path"] == "src/content/blog/2026-10-07-queue-decision/index.md"
    output = Path(data["post_path"]).read_text()
    _, header, body = output.split("---", 2)
    meta = yaml.safe_load(header)
    assert set(meta) == {"title", "summary", "date", "tags", "draft"}
    assert meta["title"] == "PageIndex 채택 조건"
    assert meta["date"] == "2026-10-07"
    assert meta["draft"] is True
    draft = DraftText.model_validate_json((bundle / "draft.json").read_text())
    assert body.rstrip() == draft.content[len(draft.frontmatter):].rstrip()
    assert not (blog / "_posts").exists()
    # Repeated staging cannot overwrite an existing draft.
    code, data = _run_cli(capsys, ["prepare-post", "--bundle", str(bundle),
        "--blog-repo", str(blog), "--slug", "queue-decision", "--format", "astro"])
    assert code == 1 and "already exists" in data["error"]
    assert Path(blog / "src/content/blog/2026-10-07-queue-decision/index.md").read_text() == output


def test_astro_prepare_fail_closed_and_reject_escape(tmp_path, capsys):
    draft = _make_valid_draft_dict()
    draft["sections"][0]["text"] += "\n\n직접 배포해 보니 완벽했다."
    bundle = _write_bundle(tmp_path / "bundle", _make_valid_packet(), draft)
    blog = tmp_path / "blog"
    (blog / "src/content/blog").mkdir(parents=True)
    code, data = _run_cli(capsys, ["prepare-post", "--bundle", str(bundle),
        "--blog-repo", str(blog), "--slug", "queue-decision", "--format", "astro"])
    assert code == 1 and data["validation"]["passed"] is False
    assert not list((blog / "src/content/blog").iterdir())
    good = _write_bundle(tmp_path / "good", _make_valid_packet(), _make_valid_draft_dict())
    external = tmp_path / "outside"
    external.mkdir()
    (blog / "src/content/blog/2026-10-07-queue-decision").symlink_to(external, target_is_directory=True)
    code, data = _run_cli(capsys, ["prepare-post", "--bundle", str(good),
        "--blog-repo", str(blog), "--slug", "queue-decision", "--format", "astro"])
    assert code == 1 and "escapes" in data["error"]
    assert not list(external.iterdir())


def test_astro_context_and_collect_dedup_cited_source(tmp_path, monkeypatch, capsys):
    post = tmp_path / "blog/src/content/blog/2026-10-01-already-reviewed/index.md"
    post.parent.mkdir(parents=True)
    post.write_text("---\ntitle: 기존 기술 분석\nsummary: 분석\ndate: '2026-10-01'\ntags: [AI]\ndraft: false\n---\n\n[E1](https://example.com/primary/)\n", encoding="utf-8")
    vault = tmp_path / "vault"
    vault.mkdir()
    history = tmp_path / "history.json"
    history.write_text('{"schema_version": 1, "runs": []}')
    args = ["--blog-repo", str(tmp_path / "blog"), "--history", str(history)]
    code, data = _run_cli(capsys, ["context", *args, "--vault", str(vault)])
    assert code == 0 and data["diagnostics"] == []
    assert data["existing_posts"][0]["slug"] == "already-reviewed"
    assert "https://example.com/primary" in data["dedup_urls"]
    async def fake(self, limit_per_source=10):
        return [TrendItem(title="Different", url="https://example.com/primary", source="x"),
                TrendItem(title="New", url="https://example.com/new", source="x")]
    monkeypatch.setattr(cli_main.TrendOrchestrator, "collect_all", fake)
    code, data = _run_cli(capsys, ["collect", *args])
    assert code == 0 and data["collected_count"] == 1
    assert data["filtered_count"] == 1


def test_privacy_guard_blocks_verbatim_private_content_without_echoing(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    private = "이 문장은 공개해서는 안 되는 개인 프로젝트의 구체적인 상황을 기술하고 있는 비공개 문장입니다."
    (vault / "private-plan.md").write_text(private, encoding="utf-8")
    matches = check_private_vault_leakage("초안: " + private, vault)
    assert any(m["kind"] == "private_text" for m in matches)
    assert private not in json.dumps(matches, ensure_ascii=False)
    assert any(m["kind"] == "private_filename" for m in check_private_vault_leakage("private-plan.md", vault))


def test_evidence_selection_preserves_full_packet_and_literal_bindings(tmp_path, capsys):
    packet = _make_valid_packet()
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    full = packet.model_dump_json(indent=2)
    (bundle / "packet.json").write_text(full)
    proposals = tmp_path / "proposals.json"
    proposals.write_text(json.dumps({"claims": [
        {"url": c.source_refs[0].url, "location": c.source_refs[0].location, "text": c.text}
        for c in packet.claims], "gaps": ["No additional numerical results used"]}))
    code, report = _run_cli(capsys, ["select-evidence", "--bundle", str(bundle), "--proposals", str(proposals)])
    assert code == 0 and report["brief_ready"]
    assert (bundle / "packet.full.json").read_text() == full
    selected = ResearchPacket.model_validate_json((bundle / "packet.json").read_text())
    assert selected.sources == packet.sources
    assert "evidence_selection_omits_unselected_spans" in selected.gaps
    assert [c.text for c in selected.claims] == [c.text for c in packet.claims]


def test_evidence_selection_rejects_unlocated_claims(tmp_path, capsys):
    packet = _make_valid_packet()
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    full = packet.model_dump_json(indent=2)
    (bundle / "packet.json").write_text(full)
    proposals = tmp_path / "proposals.json"
    c = packet.claims[0]
    proposals.write_text(json.dumps({"claims": [
        {"url": c.source_refs[0].url, "location": c.source_refs[0].location, "text": "fabricated fact"}],
        "gaps": []}))
    code, report = _run_cli(capsys, ["select-evidence", "--bundle", str(bundle), "--proposals", str(proposals)])
    assert code == 1 and not report["success"]
    assert (bundle / "packet.json").read_text() == full
    assert not (bundle / "packet.full.json").exists()
