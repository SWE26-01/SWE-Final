# 실행 가이드

배포부터 시연까지의 순서. 시연은 AWS(백엔드 전부: Hub·Studio·Collector, LG Home Agent와 가상 집, 클라우드 에이전트,
기존 A2A 에이전트, Studio 에이전트 실행기)와 Vercel(화면 두 개)에서 돌고, 노트북에서는 아무것도 띄우지 않는다.
루트 `docker-compose.yml`은 같은 구성을 로컬에서 띄우는 개발용이다(6장).

## 1. 필요한 것

- **시연만 할 때:** 브라우저와 폰. 체험 계정(`lg01`~`lg10`)은 3장에서 만든다.
- **배포할 때:** AWS CLI v2(배포 사용자 프로필), Docker(buildx), python3, git, Node(`npx vercel@latest`), `curl`, `jq`.
  자세한 권한·프로필은 [infra/aws/README.md](../infra/aws/README.md) 1장.
- **로컬 개발:** Docker(Docker Desktop 등, `docker compose` v2), `curl`, `jq`, `openssl`, `perl`(macOS 기본 + `brew install jq`).
  `scripts/scenario.sh`를 돌리려면 Python 3.11+.
- OpenRouter API 키(모든 LLM: LG Home Agent의 대화, Studio의 양식 채우기, 클라우드 에이전트의 문장. 없으면 A2A 규칙과
  `STUDIO_LLM=rules`, `PARTNER_LLM=off`만 된다).

## 2. 최초 설정 (1회)

```bash
scripts/setup.sh            # .env를 만들고 토큰을 랜덤 값으로 채운다. 다시 실행해도 안전(빠진 키만 추가)
```
그다음 `.env`에 **`OPENROUTER_API_KEY`** 를 직접 넣는다. 비밀 값은 루트 `.env`에만 있고, AWS에는 `infra/aws/20_secrets.sh`가
SSM으로 올린다. 문서·채팅·커밋에 값을 쓰지 않는다.
- 모델: 에이전트 `AGENT_MODEL`(기본 `openrouter/anthropic/claude-haiku-5.5`, tool calling을 지원해야 하고 `openrouter/auto`는 피한다),
  Studio `STUDIO_MODEL`, 클라우드 에이전트 `PARTNER_LLM_MODEL`. 모두 Claude Haiku다.
- 선택: `HUB_SIGNUP_CODE`(회원가입 코드), `GOOGLE_OAUTH_CLIENT_ID`·`GOOGLE_OAUTH_CLIENT_SECRET`·`GOOGLE_OAUTH_REDIRECT_URI`
  (Google 계정 연결, [evening-scenario.md](evening-scenario.md) 7장), `DEMO_PASSWORD`(비우면 `demo_seed.sh`가 만들어 `.env`에 저장).
- `CLOUD_URL`은 AWS 배포 뒤에 채운다(3장).

## 3. 배포 (AWS → Vercel → 시연 준비)

지금 배포된 주소:

| 이름 | 주소 |
|---|---|
| Agent Cloud (Vercel 프로젝트 `swe-agent-cloud`) | https://swe-agent-cloud.vercel.app |
| 스마트홈 앱 (Vercel 프로젝트 `swe-phone-app`) | https://swe-phone-app.vercel.app/home |
| 백엔드 `CLOUD_URL` (CloudFront) | https://d1b0evfqbd03o4.cloudfront.net |

백엔드는 CloudFront로만 공개된다: `/hub`, `/studio`, `/collector`, `/gateway`(`GET /devices`만), `/agents/*`(Studio 에이전트의 카드와
A2A)이고 나머지는 404다. 화면은 이 주소를 자기 서버 쪽 프록시로만 부른다.

1. **AWS** ([infra/aws/README.md](../infra/aws/README.md) 2장): 처음이면 순서대로
   `00_bootstrap.sh`(루트 1회) → `10_network.sh` → `20_secrets.sh` → `30_data.sh` → `40_registry.sh` → `50_cluster.sh` →
   `60_edge.sh` → `build_push.sh` → `deploy.sh` → `smoke.sh`. 이미 만들어 두었다면:
   ```bash
   export AWS_PROFILE=sw26a2a
   infra/aws/start.sh                         # stop.sh로 멈춰 둔 것을 다시 켠다 (RDS → 서비스마다 작업 1개)
   infra/aws/build_push.sh && infra/aws/deploy.sh [서비스...]   # 코드를 바꿨을 때 (core, home, partners, ecosystem, runtime)
   infra/aws/smoke.sh                         # CloudFront로만 확인
   ```
   `.env`를 바꿨으면 `20_secrets.sh` 후 `deploy.sh`. CloudFront 주소는 `60_edge.sh`가 출력하고 SSM `/swe/edge/cloud_url`에 있다.
   그 값을 `.env`의 `CLOUD_URL`에 넣는다.
