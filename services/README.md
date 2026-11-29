# services — Device Gateway · Event Collector · Agent Hub · Studio

집의 에이전트(`../agents`의 LG Home Agent)와 클라우드 에이전트(`../partners`) 옆에서 네 가지를 맡는 Python 서비스.
로컬은 루트의 `docker compose up -d --build`가 전부 띄우고, 시연은 AWS ECS 서비스 `core`(Hub·Studio·Collector)와
`home`(runner + Gateway)로 돈다([../infra/aws/README.md](../infra/aws/README.md)).

- **Device Gateway** (`gateway/`): 가상 집. `config/devices.yaml`의 기기 11개(거실·침실) 상태를 직접 들고 있다(Home Assistant 없음).
  에이전트는 HA REST API와 같은 모양으로 자기 토큰을 들고 부르고, Gateway는 그 기기의 지금 주인(Hub `GET /ownership`)인지 확인한 뒤에만
  상태를 바꾼다. 대시보드에는 기기 상태를 WebSocket으로 보낸다. 상태는 메모리에 있어서 다시 시작하면 처음 상태(꺼짐, 첫 옵션,
  숫자는 `initial`)로 돌아간다.
- **Event Collector** (`collector/`): 모든 에이전트의 A2A 통신·실행·자동화 기록을 한곳에 모으고 대시보드에 실시간으로 보낸다.
  요청 하나의 흐름(`GET /flows`, 한 시나리오 실행은 `?prefix=<run>-`)으로 묶는다.
- **Agent Hub** (`agenthub/`): 계정, 에이전트 등록·검색·공유·별, 연결(권한 승인, 에이전트별 토큰)과 해제, 설치 설정과 Google 로그인,
  사람과 에이전트의 대화, 에이전트의 알림·제안을 모은 대화함, 저녁 시나리오 실행기. 기기마다 주인을 하나로 지킨다.
- **Agent Studio** (`studio/`): 자연어 요청을 템플릿의 빈칸 채우기로 바꿔 루틴·대화형 에이전트를 만든다(LangChain + OpenRouter).
  실행기는 runner(`../agents/runner`, `studio/runtime.py`)이고 파일은 `agent.json`·`AGENTS.md`다. 하네스가 위험한 명령과
  권한 밖 도구를 막고, 사용자가 승인하면 Hub에 등록한다(Hub가 실행기에 배포한다).

에이전트와 연결하는 방법: [../docs/integration.md](../docs/integration.md). 저녁 시나리오의 API: [../docs/evening-scenario.md](../docs/evening-scenario.md) 5장.

## 구조

| 폴더 | 내용 |
| --- | --- |
| `gateway/` | 가상 집(`home.py`), 주인 검사(`main.py`), 대시보드 WebSocket 메시지(`stream.py`) |
| `collector/` | 이벤트 저장(`store.py`: PostgreSQL/SQLite), 흐름(`flows.py`), 조회, 대시보드 WebSocket |
| `agenthub/` | 계정·로그인(`accounts.py`), 등록·카탈로그·공유·별·연결(`main.py`, `store.py`), Agent Card 읽기(`cards.py`), Hub 토큰 호출자(`callers.py`), 클라우드 에이전트에 토큰 전달(`partners.py`), 실행기 호출(`runtime_client.py`), 설치 설정(`settings.py`), Google 로그인(`oauth.py`), 대화(`chat.py`), 대화함(`inbox.py`), 시나리오 실행기(`scenario.py`), 시작할 때 설정과 맞추기(`reconcile.py`) |
| `studio/` | 빈칸 양식(`slots.py`), LLM 채우기(`filler.py`), 루틴·대화형 컴파일(`compile.py`), 하네스(`harness.py`), 실행기 선택(`runtime.py`), runner 파일 생성(`render.py`) |
| `common/` | 서비스들이 같이 쓰는 토큰 인증, Hub 확인(`hublink.py`), 클라우드 경계 허용 목록(`edge.py`), WebSocket 전달, DB 연결(`db.py`) |
| `homeconfig/` | `config/*.yaml` 로더와 검사 (토큰은 환경 변수에서 읽음) |
| `config/` | `agents.yaml`(호출자와 토큰 변수 이름, 플랫폼 에이전트는 `root`뿐), `devices.yaml`(가상 기기, 주인, 종류, 이름, 옵션), `skills.yaml`(Studio 기본 스킬. Marketplace는 없다), `scenarios/evening.yaml`(시나리오 타임라인) |
| `contracts/` | 대시보드가 받는 메시지 형식 (JSON Schema, 코드에서 생성) |
| `scripts/` | `verify_integration.py`(실행 중인 시스템 확인), `export_schemas.py` |

