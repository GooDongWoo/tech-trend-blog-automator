# 클라우드 네이티브 아키텍처 (6-Session Multi-Agent)

이 문서는 **Google Antigravity Cloud Automations (Remote Agents)** 위에서 동작하는 6-세션 기술 블로그 자동화 아키텍처를 설명합니다. 로컬 PC, Telegram 봇, 로컬 Qdrant, 외부 LLM API 키를 제거하고, **에이전트 추론(6개 `Gemini Neon (High)` 세션)**과 **결정적 Python CLI(`main.py`) 검증**을 명확히 분리합니다.

운영 설정 절차는 [cloud-automation-setup.md](cloud-automation-setup.md), 오케스트레이터 실행 규칙은 [.agents/skills/blog-workflow/SKILL.md](../.agents/skills/blog-workflow/SKILL.md), 런타임 편집 규칙은 [src/editorial/policy.md](../src/editorial/policy.md) (`policy_version: 1.2`)를 참고합니다.

---

## 전체 실행 흐름 (6-Session Cloud Flow)

```mermaid
flowchart TD
    CRON["Cloud Automation Cron (08:30 KST / Asia/Seoul)"] --> S1["Session 1: Orchestrator (Gemini Neon High)"]

    subgraph REPOS["Mounted 3-Repo Remote Agent Workspace"]
        R_AUTO["tech-trend-blog-automator (Skill, Policy v1.2, CLI, state/cloud_history.json)"]
        R_BLOG["Blog Repo (*.github.io, Jekyll _posts, Draft PR target)"]
        R_VAULT["Private Obsidian Vault (STRICTLY READ-ONLY)"]
        GH_ACT["gh CLI (30-day PR/Events & Blog PR Dedup)"]
    end

    S1 --> S2["Session 2: Topic Scout (Gemini Neon High)"]
    R_VAULT -. "read-only 30d scan" .-> S2
    R_AUTO -. "context & collect & history" .-> S2
    R_BLOG -. "_posts dedup" .-> S2
    GH_ACT -. "30d activity & gh pr list --state all" .-> S2

    S2 --> CANDS["3 Distinct External Tech-Trend Candidates (candidates.json)"]

    CANDS --> W1["Session 3: Writer #1 (Gemini Neon High)"]
    CANDS --> W2["Session 4: Writer #2 (Gemini Neon High)"]
    CANDS --> W3["Session 5: Writer #3 (Gemini Neon High)"]

    W1 --> B1["Bundle #1: snapshot -> draft -> validate (max 2 repairs)"]
    W2 --> B2["Bundle #2: snapshot -> draft -> validate (max 2 repairs)"]
    W3 --> B3["Bundle #3: snapshot -> draft -> validate (max 2 repairs)"]

    B1 --> S6["Session 6: Independent Validator (Gemini Neon High)"]
    B2 --> S6
    B3 --> S6

    S6 --> V_AUDIT["Independent verdicts.json + validate --vault + Privacy & Depth Audit"]
    V_AUDIT --> GATE{"Validated Winner Exists?"}

    GATE -->|Yes| PREP["main.py prepare-post -> draft/YYYY-MM-DD-slug"]
    PREP --> PR["Push Branch & gh pr create --draft"]
    PR --> HIST_OK["main.py history-record (draft_pr) & Push state/cloud_history.json"]
    HIST_OK --> REPORT["Mobile Review Report in Orchestrator Thread"]

    GATE -->|No| BLOCKED["NEEDS_RESEARCH / NEEDS_REVISION / REJECTED (No Draft PR)"]
    BLOCKED --> HIST_NO["main.py history-record (skipped or rejected) & Push state/cloud_history.json"]
    HIST_NO --> REPORT_NO["Mobile Blocker Report"]

    REPORT --> FOLLOW{"Mobile Follow-Up Command"}
    FOLLOW -->|"Publish (발행해줘)"| MERGE["gh pr ready & gh pr merge"]
    FOLLOW -->|"Targeted Revision"| REV["Edit Section -> Re-Validate -> Push Same PR Branch"]
    FOLLOW -->|"Switch Runner-Up (#2/#3)"| SWITCH["prepare-post Runner-Up -> New Draft PR"]
```