2. **Vercel** ([web/README.md](../web/README.md) "Vercel 배포"): `web/`에서 프로젝트마다 환경 변수(`HUB_URL` = `<CLOUD_URL>/hub`,
   `STUDIO_URL`, `COLLECTOR_URL`, `GATEWAY_URL`, `DASHBOARD_TOKEN`, `SESSION_COOKIE_SECURE=true`, `CLOUD_APP_URL`, `HOME_APP_URL`,
   Agent Cloud에는 쓸 때만 `GOOGLE_OAUTH_REDIRECT_URI`)를 넣고 배포한다. 순서는 폰 앱 → Agent Cloud.
   ```bash
   cd web
   npx vercel@latest deploy --prod --project swe-phone-app
   npx vercel@latest deploy --prod --project swe-agent-cloud
   ```
   Vercel 환경 변수는 다음 배포부터 적용된다.
3. **시연 준비:**
   ```bash
   scripts/demo_seed.sh --base https://d1b0evfqbd03o4.cloudfront.net/hub   # = <CLOUD_URL>/hub
   ```
   체험 계정 `lg01`~`lg10`(비밀번호는 `.env`의 `DEMO_PASSWORD`)을 만들고, 운동·식단·건강 에이전트를 카드로 등록해 요청하는 권한
   전부로 연결하고(Hub가 토큰을 에이전트에 직접 전달), 기존 A2A 에이전트(google-calendar, n8n, documentation, mock)를 등록해
   모든 계정의 카탈로그에 공유한다. 다시 실행해도 안전하고, 연결됐지만 토큰을 잃은 에이전트는 다시 연결한다. 토큰은 출력하지 않는다.
4. **확인:** Agent Cloud `/scenario`의 "시작하기 전에"에서 운동·식단·건강 에이전트가 모두 "준비됐어요"이고, LG Home Agent 경고가 없으면 된다.

평소에는 `infra/aws/stop.sh`로 멈춰 둔다(서비스 0개, RDS 정지). RDS는 7일 뒤 스스로 다시 켜진다. 비용은 infra/aws/README.md 6장.

## 4. 시연 추천 순서

