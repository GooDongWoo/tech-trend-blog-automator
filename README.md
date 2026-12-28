# Tech Trend Blog Automator

**Google Antigravity Cloud Automations (Remote Agents)** 기반의 근거 중심 한국어 기술 블로그 자동화 파이프라인입니다.  
로컬 PC, Telegram 봇, 로컬 Qdrant, 외부 LLM API 키 없이 매일 `08:30 KST`에 클라우드에서 **6-세션 멀티에이전트(`Gemini Neon (High)`)** + **결정적 Python CLI 검증**을 실행해 Jekyll 블로그 레포에 **Draft PR**을 생성하고, Antigravity 모바일 대화방에서 원문 전문 검토·수정·발행까지 완료합니다.

- 클라우드 설정 가이드: [docs/cloud-automation-setup.md](docs/cloud-automation-setup.md)
- 시스템 아키텍처: [docs/architecture.md](docs/architecture.md)
- 오케스트레이터 스킬: [.agents/skills/blog-workflow/SKILL.md](.agents/skills/blog-workflow/SKILL.md)
- 런타임 편집 정책: [src/editorial/policy.md](src/editorial/policy.md) (`policy_version: 1.2`)
- 유지보수 규칙: [AGENTS.md](AGENTS.md)

---

## 6-Session Cloud Workflow

모든 6개 세션은 **`Gemini Neon (High)` (`Gemini 4 Neon (High)`)** 모델로 실행됩니다.

1. **Session 1 — Orchestrator**: 매일 `08:30 KST` (`CRON_TZ=Asia/Seoul 30 8 * * *`)에 시작되는 단일 진입 대화방(모바일 검토 스레드).
2. **Session 2 — Topic Scout**: `main.py context --days 30`, `main.py collect`, `gh` 최근 30일 활동 조회 및 중복 제거(`_posts/`, `gh pr list --state all`, `state/cloud_history.json`)를 거쳐 서로 다른 외부 기술 트렌드 후보 **3개** 선정.
3. **Sessions 3–5 — 3 Parallel Research & Draft Writers**: 후보 3개를 병렬로 분담해 `main.py snapshot`으로 원문 SHA-256 근거 패킷을 수집하고, `src/editorial/policy.md` (`policy_version: 1.2`)에 따라 한국어 기술 초안(`draft.json` + `draft.md`) 작성 및 `main.py validate` 실행(최대 2회 부분 수정, 근거 부족 시 `NEEDS_RESEARCH` / 실패 시 `NEEDS_REVISION` 정직 보고).
4. **Session 6 — Independent Validator**: 3개 번들을 독립 감사하여 `packet.json` 대조 기반 `verdicts.json` 생성, `main.py validate --vault` 재실행, 비공개 Vault 누출·미출처 수치·경험 날조 차단, 기술 깊이 및 판단 명확성 채점 후 1순위 우승안과 차선 후보 추천.
5. **Orchestrator Finalization & Mobile Follow-ups**:
   - 우승 번들로 블로그 레포에 `draft/YYYY-MM-DD-<slug>` 브랜치 생성 → `main.py prepare-post` → 푸시 → `gh pr create --draft` 오픈.
   - `main.py history-record`로 `state/cloud_history.json` 업데이트 커밋/푸시.
   - 모바일 대화방에 Draft PR 링크, 한국어 글 전문, 출처·검증 요약, 2·3순위 요약을 출력.
   - 같은 대화방에서 후속 명령 처리:
     - 발행: `"발행해줘"` / `"PR 머지해줘"` (`gh pr ready` + `gh pr merge`)
     - 부분 수정: `"<섹션> 수정해줘"` (수정 → 재검증 → 같은 Draft PR 브랜치에 푸시)
     - 후보 교체: `"2번 후보로 올려줘"` (차선 번들로 Draft PR 생성)

---

## Mounted Repositories & Safety Boundaries

하나의 Antigravity Remote Agent 프로젝트에 동일 소유자(`GooDongWoo`)의 3개 레포를 마운트합니다:

