# Extension of Smart Home: Internal & External Connectivity via A2A

**G01 | A2A-Lite** · 고라희, 신윤수, 홍예원

최종 기획(2026-11-29) 기준이다. 대표 시나리오의 이름·값·API는 [docs/evening-scenario.md](docs/evening-scenario.md)가 정한다.
발표 자료 [docs/presentation/presentation.pdf](docs/presentation/presentation.pdf)는 그 전 단계(2026-11-18)라 다른 곳이 있다
(슬라이드별 설명과 다른 점은 [docs/presentation/README.md](docs/presentation/README.md)).

---

## 1. Problem Statement

### 1.1 Single Hub bottleneck

- Amazon Alexa 같은 대부분의 플랫폼은 스마트홈 작업 전체를 **허브 기기 하나**에서 처리한다.
  작업에는 AI 추론, IoT 제어, API 호출, 에이전트 워크플로가 모두 포함된다.
- 집이 커지거나 더 높은 성능이 필요하면 허브에 더 많은 하드웨어가 필요하다. 허브가 비싸지고 시스템 전체의 병목이 된다.

→ **일을 나눠 맡을 에이전트가 필요하다.**

### 1.2 Lack of External Connectivity

- 최근 AI 에이전트 도구(OpenClaw, Codex 등)는 Skill, MCP, API로 연결 범위를 계속 넓히고 있다.
- 반면 스마트홈 에이전트는 집 안 기기에만 집중한다. 운동·식단·건강 관리 앱, 캘린더 같은 집 밖 서비스와 다른 AI 에이전트와 연결되지 않는다.

→ **집 밖과의 연결(External Connection)이 필요하다.**

---

## 2. Background: A2A Protocol

### 2.1 A2A란

- A2A(Agent2Agent)는 Google이 공개한 개방형 프로토콜로, AI 에이전트끼리 대화하고 협업하게 한다.
- 서로 다른 회사나 프레임워크로 만든 에이전트도 같은 방식으로 작업(Task)을 주고받는다.
- 각 에이전트는 **Agent Card**로 다른 에이전트를 찾고 대화한다.

### 2.2 에이전트가 협업하는 방식

- **Agent Card:** 에이전트의 "명함". 이름, 설명, 주소(`supportedInterfaces`), capabilities, skills를 담는다.
- Client 에이전트는 Agent Card를 읽어 알맞은 Remote 에이전트를 고르고 작업을 보낸다.
- 에이전트들은 JSON-RPC로 상태 업데이트와 결과(Artifact)를 주고받는다. 오래 걸리는 작업은 Task를 조회해 진행 상황을 받는다.
  사람의 결정을 기다리는 작업은 Task의 `TASK_STATE_INPUT_REQUIRED`로 멈춰 있다가 이어진다.

이 프로젝트는 **A2A v1.0**만 사용한다(`SendMessage`, `GetTask`, `TASK_STATE_*`).

---

## 3. Solution

집에는 기기를 맡는 **LG Home Agent** 하나가 있고, 판단은 집 밖의 여러 에이전트가 자기 분야별로 나눠 맡는다.
에이전트들은 A2A로 결론만 주고받고, 기기는 LG Home Agent에게 부탁한다. 에이전트를 만들고 설치하는 곳은 **Agent Cloud**
(Agent Studio + Agent Hub)다.

```
 Home (AWS: home service)                External (AWS)
+-------------------------------+        +--------------------------------------------+
| LG Home Agent (root)          |  A2A   | workout, diet, health (Python a2a-sdk)     |
|   owner of all 11 devices     |<------>|   each keeps one person's own records      |
|   living_room 7, bedroom 4    |        | open-source A2A agents (inference-gateway) |
|   sleep policy for everyone   |        | agents made in Studio (cloud runtime)      |
+---------------+---------------+        +---------------------+----------------------+
                | device commands (own token)                  | register, connect, grants,
                v                                              v inbox, scenario
        Device Gateway (virtual home)           Agent Cloud = Agent Studio + Agent Hub (RDS)
                                                used by people: Agent Cloud (web), smart home app (phone)
```

### 3.1 Internal: LG Home Agent

- 집에는 중앙 에이전트 하나, **LG Home Agent**(id `root`)가 있다. 거실(living_room) 7개, 침실(bedroom) 4개, 모두 11개 기기의
  **유일한 주인**이다. 다른 에이전트는 기기를 직접 움직이지 않고 LG Home Agent에게 `device.control`로 부탁한다.