## 시작하기

```bash
docker compose up -d --build        # 루트에서: 서비스 4개 + PostgreSQL + 에이전트 + 클라우드 에이전트 + 화면

# 서비스만 따로 개발할 때
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
uvicorn gateway.main:build --factory --port 8100 --env-file ../.env
uvicorn collector.main:build --factory --port 8200 --env-file ../.env # collector.sqlite (Docker에서는 PostgreSQL)
uvicorn agenthub.main:build --factory --port 8400 --env-file ../.env # hub.sqlite (Docker에서는 PostgreSQL)
uvicorn studio.main:build --factory --port 8500 --env-file ../.env   # studio.sqlite, STUDIO_HUB_URL=http://127.0.0.1:8400
```

브라우저 화면이 프록시 없이 직접 읽게 하려면 `.env`에 `CORS_ORIGINS=http://localhost:3000`을 넣는다(GET만 허용).

`collector/events.py`, `collector/flows.py`, `gateway/stream.py`를 바꾸면 `python scripts/export_schemas.py`로 `contracts/`를 갱신한다.

### Agent Hub · Studio

루트의 `docker compose up -d --build`가 PostgreSQL(`postgres`, 데이터베이스 `hub`·`studio`·`collector`)과 함께 띄운다(AWS는 RDS).
DB는 없으면 시작할 때 만들고, 예전 볼륨의 테이블에는 새 컬럼을 더한다. Collector는 예전 SQLite 기록(`COLLECTOR_DB`)을 빈 DB에 한 번 옮긴다.
루트 `.env`에 `HOME_USER_TOKEN`(스크립트·테스트용 집 관리자), `STUDIO_TOKEN`(Studio가 Hub에 등록할 때), `RUNTIME_TOKEN`(실행기와 Hub 확인),
`POSTGRES_PASSWORD`, 저녁 시나리오의 `HUB_SECRET`·`SCENARIO_TOKEN`·`HUB_PARTNER_HOSTS`가 있어야 한다.
사람은 화면에서 회원가입·로그인한다(약관·이메일 확인 없는 데모, `HUB_SIGNUP_CODE`가 있으면 가입 코드 필요).
`../scripts/setup.sh`를 다시 돌리면 빠진 키를 넣고 값을 만든다. 시연 계정과 에이전트 준비는 `../scripts/demo_seed.sh`.

**HTTP로 한 번에 확인**: `../scripts/test_hub_studio.sh`(실행 중인 서비스) 또는 `../scripts/test_hub_studio.sh --local`
(uvicorn + SQLite, Docker·API 키 없이). 위험 명령 차단, 자연어 → 루틴·대화형(캘린더 요청이면 Google 로그인 설정)·기기 소유 거절,
승인·등록, 연결·설정·토큰·해제, 에이전트 활동 기록을 본다. 만든 것은 끝에 지운다.

| Studio (`:8500`) | 누가 | 하는 일 |
|---|---|---|
| `POST /drafts {request, space?}` | 사용자 (초안은 쓴 계정의 것: 다른 계정에는 404) | 요청 → 초안. `space`는 화면에서 고른 공간: LLM이 바꿀 수 없다. 시각과 켜기·끄기 기기가 있으면 루틴, 그 밖에는 대화형. 기기를 맡는 에이전트는 `unsupported`. 비서의 데이터(`calendar.read`, `calendar.write`, `gmail.read`)는 LLM이 정해진 목록에서 고르고 코드가 Google 로그인 범위와 도구로 바꾼다. 고를 것이 빠졌으면 LLM이 묻고(`clarify` + `options`, 예: 어떤 메일인지; Gmail만 연결), 연결할 수 없는 외부 서비스가 필요하면 그 이름을 말하는 `unsupported`. 초안의 `needs`는 필요한 로그인. 상태: `blocked`(입력 차단) · `clarify`(질문) · `unsupported` · `invalid`(수리 2회 후에도 실패) · `failed`(LLM 호출 실패) · `ready` |
| `POST /drafts/{id}/answer {answer}` | 사용자 | `clarify` 질문에 답하고 다시 만든다 |
| `POST /drafts/{id}/approve` | 사용자 | Hub에 `RUNTIME_PUBLIC_BASE_URL/agents/<id>`로 파일(`agent.json`·`AGENTS.md`)과 함께 등록하고(Hub가 실행기에 배포), `STUDIO_GENERATED_DIR`이 있으면 거기에도 쓴다. 응답에 `link`, `card_url`, `a2a_url` |
| `GET /drafts`, `GET /drafts/{id}` | 사용자·대시보드 | 요약(`summary`), 요청 권한, 생성 파일 미리보기 |
| `GET /drafts/{id}/files` | runtime 토큰 | 승인된 에이전트의 파일(실행기가 잃었을 때 Hub가 다시 받는다) |
| `POST /harness/check {text}` | 사용자·대시보드 | 입력 차단 규칙에 걸리는지 |
| `GET /templates` | 사용자·대시보드 | 템플릿 |