- `tech-trend-blog-automator`: 스킬, 편집 정책, 결정적 Python CLI, `state/cloud_history.json`
- `<username>.github.io`: Jekyll `_posts/YYYY-MM-DD-<slug>.md` 대상 (Draft PR 전용, `main` 브랜치 보호)
- `<private-obsidian-vault>`: **STRICTLY READ-ONLY** (수정·커밋·푸시·색인 금지; Obsidian Git 충돌 방지 및 비공개 내용 누출 차단)

---

## Deterministic CLI Reference (`main.py`)

Python 레이어는 외부 LLM 호출 없이 수집·스냅샷·검증·포스트 생성·히스토리 기록만 결정적으로 처리합니다.

```bash
# 1. 최근 30일 Read-Only Vault 컨텍스트 + 기존 포스트/히스토리 요약
python main.py context [--vault PATH] [--blog-repo PATH] [--history PATH] [--days 30]

# 2. 외부 기술 트렌드 수집 및 중복 필터링 (GeekNews, GitHub, HN, Reddit, HF, arXiv)
python main.py collect [--limit-per-source 10] [--history PATH] [--blog-repo PATH]

# 3. 원문 HTML/README/PDF 스냅샷 수집 및 SHA-256 근거 패킷(packet.json) 생성
python main.py snapshot --url URL --title TITLE --question QUESTION --out DIR [--extra-url URL ...]

# 4. 정적 규칙·주장 매핑·수치·경험·독립 패러프레이즈(verdicts.json)·Vault 누출 검증
python main.py validate --bundle DIR [--vault PATH]

# 5. 검증 통과 번들을 Jekyll _posts/YYYY-MM-DD-<slug>.md로 출력 (재검증 포함)
python main.py prepare-post --bundle DIR --blog-repo PATH --slug SLUG [--vault PATH]

# 6. 실행 이력을 state/cloud_history.json에 기록
python main.py history-record [--history PATH] --date YYYY-MM-DD --title TITLE --url URL --slug SLUG \
  [--pr-url URL] [--pr-number INT] [--status draft_pr|skipped|rejected] [--candidates-json PATH]
```

---

## Quickstart (Local Offline Development & Tests)

로컬 개발 및 오프라인 검증에는 Python 3.11+만 필요하며, 외부 자격 증명이나 라이브 블로그/Vault 접근 없이 실행됩니다.

```bash
python -m venv .venv
.venv\Scripts\Activate.ps1   # Linux/macOS: source .venv/bin/activate
python -m pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
```

클라우드 자동화 구축 전체 절차는 [docs/cloud-automation-setup.md](docs/cloud-automation-setup.md)를 참고하세요.

---

## Repository Structure

```text
.agents/skills/blog-workflow/
  SKILL.md                        # Session 1 Orchestrator 플레이북
  references/
    scout-prompt.md               # Session 2 Topic Scout 프롬프트 계약
    writer-prompt.md              # Sessions 3–5 Research & Draft Writer 프롬프트 계약
    validator-prompt.md           # Session 6 Independent Validator 프롬프트 계약
docs/
  architecture.md                 # 6-세션 클라우드 아키텍처 및 상태 전이
  cloud-automation-setup.md       # Obsidian Git + Remote Agent + Cron + Branch Protection 가이드
src/
  collector/                      # GeekNews, GitHub, HN, Reddit, Hugging Face, arXiv 수집기
  research/                       # 원문 스냅샷 수집, 섹션 추출, SHA-256 패킷 생성
  editorial/                      # policy.md (v1.2), 근거 모델, 정적/그라운딩/누출 검증기
  ...                             # 클라우드 컨텍스트·포스트 준비·히스토리 기록 모듈
state/
  cloud_history.json              # 일일 실행 이력 및 중복 방지 원장
main.py                           # 6개 결정적 CLI 서브커맨드 진입점
tests/                            # 오프라인 fixture 기반 pytest 테스트 스위트
```