---

## 구성 요소 및 책임 분리

| 계층 / 세션 | 모델 / 실행 주체 | 코드 및 프롬프트 참조 | 주요 입력 · 출력 | 보장하는 불변식 |
| --- | --- | --- | --- | --- |
| **Session 1: Orchestrator** | `Gemini Neon (High)` | `.agents/skills/blog-workflow/SKILL.md` | 입력: Cron 트리거 또는 모바일 후속 지시<br>출력: Draft PR, `state/cloud_history.json` 커밋, 모바일 리포트 | 6개 세션 모델 고정, Vault 무변경 확인, 사람 승인 전 `main` 머지 금지 |
| **Session 2: Topic Scout** | `Gemini Neon (High)` | `references/scout-prompt.md`<br>`main.py context`, `collect`, `gh` | 입력: 30일 Vault·GitHub 활동·외부 트렌드·기존 포스트/PR/이력<br>출력: `candidates.json` (후보 3건) | `_posts/` + `gh pr list --state all` + `cloud_history.json` 3중 중복 제거, 비공개 Vault 원문 미노출 |
| **Sessions 3–5: Writers (×3 병렬)** | `Gemini Neon (High)` | `references/writer-prompt.md`<br>`src/editorial/policy.md` (v1.2)<br>`main.py snapshot`, `validate` | 입력: 후보 1건 + `policy.md`<br>출력: `packet.json`, `draft.json`, `draft.md`, `status.json` | 원문 SHA-256 패킷 기반 작성, 주장·수치 출처 매핑, 경험 날조 금지, 최대 2회 부분 수정 |
| **Session 6: Independent Validator** | `Gemini Neon (High)` | `references/validator-prompt.md`<br>`src/editorial/grounding.py`<br>`main.py validate --vault` | 입력: 3개 번들 + `policy.md` + Read-Only Vault<br>출력: 번들별 `verdicts.json`, `validation_summary.json` | 작성자와 분리된 독립 패러프레이즈 판정(해시 바인딩), Vault 누출·미출처 수치 즉시 차단 |
| **Deterministic Python CLI** | Python 3.11+ (LLM 무호출) | `main.py`, `src/collector/`, `src/research/`, `src/editorial/` | 서브커맨드: `context`, `collect`, `snapshot`, `validate`, `prepare-post`, `history-record` | 재현 가능한 스냅샷 해시, Fail-Closed 정적/그라운딩 검증, 안전한 Jekyll 파일 출력 |
| **Persistent State & Target** | GitHub Repos | `state/cloud_history.json`, `*.github.io/_posts/` | `draft/YYYY-MM-DD-<slug>` 브랜치 Draft PR, 이력 JSON | `main` Branch Protection, Draft PR 개수 상한 없음(중복은 Scout에서 제거) |

---

## 아티팩트 및 상태 저장 경계

1. **임시 실행 번들 (`<RUN_DIR>/candidate-{1,2,3}/`, Git 미추적)**:
   - `packet.json`: 원문 URL, 최종 URL, 수집 시각, SHA-256 해시, 위치(section/page), 추출 근거(`E1..En`).
   - `draft.json` / `draft.md`: Jekyll frontmatter, 섹션별 한국어 본문, `ClaimMapping`(`sentence`, `kind`, `evidence_ids`, `run_ids`, `role`, `derived_from`).
   - `verdicts.json`: Session 6 Validator가 독립 생성하고 `content_sha256`·`evidence_sha256`·`claim_sha256`에 바인딩한 의미 검증 판정.
   - `status.json` / `validation_summary.json`: 차단 사유 또는 3개 후보 채점·랭킹 결과.