- 다른 에이전트의 요청은 LLM이 아니라 코드가 처리한다: 사람이 Hub에서 승인한 권한(`request:<기기>`), 값 형식, 정책을 확인한 뒤 실행한다.
- 정책은 누가 요청하든 적용된다. 예: 침실이 수면 모드이면 거실 안내 방송과 음악을 바꾸는 요청을 `SAFETY_POLICY`로 거절한다.
- 기기는 가상 집(Device Gateway)에 있고, Gateway가 명령한 에이전트가 정말 그 기기의 주인인지 한 번 더 확인한다.
- **향후 계획:** 방마다 에이전트를 두는 분산 구성(방 에이전트)과 집 가상화.

### 3.2 External: 집 밖 에이전트와 연결

- **클라우드 에이전트:** 운동(`workout`)·식단(`diet`)·건강(`health`) 에이전트는 집과 다른 프레임워크(Python `a2a-sdk`)로 만들어
  클라우드에서 돈다. 각자 가상의 사람 한 명의 기록(식사, 혈당·심박·수면·스트레스, 인바디·운동 기록)을 갖고, 다른 에이전트에게는
  결론 라벨(`carb_heavy`, `rising_fast`, `caution` …)만 알린다. 원본 기록은 그 사람만 Hub를 통해 읽고 쓴다(`records.read`·`records.write`).
- **기존 에이전트:** 공개된 오픈소스 A2A v1.0 에이전트(github.com/inference-gateway의 google-calendar(mock 모드)·n8n·documentation·mock,
  선택으로 browser)를 고치지 않고 띄워 Hub 카탈로그에 올린다. 사람이 권한을 승인하고 설치한 뒤 대화한다.
- **사람의 결정:** 에이전트의 추천(운동 계획 변경, 호흡 가이드)은 제안으로 폰 앱 대화 탭에 온다. 사람이 수락해야 기기가 움직인다.
- 일정 제목, 식사 내용, 혈당 수치 같은 원본 개인정보는 에이전트 사이로 보내지 않는다.

### 3.3 Agent Studio & Agent Hub (Agent Cloud)

#### How to make Agents? — Agent Studio

- 사용자가 평범한 말로 에이전트를 만든다. 예: *"밤 10시 반에 침실 조명 꺼 줘"*(루틴), *"식후 걷기를 같이 해 주는 운동 코치 만들어 줘"*(대화형).
- LLM은 정해진 양식의 빈칸만 채우고, 기기 id·권한·도구는 코드가 정한다. 안전 검사(하네스)를 통과하고 사람이 승인해야 등록된다.
- Studio 에이전트는 기기를 소유하지 않는다. 설치할 때 승인받은 `request:<기기>`만 LG Home Agent에게 부탁한다.
  일정을 보는 비서에는 Google 계정 연결(실제 OAuth)과 읽기 전용 캘린더 도구가 붙는다.

#### How to serve Agents? — Agent Hub

| 구성 | 역할 |
|---|---|
| API | 계정(회원가입·로그인), 에이전트 등록(Studio, Agent Card URL), 검색, 연결(설치)과 에이전트별 토큰, 권한, 기기 주인 |
| Agent Information Registry (RDS) | 에이전트 정보를 PostgreSQL(AWS RDS)에 저장한다 |
| Running Agents | Studio로 만든 에이전트는 승인하면 AWS의 실행기(runtime)에 올라가 공개 주소 `<CLOUD_URL>/agents/<id>`와 Agent Card를 갖는다. "추가"를 누르면 바로 일한다. LLM은 모든 에이전트가 Claude Haiku(OpenRouter)다 |
| Share & Install | 공개(publish), 검색(search), 별, 설치(install). 설치할 때 필요한 설정(텍스트·비밀 값·Google 로그인)을 받는다 |
| 대화함·시나리오 | 에이전트의 알림과 제안(`user.proposal`)을 사람에게 보여 주고, 수락·거절을 `user.decision`으로 돌려준다. 저녁 시나리오를 장면별로 진행한다 |

Hub에 연결된 에이전트는 집의 **LG Home Agent**에 A2A로 작업을 보내고(tasks ↓) 결과를 받는다(results ↑).

---

## 4. 시나리오: 운동·식단·건강 에이전트의 저녁 협업

가상의 예시다. 제2형 당뇨로 식단과 운동을 관리하는 직장인이 19:10에 라면과 김밥으로 늦은 저녁을 먹는다.
오늘 운동 계획은 하체 근력 40분이다. 어느 에이전트도 전체 상황을 혼자 알지 못한다.

