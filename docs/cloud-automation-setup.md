# Antigravity Cloud Automation 설정 가이드

이 문서는 로컬 PC, Telegram 봇, 로컬 Qdrant, 외부 LLM API 키 없이 **Google Antigravity Cloud Automations (Remote Agents)** 위에서 매일 `08:30 KST`에 6-세션 멀티에이전트 블로그 파이프라인을 실행하기 위한 실전 설정 가이드입니다.

---

## (a) Obsidian Git 비공개 레포 동기화 설정

Cloud Automation이 최근 30일 일기/관심사를 안전하게 참고하려면 Obsidian Vault가 비공개 GitHub 레포지토리로 동기화되어 있어야 합니다.

1. **비공개 GitHub 레포지토리 생성**
   - GitHub 계정(`GooDongWoo`) 아래 **Private** 레포지토리 생성 (예: `GooDongWoo/obsidian-vault`).
   - 동일 소유자(`GooDongWoo`)로 만들어야 하나의 Remote Agent 프로젝트에 3개 레포를 함께 마운트할 수 있습니다.
2. **로컬 Obsidian에 `Obsidian Git` 플러그인 설정**
   - `Settings → Community plugins → Browse`에서 **Obsidian Git** 설치 및 활성화.
   - 권장 설정:
     - **Auto backup interval**: `10`~`15`분
     - **Auto pull interval**: `10`분
     - **Pull before push**: 활성화
     - **Commit message**: `vault backup: {{date}}`
3. **충돌 방지용 `.gitignore` 추가** (Vault 루트):
   ```gitignore
   .obsidian/workspace.json
   .obsidian/workspace-mobile.json
   .obsidian/cache
   .trash/
   .DS_Store
   Thumbs.db
   ```
4. **Read-Only 운영 원칙**
   - Cloud Automation은 Vault 레포를 **절대 수정·커밋·푸시·색인하지 않습니다**.
   - 로컬 Obsidian Git이 단방향으로 push하고 클라우드 에이전트는 읽기만 수행하므로 Obsidian Git 머지 충돌이 구조적으로 발생하지 않습니다.

---

## (b) Antigravity Web 3-Repo Remote Agent 프로젝트 설정 및 환경 변수

Antigravity Web에서 하나의 **Remote Agent 프로젝트**에 동일 소유자(`GooDongWoo`)의 레포지토리 3개를 함께 마운트합니다.

### 1. 마운트할 3개 레포지토리

| 역할 | 레포지토리 예시 | 권한 / 용도 |
| --- | --- | --- |
| 자동화 컨트롤 플레인 (메인) | `GooDongWoo/tech-trend-blog-automator` | 스킬, `policy.md`, CLI(`main.py`), `state/cloud_history.json` 읽기/커밋/푸시 |
| 블로그 대상 레포 | `GooDongWoo/<username>.github.io` | `_posts/YYYY-MM-DD-<slug>.md` 생성, `draft/*` 브랜치 푸시, Draft PR 생성 |
| Obsidian Vault 레포 | `GooDongWoo/<private-obsidian-vault>` | **STRICTLY READ-ONLY** (최근 30일 컨텍스트 스캔 및 누출 검사 전용) |

### 2. 프로젝트 환경 변수

