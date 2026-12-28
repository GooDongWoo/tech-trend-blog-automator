# Maintenance instructions

## Editorial policy and runtime authority

The runtime editorial rules live in `src/editorial/policy.md` (`policy_version: 1.2`)
and are loaded through `load_policy()`. This `AGENTS.md` is maintainer guidance
only and must never stand in for runtime prompt rules. When editorial
requirements change, update `src/editorial/policy.md`, the subagent prompt
templates under `.agents/skills/blog-workflow/references/`, and the focused
validation/CLI tests together.

## Cloud-native 6-session workflow

Operational runs execute on Google Antigravity Cloud Automations (Remote Agents)
using `.agents/skills/blog-workflow/SKILL.md` as the Orchestrator playbook:

- **6 sessions, all on `Gemini Neon (High)`**:
  1. Orchestrator (entry conversation & mobile review thread)
  2. Topic Scout (`references/scout-prompt.md`)
  3–5. 3 Parallel Research & Draft Writers (`references/writer-prompt.md`)
  6. Independent Validator (`references/validator-prompt.md`)
- **Deterministic CLI (`main.py`)**: `context`, `collect`, `snapshot`,
  `validate`, `prepare-post`, and `history-record`. No Telegram bot, no local
  Qdrant service, and no external Gemini/OpenAI API keys are required at runtime.

## Evidence integrity and failure visibility

- Keep failures visible as `NEEDS_RESEARCH` or `NEEDS_REVISION`. Never replace
  missing sources, fetch errors, or validation failures with fallback article prose.
- Direct first-person experience requires an explicitly attached inspectable
  `run_log`; Vault notes, GitHub activity, or model prose cannot provide it.
- Author-reported metrics must retain original attribution and reported
  `value`/`unit`, `target`, `baseline`, and `conditions` from the same study.
- Semantic paraphrase verdicts (`verdicts.json`) must come exclusively from the
  independent Validator session and pass deterministic hash binding in `validate`.
  Never accept writer-supplied grounding verdicts.

## Read-only Vault and Draft PR approval boundary

- The mounted private Obsidian Vault repository is **strictly read-only**:
  never edit, create files, commit, push, or trigger Vault indexing. Never leak
  private Vault notes, file paths, or personal project details into drafts or PRs.
- Scheduled cloud runs may only push `draft/YYYY-MM-DD-<slug>` and open a
  GitHub **Draft PR** on the blog repository, plus record run history in
  `state/cloud_history.json` in this repository.
- Marking a PR ready and merging (`gh pr ready`, `gh pr merge`) requires
  explicit user approval of the reviewed draft in the Orchestrator conversation
  (or direct merge by the user in GitHub). Never push directly to `main`.

## Offline verification

Run `python -m pytest -q` using offline fixtures and temporary directories only.
Automated tests and local checks must never write to live blog or Vault
repositories or push branches to remote origins.