| 시각 | 이끄는 에이전트 | 일어나는 일 | 집(LG Home Agent) |
|---|---|---|---|
| 19:30 | 식단 | 식사가 탄수화물 위주(`carb_heavy`)라고 건강·운동에 알린다. 건강은 혈당이 빠르게 오를 수 있다(`rising_fast`)고 답한다 | 거실 안내 방송: 식사 후 주의 |
| 19:35 | 운동 | 건강에 몸 상태(`caution`), 식단에 식사 후 시간(25분)을 묻고, 하체 근력 대신 식후 걷기 20분 + 스트레칭 10분을 **제안**한다 | — (폰에서 수락을 기다림) |
| 수락 후 | 운동 | 제안 Task가 이어진다 | 거실 TV 걷기 영상, 조명 환하게, 경쾌한 음악 |
| 20:00 | 건강 | 심박이 목표보다 높다(`above_target`)고 운동에 알린다 | 영상 조금 느리게, 음악 적당한 빠르기 |
| 20:10 | 운동 | 걷기가 끝나 스트레칭으로 넘어간다 | 스트레칭 영상, 조명 부드럽게 |
| 21:30 | 건강 | 스트레스가 높다(`high`) → 호흡 가이드를 **제안**한다 | 수락하면 간접 조명, 잔잔한 음악, 호흡 영상 |
| 22:30 | 건강 | 취침 준비 | 침실 조명 끄기, 에어컨 26°C, 수면 모드 켜기 |
| 다음 날 07:00 | 식단, 운동 | 식단이 아침 안내 방송을 시도하지만 수면 모드라 **`SAFETY_POLICY`로 거절**되어 대화 메시지로 보낸다. 운동은 07:00 하체 근력 30분을 알린다 | 안내 방송 거절 |

**협업 규칙:** 각자 자기 분야를 책임지고 모르는 건 가진 쪽에 묻는다. 몸 상태 경고가 운동 계획보다 우선한다. 추천을 받을지는
사람이 고른다. 원본 기록 대신 결론만 오간다. 치료 결정은 의료진이 한다. 판단은 정해진 규칙이고, 사람에게 보일 문장만
Claude Haiku가 결론 라벨로부터 만든다.

시연에서는 큰 화면(Agent Cloud `/scenario`)으로 장면을 넘기고, 관람객이 자기 폰의 스마트홈 앱 대화 탭에서 제안을 수락한다.

---

## 5. 구현 범위

### 5.1 레포의 구성 요소

| 기획 | 레포 | 상태 |
|---|---|---|
| LG Home Agent (집의 중앙 에이전트) | `agents/internal/root` (프로필, 역할 지침 `AGENTS.md`) + `agents/home-a2a-plugin`(권한·소유권·정책) + `agents/runner`(가벼운 Node 프로세스 하나, 기본). OpenClaw는 선택(`AGENT_RUNTIME=openclaw`) | 구현 |
| 기기 소유권, 정책, 허용 필드만 공유 | `spec/home-a2a.md` (Home A2A 메시지), 플러그인 `core.ts` | 구현 |
| 가상 스마트홈 기기 | `services/gateway`: Device Gateway가 가상 집의 기기 11개(`services/config/devices.yaml`)를 들고, 기기 주인을 다시 확인 | 구현 |
| 클라우드 에이전트 (운동·식단·건강) | `partners/`: Python `a2a-sdk` 1.2.2, 정해진 규칙으로 판단, 기록은 `partners/data/<agent>/`의 CSV·JSON, 카드 스킬 `<agent>.records.read`·`records.write` | 구현 |
| 사람에게 제안하고 수락 받기 | Hub 대화함(`services/agenthub/inbox.py`), 폰 앱 대화 탭, spec 5절(`user.proposal`·`user.decision`) | 구현 |
| 기존 A2A 에이전트 | inference-gateway 오픈소스 에이전트를 이미지 그대로(compose 서비스, AWS `ecosystem` 서비스), `scripts/demo_seed.sh`가 카탈로그에 공유 | 구현 |
| Agent Studio | `services/studio`: 자연어 → 슬롯 폼(LangChain, OpenRouter) → 루틴·대화형 에이전트 → 도구 잠금 검사 → 사용자 승인 → Hub 등록 | 만들기 구현, 지우기는 Hub에서, 고치기 없음 |
| Agent Hub | `services/agenthub`: Registry(PostgreSQL), Agent Card로 등록, 검색, 연결(설치)과 에이전트별 토큰, 설정·Google 로그인, 기기 주인 한 명 규칙, 감사 로그, 저녁 시나리오 실행기 | 구현 (한 집 기준) |
| Running Agents | `agents/runner`의 cloud 모드(AWS `runtime` 서비스): Studio 에이전트마다 공개 주소와 Agent Card, 연결하면 일하고 해제하면 멈춘다 | 구현 |
| 화면 | `web/` (shadcn/ui 모노레포): Agent Cloud(`apps/cloud`: 로그인, 둘러보기, 내 에이전트, Studio, 시나리오)와 스마트홈 앱(`apps/home`: 대화, 공간·기기, 외부 연결). 각각 Vercel 프로젝트 | 구현 |
| 에이전트별 SLM | 하지 않는다. 모든 LLM은 Claude Haiku(OpenRouter `anthropic/claude-haiku-5.5`). `training/` EXAONE SFT/DPO 실험은 기록으로 남김 ([docs/dpo-experiment.md](docs/dpo-experiment.md)) | Haiku로 대체 |
| Share & Install | `services/agenthub`: 계정, 공유(`POST /agents/{id}/share`), 카탈로그 검색(`GET /agents?shared=true`), 별, 설치(연결). 시연 계정 `lg01`~`lg10` | 구현 (사용자들이 한 집을 같이 씀) |
| 클라우드 배포 | `infra/aws/`: ECS Fargate(core, home, partners, ecosystem, runtime), RDS PostgreSQL 16, CloudFront만 공개. 화면은 Vercel | 구현 |
| 방 에이전트, 집 가상화 | — | 향후 계획 |

