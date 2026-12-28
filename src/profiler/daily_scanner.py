"""Read-only Obsidian Vault scanner for recent daily notes, active projects, and interest cues."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, List

_DAILY_NOTE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.md$")
_INTEREST_CUE_RE = re.compile(
    r"관심|interest|roadmap|최적화|optimization|에이전트|agent|학습|(?<![A-Za-z])(?:AI|LLM)(?![A-Za-z])",
    re.IGNORECASE,
)
_INTEREST_DIRS = ("00_Inbox", "30_Areas", "40_Resources")
_SKIP_DIRS = {".obsidian", ".git", ".trash", "10_Daily", "20_Projects"}


def _truncate(text: str, limit: int) -> str:
    cleaned = re.sub(r"\r\n?", "\n", text).strip()
    if len(cleaned) <= limit:
        return cleaned
    if limit <= 3:
        return cleaned[:limit]
    return cleaned[: limit - 3].rstrip() + "..."


def _extract_frontmatter_and_headings(text: str) -> str:
    """Return frontmatter, headings, and inline tags for interest cue matching."""
    parts: list[str] = []
    normalized = re.sub(r"\r\n?", "\n", text)
    if normalized.startswith("---\n"):
        end = normalized.find("\n---", 4)
        if end != -1:
            parts.append(normalized[4:end])
    for line in normalized.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            parts.append(stripped)
        elif "#" in stripped:
            tags = re.findall(r"(?<!\w)#[A-Za-z0-9가-힣_/-]+", stripped)
            if tags:
                parts.extend(tags)
    return "\n".join(parts)


class DailyScanner:
    """Read-only scanner for recent daily notes, active projects, and interest notes."""

    def __init__(self, vault_path: Path):
        self.vault_path = Path(vault_path)
        self.daily_dir = self.vault_path / "10_Daily"
        self.projects_dir = self.vault_path / "20_Projects"

    def _relative_posix(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.vault_path.resolve()).as_posix()
        except ValueError:
            return path.name

    def get_recent_daily_notes(self, days: int = 30) -> List[Dict[str, Any]]:
        """Retrieve up to the most recent `days` daily notes (read-only)."""
        notes: List[Dict[str, Any]] = []
        if days <= 0 or not self.daily_dir.exists():
            return notes

        note_files: list[tuple[str, Path]] = []
        for root, dirs, files in os.walk(self.daily_dir):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for filename in sorted(files):
                match = _DAILY_NOTE_RE.match(filename)
                if match:
                    note_files.append((match.group(1), Path(root) / filename))

        note_files.sort(key=lambda item: (item[0], item[1].as_posix()), reverse=True)

        for date_str, path in note_files[:days]:
            try:
                content = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            notes.append(
                {
                    "date": date_str,
                    "path": str(path),
                    "relative_path": self._relative_posix(path),
                    "content": content,
                }
            )
        return notes

    def get_active_projects(self) -> List[Dict[str, Any]]:
        """Scan `20_Projects/` for active project notes (read-only)."""
        projects: List[Dict[str, Any]] = []
        if not self.projects_dir.exists():
            return projects

        for root, dirs, files in os.walk(self.projects_dir):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for filename in sorted(files):
                if not filename.endswith(".md"):
                    continue
                path = Path(root) / filename
                try:
                    content = path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if "status: in-progress" in content or "status: active" in content or "[개인]" in filename:
                    projects.append(
                        {
                            "name": filename[:-3],
                            "path": str(path),
                            "relative_path": self._relative_posix(path),
                            "content": content,
                        }
                    )
        return projects

    def get_interest_notes(self, max_notes: int = 10) -> List[Dict[str, Any]]:
        """Scan non-daily Vault markdown files matching interest cues (bounded snippets, relative path only)."""
        if max_notes <= 0 or not self.vault_path.exists():
            return []

        candidates: list[Path] = []
        # Root markdown files directly in the Vault root.
        try:
            for entry in sorted(self.vault_path.iterdir(), key=lambda p: p.name):
                if entry.is_file() and entry.suffix.lower() == ".md" and not entry.name.startswith("."):
                    candidates.append(entry)
        except OSError:
            return []

        # Non-daily knowledge folders.
        for folder_name in _INTEREST_DIRS:
            folder = self.vault_path / folder_name
            if not folder.is_dir():
                continue
            for root, dirs, files in os.walk(folder):
                dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS)
                for filename in sorted(files):
                    if filename.endswith(".md") and not filename.startswith("."):
                        candidates.append(Path(root) / filename)

        matched: list[tuple[float, str, Dict[str, Any]]] = []
        for path in candidates:
            try:
                content = path.read_text(encoding="utf-8", errors="ignore")
                mtime = path.stat().st_mtime
            except OSError:
                continue

            cue_surface = f"{path.stem}\n{_extract_frontmatter_and_headings(content)}"
            cues = sorted({m.group(0) for m in _INTEREST_CUE_RE.finditer(cue_surface)}, key=str.casefold)
            if not cues:
                continue

            rel_path = self._relative_posix(path)
            matched.append(
                (
                    mtime,
                    rel_path,
                    {
                        "relative_path": rel_path,
                        "title": path.stem,
                        "matched_cues": cues,
                        "snippet": _truncate(content, 800),
                    },
                )
            )

        matched.sort(key=lambda item: (-item[0], item[1]))
        return [item[2] for item in matched[:max_notes]]

    def scan_summary(self, days: int = 30, max_interest_notes: int = 10) -> Dict[str, Any]:
        """Return bounded, JSON-ready Vault summary with private leakage markers."""
        raw_daily = self.get_recent_daily_notes(days=days)
        raw_projects = self.get_active_projects()
        interest_notes = self.get_interest_notes(max_notes=max_interest_notes)

        daily_notes = [
            {
                "date": item["date"],
                "relative_path": item["relative_path"],
                "excerpt": _truncate(item["content"], 600),
            }
            for item in raw_daily
        ]
        active_projects = [
            {
                "name": item["name"],
                "relative_path": item["relative_path"],
                "excerpt": _truncate(item["content"], 600),
            }
            for item in raw_projects
        ]

        markers: set[str] = set()
        for item in daily_notes:
            markers.add(item["relative_path"])
            markers.add(f"{item['date']}.md")
            markers.add(item["date"])
        for item in active_projects:
            markers.add(item["relative_path"])
            markers.add(f"{item['name']}.md")
        for item in interest_notes:
            markers.add(item["relative_path"])

        return {
            "daily_notes": daily_notes,
            "active_projects": active_projects,
            "interest_notes": interest_notes,
            "vault_private_markers": sorted(markers),
        }