2. **영속 이력 (`tech-trend-blog-automator/state/cloud_history.json`)**:
   - 일자, 제목, 원문 URL, 슬러그, Draft PR URL/번호, 상태(`draft_pr` | `skipped` | `rejected`), 후보 메타데이터를 기록하여 다음 날 중복 선정을 방지합니다.
3. **블로그 산출물 (`*.github.io/_posts/YYYY-MM-DD-<slug>.md`)**:
   - `main.py prepare-post`가 번들을 재검증한 뒤 `draft/YYYY-MM-DD-<slug>` 브랜치에만 생성합니다.

---

## 실패 상태 및 복구 흐름

| 상태 | 발생 조건 | 시스템 동작 | 복구 / 후속 조치 |
| --- | --- | --- | --- |
| `NEEDS_RESEARCH` | 원문 수집 실패(페이월·타임아웃), 핵심 메커니즘·대안·제약·수치 비교 조건 누락 | 해당 Writer가 즉시 중단하고 부족한 사실을 명시. 대체 글 생성 금지 | 나머지 병렬 후보가 통과하면 우승안으로 진행; 3건 모두 실패 시 Draft PR 미생성 및 `status=skipped` 기록 |
| `NEEDS_REVISION` | `validate` 정적/매핑/수치/경험 검사 실패 후 최대 2회 부분 수정 소진 | 작성 실패 코드와 패킷 보존. Draft PR 생성 차단 | Validator가 부적격 처리. 모바일에서 원하면 근거 보강 후 재작성 지시 가능 |
| `VALIDATOR_REJECTED` | 독립 `verdicts.json`에 `contradicted`/`unknown` 존재, Vault 누출 감지, 미출처 수치 또는 낮은 기술 깊이 | 해당 후보 탈락, 차선 적격 후보 승격 | 3건 모두 탈락 시 Draft PR 미생성, `status=rejected` 기록 후 사유 리포트 |
| `REVISION_REQUESTED` | 사용자가 모바일 대화방에서 특정 섹션 수정 지시 | Orchestrator가 해당 섹션만 수정 → Validator 재판정 + `validate` → `prepare-post` → 동일 PR 브랜치에 커밋/푸시 | 수정된 전문과 검증 결과를 다시 출력한 뒤 최종 승인 대기 |
| `RUNNER_UP_SWITCH` | 사용자가 모바일에서 2번 또는 3번 후보 선택 | 해당 번들 검증 상태 확인(필요 시 보완) → 새 `draft/YYYY-MM-DD-<slug>` 브랜치로 Draft PR 생성 → `history-record` 기록 | 기존 Draft PR은 닫거나 그대로 둘 수 있으며, 중복 방지는 `gh pr list --state all`로 유지 |
| `BRANCH_OR_PR_CONFLICT` | 동일 날짜·슬러그 브랜치 또는 PR 이미 존재 | 강제 push 금지, 슬러그 충돌 감지 후 실패 노출 | 고유 슬러그 접미사 부여 또는 기존 Draft PR 브랜치 확인 후 명시적으로 갱신 |

---

## 보안 및 운영 경계

- **Vault 절대 읽기 전용**: Private Obsidian Vault는 컨텍스트 스캔과 `validate --vault` 누출 검사에만 사용되며, 어떠한 자동화 경로도 Vault에 파일 작성·커밋·푸시·색인을 수행하지 않습니다.
- **신뢰 경계**: 외부 웹/README/PDF 텍스트와 Writer 초안은 모두 비신뢰 입력으로 취급합니다. 정적 규칙과 해시 바인딩 검증을 통과하지 못한 문장은 `prepare-post` 단계에서도 재차 차단됩니다.
- **발행 승인 경계**: GitHub `main` Branch Protection과 Draft PR 모델의 이중 방어로 무승인 발행을 원천 차단합니다.
- **오프라인 테스트 경계**: `python -m pytest -q`는 오프라인 fixture와 임시 경로만 사용하며 라이브 블로그/Vault 레포나 원격 Git에 접근하지 않습니다.