### 5.2 기술 스택

| 영역 | 기술 |
|---|---|
| Agent Communication | A2A Protocol v1.0, Home A2A 메시지 |
| Agents | 집: TypeScript 플러그인 + runner(Node 24), OpenClaw는 선택. 클라우드: Python `a2a-sdk` 1.2.2 |
| LLM | Claude Haiku (OpenRouter) |
| Backend | Python, FastAPI, Pydantic v2 |
| Agent 생성 | LangChain structured output, OpenRouter |
| Storage | PostgreSQL (Hub·Studio·Collector; AWS RDS, 로컬 Docker), 테스트는 SQLite |
| Devices | Device Gateway의 가상 기기 (HA REST와 같은 모양) |
| Frontend | Next.js 16, shadcn/ui (Agent Cloud, 스마트홈 앱) |
| Testing | pytest, vitest, `node --test`, `scripts/scenario.sh`, `scripts/test_hub_studio.sh`, `infra/aws/smoke.sh` |
| Deployment | AWS (ECS Fargate ARM64, RDS, CloudFront, ap-northeast-2), Vercel. 개발용 Docker Compose (`docker-compose.yml`) |

### 5.3 검증 항목

- LG Home Agent만 기기를 움직이고, 다른 에이전트는 승인받은 기기만 부탁할 수 있는가?
- 안전 정책(수면 모드)에 어긋나는 요청을 누가 보내든 거절하는가?
- 에이전트끼리 결론 필드만 주고받고, 원본 기록은 그 사람에게만 가는가(다른 에이전트는 `FIELD_NOT_ALLOWED`)?
- 제안이 사람의 수락·거절을 기다리고, 수락한 뒤에만 기기가 움직이는가?
- 다른 프레임워크(Python `a2a-sdk`)의 에이전트와 기존 오픈소스 A2A 에이전트가 표준 카드만으로 등록·연결되는가?
- Studio가 자연어 요청으로 만든 에이전트가 권한 잠금 검사를 통과해야만 등록되고, 클라우드에서 공개 주소로 동작하는가?

---

## 6. 기대 효과

| 기존 스마트홈 | 제안 시스템 |
|---|---|
| 허브 하나가 모든 판단을 처리 (병목) | 운동·식단·건강 판단은 각자의 에이전트가 맡고, 집은 기기만 맡는다 |
| 집 안 기기에만 집중 | 집 밖 에이전트·기존 A2A 에이전트와 A2A로 연결 |
| 에이전트를 만들려면 개발 지식 필요 | Agent Studio에서 평범한 말로 생성, 클라우드에 바로 배포 |
| 플랫폼마다 따로 연동 | Agent Hub에서 공유·검색·설치, Agent Card로 표준 연결 |
| 원본 데이터가 한곳에 모임 | 원본 기록은 각 에이전트에 남고 결론만 오간다 |
| 중앙 판단 오류가 집 전체에 영향 | 기기마다 주인 하나, 정책은 누가 요청하든 적용, 추천은 사람이 수락 |

**Internal + External → Better proactive execution.** 집 밖 에이전트의 맥락을 모아, 사용자가 말하기 전에 집이 먼저 알맞게
움직이게 하는 것이 최종 목표다.