| Hub (`:8400`) | 누가 | 하는 일 |
|---|---|---|
| `POST /auth/signup {username, name, password, code?}`, `POST /auth/login` | 누구나 | 계정 만들기·로그인. 세션 토큰은 한 번만 주고 해시만 저장(7일) |
| `POST /auth/logout`, `GET /auth/me` | 세션 | 로그아웃, 이 토큰이 누구인지(Studio가 세션 확인에 씀) |
| `GET /agents?q=&shared=&mine=&sort=stars\|installs\|new&…` | 토큰·세션 | 검색과 카탈로그(`shared=true`). 계정에는 기본 에이전트(LG Home Agent), 자기 것, 공유된 것, 지금 연결된 것만 보인다 |
| `POST /agents/{id}/share {shared}`, `POST /agents/{id}/star {starred}` | 만든 계정 / 계정 | 카탈로그 공유·중지, 별 |
| `POST /agents` | Studio | Studio가 만든 에이전트 등록(`created_by`, 파일). 실행기에 `POST /deploy` |
| `POST /agents/discover {card_url, id?}` | 사용자 | 외부 에이전트를 Agent Card URL로 등록(A2A 1.0 확인). 카드의 `request:`·`context:` 태그가 권한 목록. 처음엔 등록한 계정만 본다 |
| `POST /agents/{id}/chat {message}`, `POST /agents/{id}/run` | 사용자 | 연결된 에이전트와 대화(LG Home Agent는 `HUB_HOME_RUNNER_URL`, Studio 에이전트는 실행기, 외부 에이전트는 A2A v1.0; 내용은 저장·로그하지 않음), 루틴 지금 실행 |
| `POST /connections {agent_id, permissions?, settings?}` | 사용자 | 설치: 보이는 에이전트를 승인한 권한으로 집에 연결. 다른 에이전트가 가진 기기면 409 `OWNERSHIP_CONFLICT`. 카드 호스트가 `HUB_PARTNER_HOSTS`면 토큰을 에이전트에 직접 전달(`launch: "handed_over"`), Studio 에이전트는 실행기가 바로 시작(`POST /launch`), 그 밖에는 새 토큰을 한 번만 보여 준다. 해시만 저장 |
| `PUT /connections/{id}/settings`, `POST /oauth/google/start\|callback`, `GET /connections/{id}/oauth/google/token` | 사용자 / 화면 서버 / 그 에이전트 | 설치 설정(비밀 값은 `HUB_SECRET`에서 만든 키로 암호화, `settings_status`만 보여 줌), Google 계정 연결, 에이전트가 짧은 access token 받기 |
| `DELETE /connections/{id}` | 사용자 | 해제: 토큰·권한·기기 소유가 바로 풀리고, Studio 에이전트는 멈추고, 클라우드 에이전트에는 `DELETE <base>/hub/connection` |
| `GET /inbox`, `POST /inbox`, `POST /inbox/{id}/accept\|decline` | 사용자 / 에이전트(Hub 토큰) / 사용자 | 대화함: 에이전트의 알림·제안을 올리고 보여 주고, 결정을 `user.decision`(Bearer `hub_key`)으로 돌려준다. 문장은 로그에 남기지 않는다 |
| `GET /scenarios/evening`, `POST /scenarios/evening/next\|play\|reset` | 사용자 | 저녁 시나리오 실행기(`config/scenarios/evening.yaml`): 클라우드 에이전트의 `/sim/*`만 부르고 기기는 명령하지 않는다 |
| `POST /tokens/verify {token}` | 에이전트·서비스 | Hub가 발급한 토큰이 지금 연결돼 있는지, 권한은 무엇인지 |
| `GET /ownership`, `GET /spaces` | 토큰 있는 누구나 | 기기별 지금 주인(연결 기준)과 `devices.yaml`의 주인 |
| `GET /runtime/peers`, `GET /runtime/acl/{agent}` | 토큰 있는 누구나 | 연결된 에이전트 주소, 누가 그 에이전트의 어떤 필드를 읽어도 되는지 |
| `GET /agents/{id}/activity` | 토큰 있는 누구나 | 그 에이전트의 Hub 기록(등록·연결·해제)과, Collector `GET /flows`에서 그 에이전트가 낀 요청 흐름 |
| `GET /audit` | 토큰 있는 누구나 | 등록·연결·해제 기록 전체(토큰 없음). CloudFront로는 닿지 않는다 |

