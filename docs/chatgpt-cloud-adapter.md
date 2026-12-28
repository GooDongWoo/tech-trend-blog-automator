# ChatGPT cloud adapter

Keep `.agents/skills/blog-workflow/SKILL.md`, the three role prompts and policy v1.2 as editorial authority. Their Antigravity-specific model names and transport commands are platform-specific; on ChatGPT use native agents (separate independent validator) and authenticated GitHub connector operations if gh is unavailable. Do not bypass the validator or accept writer-issued verdicts.

## Preflight
- Resolve the latest GitHub repository metadata and branch heads. The blog uses Astro and currently defaults to `master`, not `main`.
- Materialize verified source blobs (including test fixtures) and install `requirements.txt` plus pytest. Never disable TLS verification. Run the offline test suite.
- Materialize public blog Markdown under its original `src/content/blog/<date>-<slug>/index.md` paths. Read relevant private Vault markdown via GET-only connector calls into an ephemeral, non-git, read-only snapshot; verify blob hashes. Never create, edit, commit, index, or push anything in the remote Vault. Pass raw excerpts ONLY to Topic Scout; public writers receive sanitized theme hints, never private context. Compare the private snapshot hashes before and after.
- Run context and collect against those snapshots; query all blog PR states and recent repository activity through read-only connector operations. Explicitly report unavailable sources and fail closed on missing required context.
- Use the original snapshot/validate contracts. Writers must not create verdicts. Validator binds independent judgments to exact draft/evidence/claim hashes and checks original snapshots. No fallback drafts.

## Astro staging and review
Run `python main.py prepare-post --format astro --bundle DIR --blog-repo STAGING --slug SLUG --vault READ_ONLY_SNAPSHOT` only after independent review and PASS. It converts validated metadata to Astro, preserves the validated body and writes `src/content/blog/YYYY-MM-DD-slug/index.md` atomically with `draft: true`. Use a fresh staging checkout; existing paths are rejected. The neutral summary is derived from the validated title rather than invented technical claims.
Check the exact output bytes and SHA-256 before uploading only this file to a new `draft/YYYY-MM-DD-slug` branch based on the current default branch. Create a *Draft PR*; never write the blog default branch, mark ready or merge unattended. Do not commit scratch bundles or private content. Record only sanitized candidate metadata in cloud_history.json; use compare-and-swap when possible and reconcile an existing PR before retrying.

Publication requires explicit user approval of the exact reviewed PR/revision. Revalidate the same bundle and confirm that body and metadata are unchanged, except the authorized change of Astro `draft: true` to `draft: false`; only then mark the PR ready and merge. Without access to durable source bundles or a fresh equivalent independent revalidation, stop rather than claim the prior run is still valid.

The scheduled runtime must independently establish access to tools, Python, source networks, and isolated review before creating posts. Interactive testing does not establish scheduled capability.