1. **큰 화면:** Agent Cloud(https://swe-agent-cloud.vercel.app)에 로그인하고 상단 **시나리오**(`/scenario`)를 연다.
   "처음으로"를 누르면 새 실행이 시작되고 각 에이전트가 자기가 바꾼 기기를 처음 값으로 되돌린다.
2. **관람객의 폰:** 스마트홈 앱(https://swe-phone-app.vercel.app/home)에 체험 계정으로 로그인하고 아래의 **대화** 탭을 연다.
   `?screen=chat&follow=1`을 붙이면 대화 화면이 열리고 새 제안을 따라간다. 시나리오 화면의 "폰 화면 열기"도 같은 곳이다.
3. **장면 넘기기:** "다음 장면"으로 하나씩, 또는 "전체 재생"으로 이어서 진행한다. 장면마다 요청이 지나간 경로(흐름 지도),
   기기 상태, 대화가 실제 기록 그대로 보인다.
   1. 19:30 늦은 저녁 식사: 식단 → 건강·운동에 결론만 공유, 거실 안내 방송(식사 후 주의).
   2. 19:35 운동 계획 조정: 운동 에이전트가 식후 걷기 20분 + 스트레칭 10분을 **제안**한다. 시나리오는 "폰에서 수락을 기다려요"로 멈춘다.
      관람객이 대화 탭에서 **수락**하면 19:50으로 이어져 거실 TV(걷기 영상)·조명(환하게)·음악(경쾌하게)이 켜진다.
      거절하면 아무 기기도 움직이지 않는다. 수락은 먼저 누른 사람 것이고, 나중 사람은 "이미 결정됨"(409)을 본다.
   3. 20:00 걷기 속도 조절, 20:10 스트레칭.
   4. 21:30 호흡 가이드: 건강 에이전트의 **제안**. 수락하면 간접 조명·잔잔한 음악·호흡 영상.
   5. 22:30 취침 준비: 침실 조명 끄기, 에어컨 26°C, 수면 모드 켜기.
   6. 다음 날 07:00: 식단 에이전트의 아침 안내 방송이 수면 모드 정책으로 **`SAFETY_POLICY` 거절**되고, 대화 메시지로 대신 온다.
4. **직접 써 보기 (폰):**
   - LG Home Agent와 대화: "거실 조명을 간접 조명으로 바꿔 줘". 수면 모드 중에 "거실 음악 틀어 줘"는 정책으로 거절된다.
   - 내 기록: 건강·식단·운동 에이전트와 대화에서 "내 혈당 기록 보여줘", "저녁에 라면이랑 김밥 먹었어". 원본 기록은 그 사람에게만
     보이고, 다른 에이전트에게는 결론만 간다([partners/README.md](../partners/README.md) "내 기록 읽기·쓰기").
   - 외부 연결 탭: 기존 A2A 에이전트(예: google-calendar, mock 모드)를 찾아 권한을 승인하고 설치한 뒤 대화한다.
5. **Studio (큰 화면):** Agent Cloud의 "+"(Studio)에 "밤 10시 반에 침실 조명 꺼 줘"를 쓴다. 요약·권한을 확인하고 승인하면
   공개 링크(`<CLOUD_URL>/agents/<id>`)와 Agent Card 주소가 나온다. "Hub에서 보기·추가" → 연결(권한 승인)하면 바로 일하고,
   에이전트 시트의 "루틴 지금 실행"으로 시각을 기다리지 않고 돌려 본다. Studio 에이전트도 기기는 LG Home Agent에게 부탁한다.
6. **공유와 설치:** 만든 에이전트를 공유하면 다른 체험 계정의 카탈로그(둘러보기)에 보이고, 별을 주고 설치할 수 있다.

## 5. 문제 해결

| 증상 | 원인 / 해결 |
|---|---|
| 시나리오 "시작하기 전에"에서 에이전트가 "연결했지만 토큰을 받지 못했어요" | `partners` 작업이 다시 시작되어 토큰을 잃었다(`ready: false`). `scripts/demo_seed.sh --base <CLOUD_URL>/hub`를 다시 실행하거나 연결을 해제하고 다시 연결한다 |
| "LG Home Agent 응답하지 않아요" | `home` 서비스가 멈췄다. `aws ecs describe-services --cluster swe --services home`, 로그 `aws logs tail /swe/home --since 10m` |
| 다음 장면이 409 `SCENARIO_BUSY` / `WAITING_FOR_USER` | 장면이 아직 진행 중이거나, 폰에서 제안의 수락·거절을 기다린다 |
| 수락이 410 `PROPOSAL_EXPIRED` / 409 `ALREADY_DECIDED` | 새 실행("처음으로")으로 만료됐거나 다른 사람이 먼저 결정했다 |
| 수락이 502 `AGENT_UNREACHABLE` | 에이전트에 닿지 않았다. 제안은 대기 상태로 남으니 에이전트가 돌아오면 다시 누른다 |
| CloudFront 403 / 502 / 503 / 504 | [infra/aws/README.md](../infra/aws/README.md) 8장. 503은 건강한 작업 없음, 502는 ALB 없음(`stop.sh --edge` 뒤 → `start.sh`), 504는 60초 오리진 타임아웃 |
| 화면에 `화면 서버에 토큰이 설정되지 않았어요` | 그 Vercel 프로젝트(로컬은 `.env`)에 `DASHBOARD_TOKEN`이 없다. 넣고 다시 `deploy --prod`(로컬은 `docker compose up -d cloud-web home-web`) |
| 화면이 계속 로그인 페이지로 돌아간다 | 세션이 끝났거나(7일) Hub DB가 바뀌었다. 다시 로그인한다. 앱마다 도메인이 달라서 로그인도 앱마다 따로다 |
| Studio 에이전트 카드가 안 보임 | runtime의 `PUBLIC_BASE_URL`이 CloudFront 주소인지, `<CLOUD_URL>/agents/<id>/.well-known/agent-card.json`이 200인지 |
| Studio가 `failed` | LLM 호출 실패. 키를 확인하거나 `STUDIO_LLM=rules` |
| 자연어 요청에 말로만 답하고 기기 변화가 없음 | 모델이 tool calling을 지원하지 않는다. `AGENT_MODEL`을 바꾼다 |
| 기기 명령이 모두 503 | Gateway가 Hub에 닿지 않는다. Hub가 주인을 정하므로 Hub 없이 명령하지 않는다 |
| 기기 상태를 처음으로 | 시나리오 "처음으로". 가상 집 전체를 처음 상태로 돌리려면 `infra/aws/deploy.sh home`(로컬은 `docker compose restart gateway`) |

## 6. 로컬 실행 (개발용)

```bash
scripts/setup.sh            # 2장과 같다
scripts/run_all.sh          # docker compose up -d --build 후 전부 뜰 때까지 기다리고 주소를 출력
scripts/demo_seed.sh        # 로컬 Hub(127.0.0.1:8400)에 체험 계정, 클라우드 에이전트 연결, 기존 A2A 에이전트 공유
```

| 이름 | 주소 | 내용 |
|---|---|---|
| cloud-web | http://127.0.0.1:3000 | Agent Cloud 화면 (`web/apps/cloud`) |
| home-web | http://127.0.0.1:3001/home | 스마트홈 앱 (`web/apps/home`). 127.0.0.1에서는 로그인을 Agent Cloud와 같이 쓴다 |
| hub · studio | http://127.0.0.1:8400/docs · http://127.0.0.1:8500/docs | Agent Hub API, Agent Studio API |
| gateway | http://127.0.0.1:8100/devices | 가상 집의 기기 상태 (`Authorization: Bearer $DASHBOARD_TOKEN`) |
| collector | http://127.0.0.1:8200/flows | 에이전트 통신 기록 (같은 토큰) |
| agents | 127.0.0.1:19040 | LG Home Agent (runner. 제어 API :18700은 Compose 안에서만) |
| workout · diet · health | 127.0.0.1:9101 · 9102 · 9103 | 클라우드 에이전트 (`partners/`) |
| google-calendar · n8n · documentation · mock | 127.0.0.1:8081 · 8082 · 8083 · 8084 | 기존 A2A 에이전트 (browser 8085는 `docker compose --profile extra up -d browser`) |

모든 포트는 127.0.0.1에만 열린다. 이벤트 로그는 `scripts/logs.sh`(다른 터미널), 에이전트 출력은 `docker compose logs -f agents`.
로컬 `.env`의 `HUB_PARTNER_HOSTS`는 `workout,diet,health`(compose 서비스 이름)다. 홈 에이전트를 OpenClaw로 돌리려면
`AGENT_RUNTIME=openclaw`(에이전트 하나에 약 1GB, `scripts/setup.sh --openclaw`).

**종료**: `docker compose down` (데이터까지 지우려면 `docker compose down -v`).

### 6.1 검증

```bash
scripts/scenario.sh                 # LLM 없이, 무료, 몇 초: 표준 a2a-sdk 클라이언트로 LG Home Agent에 직접 (scripts/setup.sh --local 필요)
scripts/scenario.sh --evening       # + 저녁 시나리오의 기기 요청을 대역 에이전트(demo_workout 등)로 보낸다. 끝나면 대역을 지운다
scripts/scenario.sh --llm           # + 자연어 요청 하나 (OpenRouter 과금)
python services/scripts/verify_integration.py --env-file .env    # Gateway·Collector 연동 (services 패키지가 설치된 Python으로)
scripts/test_hub_studio.sh [--local] # Hub·Studio HTTP 확인 (--local: uvicorn + SQLite, Docker·API 키 없이)
```

`scripts/scenario.sh`는 카드 상호운용(확장 없음), 모르는 토큰·권한 없는 요청의 `UNAUTHORIZED`, `--evening`에서는 장면별 요청과
수면 모드 중 아침 안내 방송의 `SAFETY_POLICY` 거절을 본다. `verify_integration.py`는 카드의 `device:` 태그와
`services/config/devices.yaml`, 남의 기기 명령 거절(403), Collector 이벤트를 본다. 단위 테스트는 7장.

```bash
scripts/say.sh root "거실 조명을 간접 조명으로 바꿔 줘"     # LG Home Agent에게 말하기 (OpenRouter 과금)
```

### 6.2 로컬 문제 해결

| 증상 | 원인 / 해결 |
|---|---|
| `run_all.sh`에서 `NOT UP` | 출력된 `docker compose logs <이름>`을 확인한다 |
| `Bind for 127.0.0.1:8100 failed: port is already allocated` | 예전에 띄운 컨테이너나 호스트 에이전트가 남아 있다. `docker ps`로 찾아 끈다 |
| 에이전트가 응답하지 않음 / OpenRouter 타임아웃 | `OPENROUTER_API_KEY`와 네트워크를 확인한다 |
| 에이전트 상태를 초기화하고 싶음 | `docker compose down` 후 `docker volume rm swe-final_agents-state` |

## 7. 개별 실행 (참고)

```bash
docker compose up -d --build <이름>                     # 하나만 다시 빌드·기동 (gateway, hub, agents, workout …)
scripts/run_agents.sh                                   # 호스트에서 홈 에이전트 실행 (setup.sh --local 필요, compose의 agents와 포트가 겹침)
set -a; . ./.env; set +a                                # probe 전에 토큰 로드
.venv/bin/python scripts/a2a_probe.py cards             # Agent Card 조회
.venv/bin/python scripts/a2a_probe.py send <대상> <보내는쪽> '<DataPart JSON>'
cd agents/home-a2a-plugin && pnpm test                  # 플러그인 단위 테스트
cd agents/runner && pnpm test                           # runner 단위 테스트 (저녁 타임라인 재생 포함)
cd services && pip install -e ".[dev]" && ruff check . && pytest   # services 검사 (CI와 같음)
cd partners && ruff check . && ruff format --check . && pytest      # partners 검사 (venv는 레포 밖에, partners/README.md)
cd web && npm test                                      # 화면 공통 코드
```