**Studio 하네스**(`studio/harness.py`): ① 요청에 `rm -rf`, `sudo`, `curl … | sh`, 디스크 삭제, 프롬프트 인젝션 등이 있으면 LLM을
부르지 않고 `blocked`. ② LLM은 템플릿·공간·기기 종류를 목록(enum)에서 고르기만 하고, 기기 id·권한·설정·도구는 코드가 만든다.
③ 이름·설명·대화형 지침 같은 자유 문장도 같은 규칙과 한 줄·마크업 금지로 검사한다. ④ 만든 에이전트는 설정이 정해진 목록에서만 오고,
도구는 Google 로그인이 요청하는 범위의 도구뿐이다(일정 보기 `google_calendar_events`, `calendar.events`일 때만 일정 만들기 `google_calendar_create_event`, Gmail `gmail_messages`·`gmail_read`; `harness.check_agent`). ⑤ 사용자가 승인해야 등록된다.
문제가 나오면 LLM에게 돌려보내 최대 2번 다시 채우게 한다. LLM은 `STUDIO_LLM`(기본 LangChain + `OPENROUTER_API_KEY`,
`STUDIO_MODEL` 기본 `anthropic/claude-haiku-5.5`), `STUDIO_LLM=rules`는 키 없이 도는 키워드 채우기다.

**배포·연결·실행** (Docker와 AWS에서 기본으로 켜져 있음):
1. Studio가 승인한 에이전트를 등록하면 Hub가 실행기(`HUB_LAUNCHER_URL`: 로컬은 agents 컨테이너의 runner, AWS는 `runtime` 서비스의
   runner cloud 모드)에 `POST /deploy`로 파일을 올린다. 카드는 바로 열리지만 아직 일하지 않는다.
2. 사용자가 Hub에서 연결하면 Hub가 새 토큰, 설정, 연결 id를 `POST /launch`로 넘긴다. 실행기는 그 에이전트 상태 폴더에만 토큰을 둔다.
   Hub에는 해시만 남는다. 실행기가 에이전트를 잃었으면 Hub가 Studio `GET /drafts/{id}/files`로 파일을 받아 다시 올린다.
3. 플러그인과 클라우드 에이전트는 모르는 토큰을 Hub `POST /tokens/verify`로 확인하고, 상대 주소는 `GET /runtime/peers`, 공개 범위는
   `GET /runtime/acl/<자기>`로 정한다. LG Home Agent는 다른 에이전트의 기기 부탁을 사람이 승인한 `request:<entity>`로 확인한다.
4. Gateway(`GATEWAY_HUB_URL`)는 Hub 토큰을 확인하고, 기기의 주인을 `devices.yaml`이 아니라 지금 연결된 주인(`GET /ownership`)으로
   판단한다. Hub에 닿지 않으면 명령을 거절한다. Collector(`COLLECTOR_HUB_URL`)도 Hub 토큰의 이벤트를 받고 상태를 본다.
5. 연결을 해제하면 실행기가 멈추고(`DELETE /launch/<id>`, 카드는 남음), 에이전트를 삭제하면 `DELETE /deploy/<id>`. 몇 초(캐시) 안에
   그 토큰은 Gateway·다른 에이전트에서 거절된다.

Gateway·Collector와 Hub는 `runtime` 서비스 토큰(`RUNTIME_TOKEN`, `config/agents.yaml`)으로 서로 묻는다. 이 토큰으로는 에이전트를
등록할 수 없다. runner는 가벼운 Node 프로세스 하나라 Studio 에이전트를 더해도 메모리가 거의 늘지 않는다(OpenClaw를 쓰면
`AGENT_RUNTIME=openclaw`, 에이전트 하나에 약 1GB).