외부 `GEMINI_API_KEY`, `OPENAI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `QDRANT_RAG_URL`은 **더 이상 필요하지 않습니다**. Remote Agent 프로젝트 설정에 경로 변수만 지정합니다(실제 마운트 경로에 맞춰 조정).

```dotenv
OBSIDIAN_VAULT_PATH=/workspace/<private-obsidian-vault>
BLOG_REPO_PATH=/workspace/<username>.github.io
BLOG_BASE_URL=https://<username>.github.io
HISTORY_STATE_PATH=/workspace/tech-trend-blog-automator/state/cloud_history.json
```

### 3. `gh` CLI 권한 확인

Remote Agent 환경의 GitHub 연동 토큰이 아래 범위를 수행할 수 있어야 합니다:
- `GooDongWoo/tech-trend-blog-automator`: 읽기 + `state/cloud_history.json` 커밋/푸시
- `GooDongWoo/<username>.github.io`: 읽기 + `draft/*` 브랜치 푸시 + PR 목록 조회(`gh pr list`) + Draft PR 생성/머지(`gh pr create --draft`, `gh pr ready`, `gh pr merge`)
- `GooDongWoo/<private-obsidian-vault>`: 읽기 전용(Clone/Pull)
- 최근 30일 GitHub 활동 조회: `gh search prs --author=@me`, `gh api users/GooDongWoo/events`

---

## (c) Cloud Automation 생성 (`08:30 KST`, `Gemini 4 Neon (High)`)

Antigravity Web → **Automations** → **New Automation**에서 아래와 같이 생성합니다.

- **Name**: `Daily Tech Trend Blog Draft PR`
- **Project**: 위에서 구성한 3-Repo Remote Agent 프로젝트
- **Schedule (Cron)**:
  ```text
  CRON_TZ=Asia/Seoul 30 8 * * *
  ```
- **Model**: `Gemini 4 Neon (High)` (`Gemini Neon (High)`)

### 복사-붙여넣기용 Cloud Automation 프롬프트

```text
`.agents/skills/blog-workflow/SKILL.md`를 먼저 읽고 그 지침에 따라 오늘의 클라우드 네이티브 6-세션 기술 블로그 워크플로를 끝까지 실행해줘.

필수 준수 사항:
1. 모든 6개 세션(Orchestrator, Topic Scout, Research & Draft Writer 3개 병렬, Independent Validator)은 반드시 `Gemini Neon (High)` 모델로 실행한다.
2. 마운트된 비공개 Obsidian Vault 레포는 절대 읽기 전용(READ-ONLY)으로만 사용하고 수정·커밋·푸시·색인을 금지한다. 비공개 노트 내용을 초안이나 PR에 절대 노출하지 않는다.
3. 모든 초안 작성과 검증은 `src/editorial/policy.md` (`policy_version: 1.2`)와 `main.py` 결정적 CLI(`context`, `collect`, `snapshot`, `validate`, `prepare-post`, `history-record`)를 따른다.
4. 검증을 통과한 최종 1순위 후보가 있을 때만 블로그 레포에 `draft/YYYY-MM-DD-<slug>` 브랜치를 생성해 Draft PR을 열고, `tech-trend-blog-automator`의 `state/cloud_history.json`을 업데이트·커밋·푸시한다. 3개 후보 모두 통과하지 못하면 Draft PR을 열지 말고 차단 사유를 정직하게 보고한다.
5. 마지막 응답은 Antigravity 모바일에서 바로 읽고 판단할 수 있도록 Draft PR 링크, 출처 및 검증 요약, 한국어 본문 전문, 2·3순위 후보 요약, 그리고 후속 명령 안내(`발행해줘`, `<섹션> 수정해줘`, `2번 후보로 올려줘`)를 포함해 출력한다.
```

---

## (d) GitHub Branch Protection 설정 (`main` 브랜치 보호)

블로그 레포(`GooDongWoo/<username>.github.io`)에서 자동화 에이전트가 실수로 `main` 브랜치에 직접 push하거나 무승인 발행하는 것을 GitHub 플랫폼 차원에서 차단합니다.

1. 블로그 레포 → **Settings → Rules → Rulesets** (또는 **Branches → Add branch protection rule**) 이동.
2. 대상 브랜치 패턴: `main` (기본 배포 브랜치).
3. 권장 보호 규칙:
   - **Require a pull request before merging**: 활성화 (직접 `main` push 차단)
   - **Block force pushes**: 활성화
   - **Restrict deletions**: 활성화
   - *(선택)* **Require status checks to pass**: GitHub Pages / Jekyll 빌드 체크가 있다면 추가
4. 결과: Cloud Automation은 오직 `draft/YYYY-MM-DD-<slug>` 브랜치에 push하고 **Draft PR**만 생성할 수 있으며, 실제 발행은 사용자가 모바일 대화에서 `"발행해줘"`를 지시하거나 GitHub UI에서 직접 PR을 Ready & Merge할 때만 일어납니다.

---

## (e) 최초 수동 `Run Now` 테스트 체크리스트

자동화 등록 직후 스케줄을 기다리지 않고 **Run Now**로 1회 수동 실행하여 아래 항목을 순서대로 확인합니다.

- [ ] **3개 레포 마운트 및 CLI 동작 확인**: `python main.py context --days 30`과 `python main.py collect`가 정상 JSON을 반환하는가?
- [ ] **6-세션 멀티에이전트 실행 확인**: Orchestrator → Topic Scout → Writer ×3(병렬) → Independent Validator 순으로 호출되었는가?
- [ ] **모델 고정 확인**: 모든 서브에이전트가 `Gemini Neon (High)`로 실행되었는가?
- [ ] **Vault Read-Only 확인**: 실행 완료 후 Vault 레포의 `git status --short`가 비어 있고, Vault 원격 레포에 새 커밋이 0건인가?
- [ ] **개인정보/Vault 누출 차단 확인**: 생성된 한국어 초안과 PR 본문에 비공개 일기·노트 경로·개인 프로젝트 내용이 전혀 포함되지 않았는가?
- [ ] **Draft PR 생성 확인**: 블로그 레포에 `draft/YYYY-MM-DD-<slug>` 브랜치와 `[Draft]` 상태의 PR이 열렸고 `main` 브랜치에는 직접 커밋이 없는가?
- [ ] **히스토리 기록 확인**: `tech-trend-blog-automator`의 `state/cloud_history.json`에 이번 실행 기록(`draft_pr` 또는 `skipped`/`rejected`)이 커밋·푸시되었는가?
- [ ] **모바일 UX 및 후속 명령 확인**: Antigravity 모바일 앱에서 대화방을 열었을 때 Draft PR 링크 + 전문 + 후보 요약이 깔끔하게 보이며, 필요 시 `"이 부분 수정해줘"` / `"2번 후보로 올려줘"` / `"발행해줘"`가 같은 대화방에서 자연스럽게 이어지는가?
