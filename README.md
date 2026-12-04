# SWE-Final — Extension of Smart Home: Internal & External Connectivity via A2A

**한국어** | [English](README.en.md)

발표자료: https://canva.link/ytmyzap0nj2zmd7

**G01 | A2A-Lite** · 고라희, 신윤수, 홍예원 · 한양대 CSE406 소프트웨어공학 · LG전자 IC-PBL "Proactive Agentic Home"

집의 기기는 **LG Home Agent** 하나가 맡고, 운동·식단·건강 같은 판단은 집 밖의 AI 에이전트들이 자기 분야별로 나눠 맡는다.
에이전트끼리는 표준 프로토콜 **A2A**로 원본 기록 대신 결론만 주고받고, 기기가 필요하면 LG Home Agent에게 부탁한다.
새 에이전트는 **말로 만들고(Agent Studio) 우리 집에 설치한다(Agent Hub)**. 실제 기기 대신 가상 집에서 돌아가고,
시연은 AWS(백엔드 전부)와 Vercel(화면 두 개)에서 돈다. 로컬 Docker Compose는 개발용이다.

![전체 구조](docs/presentation/overview.png)

> 그림은 발표(2026-11-18 기획) 기준이라 지금 레포와 다른 곳이 많다. 방마다 에이전트를 두는 구성, Desktop·Google Search
> 에이전트, 에이전트별 SLM, 아침 커피 시나리오는 레포에 없다. 실제 구성은 [지금 레포에 있는 것](#지금-레포에-있는-것)을 본다.

## 왜 만들었나

- **허브 하나에 일이 몰린다.** Alexa 같은 플랫폼은 AI 추론, 기기 제어, API 호출을 허브 기기 하나가 모두 처리한다.
  집이 커지면 허브가 비싸지고 병목이 된다.
  → 판단은 분야별 에이전트가 나눠 맡고, 집의 에이전트는 기기만 맡는다.
- **집 밖과 끊겨 있다.** 스마트홈 에이전트는 집 안 기기만 본다. 방금 무엇을 먹었는지, 오늘 운동 계획이 무엇인지 모른다.
  → 집 밖 에이전트와 A2A로 연결하고, 필요한 에이전트는 말로 만들어 설치한다.

## 예시로 보기

### 1. 저녁 협업: 운동·식단·건강 에이전트

```mermaid
flowchart LR
  diet["식단 에이전트"] -->|"탄수화물 위주 식사 (결론만)"| health["건강 에이전트"]
  health -->|"몸 상태: 주의"| workout["운동 에이전트"]
  diet -->|"식사 후 25분"| workout
  workout -->|"제안: 식후 걷기 20분"| phone["폰 앱 대화 (사람이 수락)"]
  workout -->|"수락 후: 거실 TV·조명·음악 부탁"| root["LG Home Agent"]
  root -->|"자기 기기"| gw["Device Gateway (가상 집)"]
```

1. 19:30, 식단 에이전트가 늦은 저녁이 탄수화물 위주(`carb_heavy`)라고 건강·운동 에이전트에게 알린다. 식사 내용은 보내지 않는다.
2. 운동 에이전트가 건강 에이전트에게 몸 상태를, 식단 에이전트에게 식사 후 시간을 묻고, 하체 근력 대신 식후 걷기 20분과
   스트레칭 10분을 **제안**한다. 제안은 폰 앱의 대화 탭에 온다.
3. 사람이 수락하면 운동 에이전트가 LG Home Agent에게 거실 TV(걷기 영상)·조명·음악을 부탁한다. LG Home Agent는 사람이 Hub에서
   승인한 기기인지, 값과 정책이 맞는지 코드로 확인한 뒤 움직인다.
4. 다음 날 07:00, 침실이 수면 모드라 거실 안내 방송은 정책(`SAFETY_POLICY`)으로 거절되고, 식단 에이전트는 대화 메시지로 대신 알린다.

전체 타임라인(19:30 → 다음 날 07:00)은 [docs/evening-scenario.md](docs/evening-scenario.md)에 있다. Agent Cloud의 **시나리오**
화면에서 장면을 하나씩 넘기며, 요청이 지나간 경로와 기기 상태를 실제 기록 그대로 본다.

### 2. Studio로 만든 루틴

```mermaid
flowchart LR
  routine["침실 조명 루틴 (Studio로 만든 에이전트, AWS)"] -->|"22:30 침실 조명 꺼 줘"| root["LG Home Agent"]
  root -->|"승인된 기기만"| gw["Device Gateway: 침실 조명"]
```

1. Agent Cloud의 Studio(Hub의 "+")에 "밤 10시 반에 침실 조명 꺼 줘"라고 쓴다. Studio가 루틴 에이전트를 만들고,
   사람이 내용을 확인해 승인하면 Hub에 등록되고 AWS의 실행기에 올라가 공개 주소와 Agent Card를 갖는다.
2. Hub에서 "추가"(연결)를 누른다. 이때 사람이 "침실 조명 제어 요청" 권한을 승인하고, 그때부터 에이전트가 일한다.
3. 22:30에 루틴이 LG Home Agent에게 부탁한다. Studio 에이전트는 기기를 소유하지 않는다.

## 핵심 규칙

- **기기마다 주인 에이전트는 하나다.** 지금은 LG Home Agent가 11개 전부의 주인이다. 다른 에이전트는 사람이 승인한 기기만
  LG Home Agent에게 부탁한다.
- **정책은 누가 요청하든 적용된다.** 침실이 수면 모드이면 거실 안내 방송과 음악은 바꿀 수 없다.
- **결론만 오간다.** 식사 내용, 혈당·심박 수치, 일정 제목 같은 원본은 에이전트 밖으로 나가지 않는다. 원본 기록은 그 사람만
  Hub를 통해 읽고 쓴다(`records.read`·`records.write`). 다른 에이전트가 달라고 하면 `FIELD_NOT_ALLOWED`다.
- **추천을 받을지는 사람이 고른다.** 제안은 폰 앱 대화 탭에서 수락·거절한다.
- **LLM은 말을 다룰 뿐이다.** 권한·소유권·정책은 코드가 판단하고, Device Gateway가 주인을 다시 확인한다. 클라우드 에이전트의
  판단은 정해진 규칙이고, Claude Haiku는 사람에게 보일 문장만 만든다. Studio에서도 기기 id·권한·도구는 코드가 만들고
  (LLM은 정해진 양식의 빈칸만 채운다), 사람이 승인해야 등록된다.

## 용어

| 용어 | 뜻 | 레포 위치 |
|---|---|---|
| A2A | Google이 공개한 에이전트 간 통신 프로토콜. 이 레포는 v1.0만 쓴다 | — |
| Agent Card | 에이전트의 명함(JSON). 이름, 주소, 할 수 있는 일을 담는다. 공개 필드·요청할 기기는 `skills[].tags`로 알린다 | 각 에이전트의 `/.well-known/agent-card.json` |
| LG Home Agent | 집의 에이전트(id `root`). 기기 11개의 주인이고, 사람과 대화하며 다른 에이전트의 부탁을 받는다 | `agents/internal/root` |
| 클라우드 에이전트 | 운동(`workout`)·식단(`diet`)·건강(`health`). Python `a2a-sdk`로 만들고, 각자 가상 인물의 기록을 갖는다 | `partners/` |
| 기존 A2A 에이전트 | 공개된 오픈소스 A2A v1.0 에이전트(inference-gateway). 고치지 않고 띄워 카탈로그에 올린다 | `docker-compose.yml`, AWS `ecosystem` |
| runner | 집의 에이전트를 가벼운 Node 프로세스 하나로 돌리는 실행기. cloud 모드는 Studio 에이전트를 AWS에서 돌린다 | `agents/runner` |
| Home A2A 메시지 | A2A 메시지에 담는 스마트홈용 데이터 형식(`device.control`, `context.query`, `user.proposal` 등) | [spec/home-a2a.md](spec/home-a2a.md) |
| 제안 · 대화함 | 사람의 결정을 기다리는 추천(`TASK_STATE_INPUT_REQUIRED`)과 그것을 모아 보여 주는 Hub의 대화함 | `services/agenthub/inbox.py` |
| Agent Studio | 말로 에이전트를 만드는 서비스. 발표의 "Agentic Studio" | `services/studio` |
| Agent Hub | 계정, 에이전트 등록·검색·공유·연결(설치), 기기 주인, 대화함, 시나리오 실행기. 발표의 "Agentic Hub" | `services/agenthub` |
| Agent Cloud | Hub와 Studio를 쓰는 웹 화면(Hub의 "+"가 Studio로 간다) | `web/apps/cloud` |
| 스마트홈 앱 | 폰 화면: 에이전트와의 대화(제안 수락), 공간·기기, 외부 연결. 기기를 직접 켜고 끄지는 않는다 | `web/apps/home` |
| Device Gateway | 가상 집. 기기 상태를 들고 있고, 그 기기의 주인 에이전트가 보낸 명령만 받는다 | `services/gateway` |
| Event Collector | 에이전트들이 주고받은 요청을 모아, 요청 하나가 지나간 경로로 보여 준다 | `services/collector` |
| OpenClaw | 오픈소스 에이전트 런타임. 지금은 선택(`AGENT_RUNTIME=openclaw`)이고 기본은 runner다 | `scripts/oc.sh` |

## 지금 레포에 있는 것

### 에이전트

| 에이전트 | 화면 이름 | 하는 일 | 어디서 (포트) |
|---|---|---|---|
| `root` | LG Home Agent | 거실·침실 기기 11개의 주인. 수면 모드 정책 | AWS `home` 서비스, runner (19040) |
| `workout` | 운동 에이전트 | 인바디·운동 기록·오늘 계획 → `plan_today`, `session_state`. 운동 계획 제안 | AWS `partners` 서비스 (9101) |
| `diet` | 식단 에이전트 | 식사 기록 → `meal_balance`, `minutes_since_meal` | AWS `partners` 서비스 (9102) |
| `health` | 건강 에이전트 | 심박·수면·스트레스·혈당 → `glucose_trend`, `heart_rate_zone`, `body_state`, `stress`. 호흡 가이드 제안 | AWS `partners` 서비스 (9103) |
| google-calendar(mock), n8n, documentation, mock (+ browser) | 기존 A2A 에이전트 | 오픈소스 이미지 그대로. 카탈로그에서 설치하고 대화한다 | AWS `ecosystem` 서비스 (로컬 8081~8085) |

Studio가 만드는 에이전트는 두 종류다. 승인하면 AWS의 실행기(`runtime`)에 올라가고, Hub에서 추가하면 일한다.
- **루틴 에이전트**: 기기 없이 정한 시각에 LG Home Agent에게 기기 제어를 부탁한다. 예: 밤 10시 반에 침실 조명 끄기.
- **대화형 에이전트**: 기기 없이 대화만 한다. 예: 운동 코치. 일정을 보는 비서는 Google 계정 연결과 읽기 전용 캘린더 도구를 갖는다.

### 기획과 비교

| 기획(발표) | 지금 |
|---|---|
| 방마다 에이전트, 기기마다 주인 하나 | 기기마다 주인 하나는 됨. 집의 에이전트는 LG Home Agent 하나이고, 방 에이전트와 집 가상화는 향후 계획이다 |
| 집 밖 에이전트 연결 | 됨. 운동·식단·건강 클라우드 에이전트(다른 프레임워크: Python `a2a-sdk`)와 기존 오픈소스 A2A 에이전트. Desktop·Google Search 에이전트는 없다 |
| Studio로 만들기·고치기·지우기 | 만들기는 됨(루틴·대화형, 승인하면 AWS에 바로 배포). 지우기는 Hub에서 한다. 고치기는 없다 |
| Hub 공유·검색·설치 | 됨. 계정, 카탈로그, 별, 설치 수, 설치 설정(텍스트·비밀 값·Google 로그인). 집은 하나라 모든 계정이 같은 가상 집을 쓴다 |
| 아침 커피 시나리오 | 저녁 협업 시나리오로 바꿨다(2026-11-29) |
| 에이전트별 SLM | 안 한다. 모든 LLM이 Claude Haiku(OpenRouter)다. EXAONE 학습 실험은 [기록](docs/dpo-experiment.md)으로만 남겼다 |
| 클라우드 배포(AWS) | 됨. 백엔드 전부(집 포함)가 AWS ECS·RDS에서 돌고 CloudFront로만 공개된다. 화면은 Vercel([infra/aws/README.md](infra/aws/README.md)) |
| 실제 기기 | 없다. Device Gateway의 가상 기기 11개([devices.yaml](services/config/devices.yaml)) |

화면·API별로 되는 기능의 전체 목록은 [docs/FEATURES.md](docs/FEATURES.md)에 있다.

## 실행

### 시연 (AWS + Vercel)

노트북에서는 아무것도 띄우지 않는다.

| 이름 | 주소 |
|---|---|
| Agent Cloud (Hub·Studio·시나리오) | https://swe-agent-cloud.vercel.app |
| 스마트홈 앱 (폰) | https://swe-phone-app.vercel.app/home |
| 백엔드 (CloudFront) | https://d1b0evfqbd03o4.cloudfront.net (`/hub`, `/studio`, `/collector`, `/gateway`, `/agents/*`만, 나머지는 404) |

체험 계정은 `lg01`~`lg10`이다(`scripts/demo_seed.sh`가 만들고, 비밀번호는 `.env`의 `DEMO_PASSWORD`). 배포·시연 순서와 문제 해결은
[docs/RUN.md](docs/RUN.md), AWS는 [infra/aws/README.md](infra/aws/README.md), Vercel은 [web/README.md](web/README.md)에 있다.

### 로컬 (개발용)

Docker Desktop과 [OpenRouter](https://openrouter.ai) API 키가 필요하다. 나머지 도구는 [docs/RUN.md](docs/RUN.md#1-필요한-것)에 있다.

```bash
scripts/setup.sh       # 처음 한 번: .env를 만들고 토큰을 채운다. 그다음 .env에 OPENROUTER_API_KEY를 넣는다
scripts/run_all.sh     # docker compose up -d --build 후 전부 뜰 때까지 기다리고 주소를 출력한다
scripts/demo_seed.sh   # 체험 계정, 운동·식단·건강 에이전트 연결, 기존 A2A 에이전트 공유
```

| 이름 | 주소 |
|---|---|
| Agent Cloud (Hub·Studio·시나리오) | http://127.0.0.1:3000 |
| 스마트홈 앱 | http://127.0.0.1:3001/home |
| Agent Hub API · Studio API | http://127.0.0.1:8400/docs · http://127.0.0.1:8500/docs |
| Device Gateway · Event Collector | http://127.0.0.1:8100 · http://127.0.0.1:8200 (`DASHBOARD_TOKEN` 필요) |
| 운동·식단·건강 에이전트 | http://127.0.0.1:9101 · 9102 · 9103 |

```bash
scripts/say.sh root "거실 조명을 간접 조명으로 바꿔 줘"   # LG Home Agent에게 말하기 (OpenRouter 과금)
scripts/logs.sh                                         # 에이전트끼리 주고받는 메시지 보기
scripts/scenario.sh --evening                           # LLM 없이 규칙 검증 (scripts/setup.sh --local 필요)
scripts/test_hub_studio.sh                              # Hub·Studio HTTP 확인
docker compose down                                     # 끄기
```

## 레포 구조

```
SWE-Final/
├── agents/                 집의 에이전트 (TypeScript)
│   ├── home-a2a-plugin/    A2A 서버, 권한·소유권·정책 규칙 (core.ts, agent.ts, devices.ts)
│   ├── runner/             에이전트를 한 Node 프로세스로 돌리는 실행기 (home / cloud 모드)
│   ├── internal/root/      LG Home Agent의 프로필과 역할 지침
│   └── generated/          Studio가 만든 에이전트 (git에 올리지 않음)
├── partners/               클라우드 에이전트 운동·식단·건강 (Python a2a-sdk), 기록은 data/<agent>/
├── services/               Python 서비스 (FastAPI)
│   ├── gateway/            Device Gateway: 가상 집, 기기 주인 확인
│   ├── collector/          Event Collector: 요청 기록과 흐름
│   ├── agenthub/           Agent Hub: 계정, 등록·검색·공유·연결, 기기 주인, 대화함, 시나리오 (PostgreSQL)
│   ├── studio/             Agent Studio: 말 → 에이전트 (LangChain + OpenRouter), 안전 검사
│   └── config/             devices.yaml(가상 기기), agents.yaml(호출자), skills.yaml, scenarios/evening.yaml
├── web/                    화면 (Next.js + shadcn/ui): apps/cloud = Agent Cloud, apps/home = 스마트홈 앱
├── infra/aws/              AWS 배포 스크립트 (ECS, RDS, CloudFront)
├── spec/home-a2a.md        에이전트끼리 주고받는 메시지 형식
├── scripts/                설치·실행·검증·시연 준비 스크립트
├── training/               EXAONE 학습 실험 (기록)
├── docs/                   문서와 발표 자료
├── docker-compose.yml      로컬 전체 실행 (개발용)
└── plan.md                 기획서
```

## 더 읽을 문서

| 문서 | 내용 |
|---|---|
| [plan.md](plan.md) | 기획서(최종 기획 2026-11-29): 문제, 해결, 시나리오, 구현 범위 |
| [docs/evening-scenario.md](docs/evening-scenario.md) | 저녁 협업 시나리오의 기준: 에이전트, 기기, 타임라인, HTTP API, 설정 값 |
| [docs/presentation/](docs/presentation/README.md) | 발표 자료(PDF), 슬라이드별 설명, 슬라이드와 레포가 다른 점 |
| [docs/FEATURES.md](docs/FEATURES.md) | 화면·API별로 지금 되는 기능 |
| [docs/RUN.md](docs/RUN.md) | 배포, 시연 순서, 로컬 실행, 문제 해결 |
| [docs/HANDOFF.md](docs/HANDOFF.md) | 팀 인수인계: 정한 것과 그 이유 |
| [spec/home-a2a.md](spec/home-a2a.md) | 에이전트 메시지 명세 |
| [partners/README.md](partners/README.md) | 운동·식단·건강 에이전트 |
| [infra/aws/README.md](infra/aws/README.md), [web/README.md](web/README.md) | AWS 배포, 화면과 Vercel 배포 |
| [services/README.md](services/README.md), [docs/architecture-services.md](docs/architecture-services.md) | 서비스 API와 구조 |
| [docs/integration.md](docs/integration.md) | 에이전트와 Gateway·Collector 연동 |
| [docs/verification-report.md](docs/verification-report.md), [docs/performance.md](docs/performance.md), [docs/dpo-experiment.md](docs/dpo-experiment.md) | 지난 기록: 검증 결과(2026-10-18, Home Assistant를 쓰던 때), 응답 속도, EXAONE 학습 실험 |

## 기술 스택

| 영역 | 기술 |
|---|---|
| 에이전트 통신 | A2A v1.0 (JSON-RPC), Home A2A 메시지 |
| 에이전트 | 집: TypeScript 플러그인 + runner(Node 24), OpenClaw는 선택. 클라우드: Python `a2a-sdk` 1.2.2 |
| LLM | Claude Haiku (OpenRouter). 에이전트는 `AGENT_MODEL`, Studio는 `STUDIO_MODEL`, 클라우드 에이전트는 `PARTNER_LLM_MODEL`로 바꾼다 |
| 서비스 | Python, FastAPI, Pydantic v2, LangChain (Studio) |
| 저장소 | PostgreSQL (Hub·Studio·Collector; AWS는 RDS), 테스트는 SQLite |
| 화면 | Next.js 16, shadcn/ui, Tailwind 4 (Turborepo), Vercel |
| 배포·CI | AWS ECS Fargate·RDS·CloudFront (`infra/aws/`), Vercel, 로컬 Docker Compose, GitHub Actions |
| 테스트 | pytest, vitest, `node --test`, `scripts/scenario.sh`, `scripts/test_hub_studio.sh`, `infra/aws/smoke.sh` |

## 알려진 한계

- 집은 하나다. 계정은 여럿이지만 모든 계정이 같은 가상 집을 쓰고, 제안은 먼저 수락·거절한 사람의 것이다.
  회원가입은 약관·이메일 확인이 없는 데모 수준이다.
- 가상 기기 상태는 메모리에만 있다. AWS `home` 서비스(로컬은 `gateway`)가 다시 시작하면 기기가 처음 상태로 돌아간다.
  클라우드 에이전트가 다시 시작하면 Hub 토큰을 잃어(`ready: false`) 다시 연결해야 한다(`scripts/demo_seed.sh`가 다시 연결한다).
- LG Home Agent의 토큰은 `.env`(`AGENT_TOKEN_ROOT`)에 고정되어 있다(나머지 에이전트의 토큰은 Hub가 발급한다).
  서로 믿지 않는 에이전트끼리라면 쌍별 토큰이나 mTLS가 필요하다.
- CloudFront의 오리진 응답 시간은 기본 60초라 그보다 긴 대화는 504가 된다. CloudFront → ALB 구간은 HTTP다
  (자체 도메인·인증서가 없어서). 자세한 것은 [infra/aws/README.md](infra/aws/README.md).

## 레포 이력

SWE26-01의 A2A-agents(루트)와 a2a-agentic-home(`services/`)을 커밋 기록째 합친 레포다(2026-10-18).
2026-11-20에 Home Assistant와 예전 시뮬레이터를 지우고 Docker Compose 하나로 실행하도록 정리했다.
2026-11-29에 최종 기획에 맞춰 저녁 협업 시나리오 하나로 정리하고(LG Home Agent 하나, 클라우드 에이전트 3개), 백엔드 전부를 AWS로,
화면을 Vercel로 옮겼다.
